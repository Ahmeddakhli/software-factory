import json
from urllib.parse import parse_qs, urlsplit

import pytest

from software_factory.azure_arm_pool_policy import AzureArmPoolPolicyVerifier
from software_factory.azure_sessions import AzureSessionError, HttpResponse

POOL = (
    "https://uaenorth.dynamicsessions.io/subscriptions/"
    "00000000-0000-0000-0000-000000000000/resourceGroups/sf-rg/"
    "sessionPools/sfpythonpool"
)
RESOURCE_ID = (
    "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/sf-rg/"
    "providers/Microsoft.App/sessionPools/sfpythonpool"
)


class Token:
    def __init__(self):
        self.audiences = []

    def get_token(self, audience):
        self.audiences.append(audience)
        return "arm-test-token"


class Transport:
    def __init__(self, payload=None, status=200, body=None):
        self.payload = payload if payload is not None else pool_payload()
        self.status = status
        self.body = body
        self.calls = []

    def request(self, method, url, *, headers, body, timeout):
        self.calls.append((method, url, headers, body, timeout))
        raw = self.body if self.body is not None else json.dumps(self.payload).encode()
        return HttpResponse(self.status, {"content-type": "application/json"}, raw)


def pool_payload():
    return {
        "id": RESOURCE_ID,
        "name": "sfpythonpool",
        "identity": {"type": "None"},
        "properties": {
            "containerType": "PythonLTS",
            "poolManagementType": "Dynamic",
            "provisioningState": "Succeeded",
            "poolManagementEndpoint": POOL,
            "sessionNetworkConfiguration": {"status": "EgressDisabled"},
            "scaleConfiguration": {"maxConcurrentSessions": 1},
            "managedIdentitySettings": [],
        },
    }


def make_verifier(transport=None):
    token = Token()
    transport = transport or Transport()
    return AzureArmPoolPolicyVerifier(token_provider=token, transport=transport), token, transport


def test_verifier_reads_exact_pool_from_arm_and_returns_verified_policy():
    verifier, token, transport = make_verifier()
    policy = verifier.verify_pool(POOL)
    assert policy["verified"] is True
    assert policy["network_status"] == "EgressDisabled"
    assert policy["managed_identity_available"] is False
    assert policy["max_concurrent_sessions"] == 1
    assert token.audiences == ["https://management.azure.com/"]
    method, url, headers, body, timeout = transport.calls[0]
    parsed = urlsplit(url)
    assert method == "GET"
    assert parsed.netloc == "management.azure.com"
    assert parsed.path == RESOURCE_ID
    assert parse_qs(parsed.query) == {"api-version": ["2026-01-01"]}
    assert headers["Authorization"] == "Bearer arm-test-token"
    assert headers["Accept"] == "application/json"
    assert body is None
    assert timeout == 15


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda p: p["properties"]["sessionNetworkConfiguration"].update(status="EgressEnabled"), "egress"),
        (lambda p: p["identity"].update(type="SystemAssigned"), "managed identity"),
        (lambda p: p["identity"].update(type="UserAssigned", userAssignedIdentities={"/id": {}}), "managed identity"),
        (lambda p: p["properties"].update(managedIdentitySettings=[{"identity": "system", "lifecycle": "Main"}]), "identity settings"),
        (lambda p: p["properties"]["scaleConfiguration"].update(maxConcurrentSessions=2), "one concurrent"),
        (lambda p: p["properties"].update(containerType="CustomContainer"), "PythonLTS"),
        (lambda p: p["properties"].update(poolManagementType="Manual"), "dynamically managed"),
        (lambda p: p["properties"].update(provisioningState="InProgress"), "Succeeded state"),
    ],
)
def test_verifier_fails_closed_on_unsafe_pool_policy(mutate, message):
    payload = pool_payload()
    mutate(payload)
    verifier, _, transport = make_verifier(Transport(payload=payload))
    with pytest.raises(AzureSessionError, match=message):
        verifier.verify_pool(POOL)
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://uaenorth.dynamicsessions.io/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/sf-rg/sessionPools/sfpythonpool",
        "https://uaenorth.dynamicsessions.io.attacker.invalid/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/sf-rg/sessionPools/sfpythonpool",
        "https://user@uaenorth.dynamicsessions.io/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/sf-rg/sessionPools/sfpythonpool",
        "https://uaenorth.dynamicsessions.io/subscriptions/not-a-guid/resourceGroups/sf-rg/sessionPools/sfpythonpool",
        POOL + "?identifier=wrong",
    ],
)
def test_verifier_rejects_untrusted_or_malformed_endpoint_before_network(endpoint):
    verifier, _, transport = make_verifier()
    with pytest.raises(AzureSessionError):
        verifier.verify_pool(endpoint)
    assert transport.calls == []


def test_verifier_rejects_resource_id_or_management_endpoint_mismatch():
    payload = pool_payload()
    payload["id"] = RESOURCE_ID + "other"
    verifier, _, transport = make_verifier(Transport(payload=payload))
    with pytest.raises(AzureSessionError, match="resource ID"):
        verifier.verify_pool(POOL)

    payload = pool_payload()
    payload["properties"]["poolManagementEndpoint"] = POOL.replace("uaenorth", "francecentral")
    verifier, _, transport = make_verifier(Transport(payload=payload))
    with pytest.raises(AzureSessionError, match="management endpoint"):
        verifier.verify_pool(POOL)


@pytest.mark.parametrize(
    "status,body,message",
    [
        (403, b'{"error":"Forbidden"}', "HTTP 403"),
        (200, b"not-json", "invalid pool JSON"),
        (200, b"[]", "unexpected pool response"),
    ],
)
def test_verifier_rejects_arm_errors_and_invalid_responses(status, body, message):
    verifier, _, transport = make_verifier(Transport(status=status, body=body))
    with pytest.raises(AzureSessionError, match=message):
        verifier.verify_pool(POOL)
    assert len(transport.calls) == 1


def test_verifier_rejects_empty_token_without_transport():
    class EmptyToken:
        def get_token(self, audience):
            return ""

    transport = Transport()
    verifier = AzureArmPoolPolicyVerifier(token_provider=EmptyToken(), transport=transport)
    with pytest.raises(AzureSessionError, match="empty Entra token"):
        verifier.verify_pool(POOL)
    assert transport.calls == []


@pytest.mark.parametrize(
    "endpoint",
    [
        POOL.replace("sf-rg", r"sf\\rg"),
        POOL.replace("sf-rg", "bad/resource-group"),
        POOL.replace("uaenorth.dynamicsessions.io", "uaenorth.dynamicsessions.io:bad"),
        None,
        "",
    ],
)
def test_verifier_rejects_invalid_endpoint_syntax(endpoint):
    verifier, _, transport = make_verifier()
    with pytest.raises(AzureSessionError):
        verifier.verify_pool(endpoint)
    assert transport.calls == []



def test_azure_cli_token_provider_uses_subscription_and_scrubbed_environment(monkeypatch):
    import json
    import os
    import subprocess

    from software_factory.azure_arm_pool_policy import AzureCliTokenProvider

    calls = []
    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, json.dumps({"accessToken": "secret-token"}), "")

    monkeypatch.setenv("GITHUB_TOKEN", "must-not-pass")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "must-not-pass")
    monkeypatch.setattr(subprocess, "run", fake_run)
    provider = AzureCliTokenProvider(
        subscription_id="00000000-0000-0000-0000-000000000000",
        executable="/usr/bin/az",
    )
    assert provider.get_token("https://management.azure.com/") == "secret-token"
    command, kwargs = calls[0]
    assert command[:6] == [
        "/usr/bin/az", "account", "get-access-token", "--resource",
        "https://management.azure.com/", "--subscription",
    ]
    assert command[6] == "00000000-0000-0000-0000-000000000000"
    assert kwargs["shell"] is False
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert "GITHUB_TOKEN" not in kwargs["env"]
    assert "AZURE_CLIENT_SECRET" not in kwargs["env"]


def test_azure_cli_token_provider_rejects_unknown_audience_without_process(monkeypatch):
    import subprocess

    from software_factory.azure_arm_pool_policy import AzureCliTokenProvider

    def unexpected_run(*args, **kwargs):
        raise AssertionError("process must not start for an unapproved audience")

    monkeypatch.setattr(subprocess, "run", unexpected_run)
    provider = AzureCliTokenProvider(
        subscription_id="00000000-0000-0000-0000-000000000000",
        executable="/usr/bin/az",
    )
    with pytest.raises(AzureSessionError, match="audience"):
        provider.get_token("https://attacker.invalid/")


def test_azure_cli_token_provider_redacts_cli_failure(monkeypatch):
    import subprocess

    from software_factory.azure_arm_pool_policy import AzureCliTokenProvider

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "secret-token must not leak")

    monkeypatch.setattr(subprocess, "run", fake_run)
    provider = AzureCliTokenProvider(
        subscription_id="00000000-0000-0000-0000-000000000000",
        executable="/usr/bin/az",
    )
    with pytest.raises(AzureSessionError, match="run az login") as captured:
        provider.get_token("https://management.azure.com/")
    assert "secret-token" not in str(captured.value)
