import json
from urllib.parse import parse_qs, urlsplit

import pytest

from software_factory.azure_sessions import (
    azure_session_status,
    AzureCodeInterpreterClient,
    AzureSessionConfig,
    AzureSessionError,
    HttpResponse,
)
from software_factory.cli import main


POOL = (
    "https://uaenorth.dynamicsessions.io/subscriptions/"
    "00000000-0000-0000-0000-000000000000/resourceGroups/sf-rg/"
    "sessionPools/sf-python-pool"
)


class FakeTokenProvider:
    def __init__(self):
        self.audiences = []

    def get_token(self, audience):
        self.audiences.append(audience)
        return "fake-entra-token"


class FakePoolVerifier:
    def __init__(self, **overrides):
        self.overrides = overrides
        self.calls = []

    def verify_pool(self, pool_endpoint):
        self.calls.append(pool_endpoint)
        result = {
            "network_status": "EgressDisabled",
            "managed_identity_available": False,
            "max_concurrent_sessions": 1,
            "container_type": "PythonLTS",
        }
        result.update(self.overrides)
        return result


class FakeTransport:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def request(self, method, url, *, headers, body, timeout):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": headers,
            "body": body,
            "timeout": timeout,
        })
        if not self.responses:
            return HttpResponse(200, {}, b"{}")
        return self.responses.pop(0)


def make_client(responses=None, *, policy_overrides=None):
    token_provider = FakeTokenProvider()
    verifier = FakePoolVerifier(**(policy_overrides or {}))
    transport = FakeTransport(responses)
    client = AzureCodeInterpreterClient(
        AzureSessionConfig(POOL),
        token_provider=token_provider,
        pool_policy_verifier=verifier,
        transport=transport,
    )
    return client, token_provider, verifier, transport


def test_config_requires_valid_https_pool_endpoint_and_single_session():
    with pytest.raises(ValueError, match="HTTPS Azure Dynamic Sessions"):
        AzureSessionConfig("http://example.com/sessionPools/pool")
    with pytest.raises(ValueError, match="HTTPS Azure Dynamic Sessions"):
        AzureSessionConfig("https://evil.example.com/subscriptions/a/resourceGroups/b/sessionPools/c")
    with pytest.raises(ValueError, match="exactly one"):
        AzureSessionConfig(POOL, max_concurrent_sessions=2)


def test_new_session_identifier_is_random_and_azure_compatible():
    first = AzureCodeInterpreterClient.new_session_identifier()
    second = AzureCodeInterpreterClient.new_session_identifier()

    assert len(first) == 32
    assert first.isalnum()
    assert first != second


def test_execute_code_uses_entra_audience_and_220_second_limit():
    client, token_provider, verifier, transport = make_client([
        HttpResponse(200, {"x-usage": "1"}, b'{"stdout":"hello","stderr":""}')
    ])
    result = client.execute_code("a" * 32, "print('hello')")

    assert result["stdout"] == "hello"
    assert token_provider.audiences == ["https://dynamicsessions.io"]
    assert verifier.calls == [POOL]
    call = transport.calls[0]
    parsed = urlsplit(call["url"])
    assert parsed.path.endswith("/executions")
    assert parse_qs(parsed.query) == {
        "api-version": ["2025-10-02-preview"],
        "identifier": ["a" * 32],
    }
    assert call["headers"]["Authorization"] == "Bearer fake-entra-token"
    body = json.loads(call["body"])
    assert body["codeInputType"] == "Inline"
    assert body["executionType"] == "Synchronous"
    assert body["timeoutInSeconds"] == 220
    assert body["outputStreamsMaxLength"] == 8192
    assert call["timeout"] == 235


@pytest.mark.parametrize(
    "policy, message",
    [
        ({"network_status": "EgressEnabled"}, "EgressDisabled"),
        ({"managed_identity_available": True}, "managed identity"),
        ({"max_concurrent_sessions": 2}, "one concurrent session"),
        ({"container_type": "CustomContainer"}, "PythonLTS"),
    ],
)
def test_pool_policy_must_be_verified_before_any_code_or_file_request(policy, message):
    client, _, _, transport = make_client(policy_overrides=policy)

    with pytest.raises(AzureSessionError, match=message):
        client.execute_code("a" * 32, "print('blocked')")
    assert transport.calls == []


def test_upload_download_list_and_delete_session(tmp_path):
    responses = [
        HttpResponse(201, {}, b'{"uploaded":true}'),
        HttpResponse(200, {}, b"downloaded bytes"),
        HttpResponse(200, {}, b'{"value":[] }'),
        HttpResponse(204, {}, b""),
    ]
    client, _, verifier, transport = make_client(responses)
    session_id = "b" * 32

    uploaded = client.upload_file(session_id, "project.zip", b"zip-content")
    downloaded = client.download_file(session_id, "result.zip")
    listed = client.list_files(session_id)
    client.delete_session(session_id)

    assert uploaded["uploaded"] is True
    assert downloaded == b"downloaded bytes"
    assert listed["value"] == []
    assert [call["method"] for call in transport.calls] == ["POST", "GET", "GET", "DELETE"]
    upload_call = transport.calls[0]
    assert "multipart/form-data" in upload_call["headers"]["Content-Type"]
    assert b"zip-content" in upload_call["body"]
    assert "files/result.zip/content" in transport.calls[1]["url"]
    delete_query = parse_qs(urlsplit(transport.calls[3]["url"]).query)
    assert delete_query["api-version"] == ["2025-02-02-preview"]
    assert len(verifier.calls) == 3


def test_execute_scoped_always_deletes_session_and_does_not_return_identifier():
    client, _, _, transport = make_client([
        HttpResponse(201, {}, b'{"uploaded":true}'),
        HttpResponse(200, {}, b'{"stdout":"ok"}'),
        HttpResponse(200, {}, b"artifact bytes"),
        HttpResponse(204, {}, b""),
        HttpResponse(404, {}, b'{"error":"not found"}'),
    ])

    result = client.execute_scoped(
        "print('ok')",
        files={"input.zip": b"archive"},
        download_files=("output.zip",),
    )

    assert result["execution"]["stdout"] == "ok"
    assert result["downloaded_files"]["output.zip"] == b"artifact bytes"
    assert result["session_deleted"] is True
    assert result["session_deletion_verified"] is True
    assert result["session_identifier_returned"] is False
    assert [call["method"] for call in transport.calls] == ["POST", "POST", "GET", "DELETE", "GET"]
    ids = {
        parse_qs(urlsplit(call["url"]).query)["identifier"][0]
        for call in transport.calls
    }
    assert len(ids) == 1


def test_execute_scoped_attempts_cleanup_after_execution_failure():
    client, _, _, transport = make_client([
        HttpResponse(500, {}, b'{"error":"failed"}'),
        HttpResponse(204, {}, b""),
        HttpResponse(404, {}, b'{"error":"not found"}'),
    ])

    with pytest.raises(AzureSessionError, match="HTTP 500"):
        client.execute_scoped("raise RuntimeError('failure')")

    assert [call["method"] for call in transport.calls] == ["POST", "DELETE", "GET"]


def test_invalid_session_filename_and_execution_limits_are_rejected():
    client, _, _, transport = make_client()
    with pytest.raises(AzureSessionError, match="session identifier"):
        client.execute_code("../bad", "print(1)")
    with pytest.raises(AzureSessionError, match="filename"):
        client.upload_file("a" * 32, "../secret.txt", b"data")
    with pytest.raises(AzureSessionError, match="timeout"):
        client.execute_code("a" * 32, "print(1)", timeout_seconds=221)
    with pytest.raises(AzureSessionError, match="512 KiB"):
        client.execute_code("a" * 32, "x" * (512 * 1024 + 1))
    assert transport.calls == []


def test_upload_limit_is_enforced_before_transport():
    config = AzureSessionConfig(POOL, max_upload_bytes=10)
    client = AzureCodeInterpreterClient(
        config,
        token_provider=FakeTokenProvider(),
        pool_policy_verifier=FakePoolVerifier(),
        transport=FakeTransport(),
    )
    with pytest.raises(AzureSessionError, match="upload limit"):
        client.upload_file("a" * 32, "big.bin", b"x" * 11)


def test_api_error_does_not_echo_token_or_session_identifier_in_error():
    client, _, _, _ = make_client([HttpResponse(403, {}, b"Forbidden")])
    with pytest.raises(AzureSessionError, match="HTTP 403") as captured:
        client.execute_code("a" * 32, "print(1)")
    assert "fake-entra-token" not in str(captured.value)



def test_azure_session_status_cli_keeps_runtime_disabled(capsys):
    status = azure_session_status()
    assert status["session_pool"] == "not_configured"
    assert status["worker_execution_enabled"] is False
    assert status["cloud_resources_created"] is False

    assert main(["azure-session", "status"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["runtime_supervisor_integration"] == "disabled"
    assert result["worker_execution_enabled"] is False



def test_cleanup_treats_missing_session_as_already_deleted():
    client, _, _, transport = make_client([
        HttpResponse(404, {}, b'{"error":"not found"}')
    ])
    client.delete_session("a" * 32)
    assert transport.calls[0]["method"] == "DELETE"



def test_azure_session_verify_pool_cli_uses_read_only_verifier(monkeypatch, capsys):
    import software_factory.cli as cli

    calls = {}
    class FakeTokenProvider:
        def __init__(self, *, subscription_id):
            calls["subscription_id"] = subscription_id

    class FakeVerifier:
        def __init__(self, *, token_provider, transport):
            calls["token_provider"] = token_provider
            calls["transport"] = transport

        def verify_pool(self, endpoint):
            calls["endpoint"] = endpoint
            return {"verified": True, "network_status": "EgressDisabled"}

    monkeypatch.setattr(cli, "AzureCliTokenProvider", FakeTokenProvider)
    monkeypatch.setattr(cli, "AzureArmPoolPolicyVerifier", FakeVerifier)
    result = main([
        "azure-session", "verify-pool", "--endpoint", POOL
    ])
    output = json.loads(capsys.readouterr().out)
    assert result == 0
    assert calls["subscription_id"] == "00000000-0000-0000-0000-000000000000"
    assert calls["endpoint"] == POOL
    assert output["verified"] is True



def test_execute_scoped_prevalidates_all_inputs_before_allocating_a_session():
    client, _, _, transport = make_client()
    with pytest.raises(AzureSessionError, match="file content must be bytes"):
        client.execute_scoped("print(1)", files={"input.txt": "not-bytes"})
    with pytest.raises(AzureSessionError, match="filename"):
        client.execute_scoped("print(1)", files={"../bad.txt": b"x"})
    with pytest.raises(AzureSessionError, match="non-empty"):
        client.execute_scoped("   ")
    with pytest.raises(AzureSessionError, match="512 KiB"):
        client.execute_scoped("x" * (512 * 1024 + 1))
    with pytest.raises(AzureSessionError, match="timeout"):
        client.execute_scoped("print(1)", timeout_seconds=221)
    assert transport.calls == []


def test_download_file_enforces_configured_size_limit():
    config = AzureSessionConfig(POOL, max_upload_bytes=4)
    transport = FakeTransport([HttpResponse(200, {}, b"12345")])
    client = AzureCodeInterpreterClient(
        config,
        token_provider=FakeTokenProvider(),
        pool_policy_verifier=FakePoolVerifier(),
        transport=transport,
    )
    with pytest.raises(AzureSessionError, match="downloaded file"):
        client.download_file("a" * 32, "large.bin")


def test_execute_scoped_enforces_combined_download_size_and_cleans_session():
    config = AzureSessionConfig(POOL, max_upload_bytes=5)
    transport = FakeTransport([
        HttpResponse(200, {}, b'{"stdout":"ok"}'),
        HttpResponse(200, {}, b"123"),
        HttpResponse(200, {}, b"456"),
        HttpResponse(204, {}, b""),
        HttpResponse(404, {}, b'{"error":"not found"}'),
    ])
    client = AzureCodeInterpreterClient(
        config,
        token_provider=FakeTokenProvider(),
        pool_policy_verifier=FakePoolVerifier(),
        transport=transport,
    )
    with pytest.raises(AzureSessionError, match="combined download size"):
        client.execute_scoped(
            "print('ok')",
            download_files=("one.bin", "two.bin"),
        )
    assert [call["method"] for call in transport.calls] == ["POST", "GET", "GET", "DELETE", "GET"]


def test_json_response_is_bounded():
    from software_factory.azure_sessions import _json_response

    with pytest.raises(AzureSessionError, match="exceeds 1 MiB"):
        _json_response(HttpResponse(200, {}, b"x" * (1024 * 1024 + 1)), "session metadata")



def test_execute_scoped_fails_if_deleted_session_is_still_visible():
    from software_factory.azure_sessions import AzureSessionCleanupError

    client, _, _, transport = make_client([
        HttpResponse(200, {}, b'{"stdout":"ok"}'),
        HttpResponse(204, {}, b""),
        HttpResponse(200, {}, b'{"status":"Running"}'),
    ])
    with pytest.raises(AzureSessionCleanupError, match="cleanup could not be verified"):
        client.execute_scoped("print('ok')")
    assert [call["method"] for call in transport.calls] == ["POST", "DELETE", "GET"]


def test_urllib_transport_rejects_redirects_on_bearer_authenticated_requests(monkeypatch):
    import io
    import urllib.error
    from email.message import Message

    from software_factory import azure_sessions
    from software_factory.azure_sessions import UrllibTransport

    captured = {}

    class FakeOpener:
        def open(self, request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            raise urllib.error.HTTPError(
                request.full_url,
                302,
                "Found",
                Message(),
                io.BytesIO(b"redirect response"),
            )

    def fake_build_opener(handler):
        captured["handler"] = handler
        return FakeOpener()

    monkeypatch.setattr(
        azure_sessions.urllib.request,
        "build_opener",
        fake_build_opener,
    )
    response = UrllibTransport().request(
        "GET",
        POOL + "/session",
        headers={"Authorization": "Bearer sensitive-token"},
        body=None,
        timeout=7,
    )

    assert response.status == 302
    assert response.body == b"redirect response"
    assert captured["timeout"] == 7
    assert captured["request"].get_header("Authorization") == "Bearer sensitive-token"
    assert captured["handler"].redirect_request(
        captured["request"],
        None,
        302,
        "Found",
        {},
        "https://attacker.example/collect",
    ) is None


def test_config_rejects_custom_or_malformed_ports():
    with pytest.raises(ValueError, match="HTTPS Azure Dynamic Sessions"):
        AzureSessionConfig(POOL.replace(
            "uaenorth.dynamicsessions.io",
            "uaenorth.dynamicsessions.io:444",
        ))
    with pytest.raises(ValueError, match="valid HTTPS"):
        AzureSessionConfig(POOL.replace(
            "uaenorth.dynamicsessions.io",
            "uaenorth.dynamicsessions.io:not-a-port",
        ))
