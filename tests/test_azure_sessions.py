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
            "pool_management_type": "Dynamic",
            "ready_session_instances": 0,
            "cooldown_seconds": 300,
            "lifecycle_type": "Timed",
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
    assert body["properties"]["codeInputType"] == "inline"
    assert body["properties"]["executionType"] == "synchronous"
    assert call["timeout"] == 235


@pytest.mark.parametrize(
    "policy, message",
    [
        ({"network_status": "EgressEnabled"}, "EgressDisabled"),
        ({"managed_identity_available": True}, "managed identity"),
        ({"max_concurrent_sessions": 2}, "one concurrent session"),
        ({"container_type": "CustomContainer"}, "PythonLTS"),
        ({"ready_session_instances": 1}, "zero pre-warmed"),
        ({"pool_management_type": "Manual"}, "Dynamic pool management"),
        ({"cooldown_seconds": 120}, "cooldown"),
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
    ])

    result = client.execute_scoped(
        "print('ok')",
        files={"input.zip": b"archive"},
        download_files=("output.zip",),
    )

    assert result["execution"]["stdout"] == "ok"
    assert result["downloaded_files"]["output.zip"] == b"artifact bytes"
    assert result["session_deleted"] is True
    assert result["session_identifier_returned"] is False
    assert [call["method"] for call in transport.calls] == ["POST", "POST", "GET", "DELETE"]
    ids = {
        parse_qs(urlsplit(call["url"]).query)["identifier"][0]
        for call in transport.calls
    }
    assert len(ids) == 1


def test_execute_scoped_attempts_cleanup_after_execution_failure():
    client, _, _, transport = make_client([
        HttpResponse(500, {}, b'{"error":"failed"}'),
        HttpResponse(204, {}, b""),
    ])

    with pytest.raises(AzureSessionError, match="HTTP 500"):
        client.execute_scoped("raise RuntimeError('failure')")

    assert [call["method"] for call in transport.calls] == ["POST", "DELETE"]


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
    assert status["pool_policy_verifier"] == "azure_arm_verifier_available_requires_credentials"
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



def test_arm_pool_policy_verifier_reads_and_checks_actual_resource_configuration():
    from software_factory.azure_sessions import AzureArmPoolPolicyVerifier

    payload = {
        "id": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/sf-rg/providers/Microsoft.App/sessionPools/sf-python-pool",
        "identity": {"type": "None"},
        "properties": {
            "containerType": "PythonLTS",
            "poolManagementType": "Dynamic",
            "sessionNetworkConfiguration": {"status": "EgressDisabled"},
            "scaleConfiguration": {
                "maxConcurrentSessions": 1,
                "readySessionInstances": 0,
            },
            "managedIdentitySettings": [],
            "dynamicPoolConfiguration": {
                "lifecycleConfiguration": {
                    "lifecycleType": "Timed",
                    "cooldownPeriodInSeconds": 300,
                }
            },
        },
    }
    token_provider = FakeTokenProvider()
    transport = FakeTransport([
        HttpResponse(200, {}, json.dumps(payload).encode("utf-8"))
    ])
    verifier = AzureArmPoolPolicyVerifier(token_provider, transport=transport)

    result = verifier.verify_pool(POOL)

    assert result["network_status"] == "EgressDisabled"
    assert result["managed_identity_available"] is False
    assert result["max_concurrent_sessions"] == 1
    assert result["ready_session_instances"] == 0
    assert result["container_type"] == "PythonLTS"
    assert result["pool_management_type"] == "Dynamic"
    assert result["cooldown_seconds"] == 300
    assert result["lifecycle_type"] == "Timed"
    assert token_provider.audiences == ["https://management.azure.com"]
    assert transport.calls[0]["method"] == "GET"
    assert "api-version=2026-07-01" in transport.calls[0]["url"]


def test_arm_pool_policy_verifier_treats_missing_identity_configuration_as_unsafe():
    from software_factory.azure_sessions import AzureArmPoolPolicyVerifier

    payload = {
        "properties": {
            "containerType": "PythonLTS",
            "poolManagementType": "Dynamic",
            "sessionNetworkConfiguration": {"status": "EgressDisabled"},
            "scaleConfiguration": {"maxConcurrentSessions": 1},
            "dynamicPoolConfiguration": {
                "lifecycleConfiguration": {
                    "lifecycleType": "Timed",
                    "cooldownPeriodInSeconds": 300,
                }
            },
        }
    }
    verifier = AzureArmPoolPolicyVerifier(
        FakeTokenProvider(),
        transport=FakeTransport([
            HttpResponse(200, {}, json.dumps(payload).encode("utf-8"))
        ]),
    )
    result = verifier.verify_pool(POOL)
    assert result["managed_identity_available"] is True
