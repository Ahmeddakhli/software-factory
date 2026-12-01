import json

import pytest

from software_factory.azure_canary import run_azure_code_interpreter_canary
from software_factory.azure_sessions import AzureSessionError


def good_payload():
    return {
        "canary": "software-factory-azure-code-interpreter-v1",
        "python_version": "3.12.1",
        "input_roundtrip": True,
        "outbound_tcp_probes": [
            {"address": "1.1.1.1", "connected": False, "error": "OSError"},
            {"address": "8.8.8.8", "connected": False, "error": "TimeoutError"},
        ],
        "outbound_tcp_probe_connected": False,
    }


class FakeClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def execute_scoped(self, code, *, files, download_files, timeout_seconds):
        self.calls.append({
            "code": code,
            "files": files,
            "download_files": download_files,
            "timeout_seconds": timeout_seconds,
        })
        return self.result


def result_for(payload=None, *, deleted=True, status="Succeeded", stdout_override=None, file_override=None):
    payload = payload or good_payload()
    encoded = json.dumps(payload, sort_keys=True).encode()
    stdout = stdout_override if stdout_override is not None else json.dumps(payload, sort_keys=True)
    file_bytes = file_override if file_override is not None else encoded
    return {
        "execution": {"status": status, "stdout": stdout, "stderr": ""},
        "downloaded_files": {"sf-canary-output.json": file_bytes},
        "session_deleted": deleted,
        "session_deletion_verified": deleted,
        "session_identifier_returned": False,
    }


def test_canary_runs_fixed_code_and_checks_file_roundtrip_and_cleanup():
    client = FakeClient(result_for())
    result = run_azure_code_interpreter_canary(client)

    assert result["passed"] is True
    assert result["input_file_roundtrip"] is True
    assert result["session_deletion_verified"] is True
    assert len(client.calls) == 1
    assert client.calls[0]["files"] == {
        "sf-canary-input.txt": b"software-factory-azure-canary-v1\n"
    }
    assert client.calls[0]["download_files"] == ("sf-canary-output.json",)
    assert client.calls[0]["timeout_seconds"] == 30
    assert "subprocess" not in client.calls[0]["code"]


def test_canary_fails_if_session_cleanup_is_not_verified():
    client = FakeClient(result_for(deleted=False))
    with pytest.raises(AzureSessionError, match="deletion"):
        run_azure_code_interpreter_canary(client)


def test_canary_fails_if_execution_did_not_succeed():
    client = FakeClient(result_for(status="Failed"))
    with pytest.raises(AzureSessionError, match="did not succeed"):
        run_azure_code_interpreter_canary(client)


def test_canary_fails_if_stdout_and_downloaded_file_differ():
    client = FakeClient(result_for(file_override=b'{"wrong":true}'))
    with pytest.raises(AzureSessionError, match="differ"):
        run_azure_code_interpreter_canary(client)


def test_canary_fails_if_network_probe_connects():
    payload = good_payload()
    payload["outbound_tcp_probe_connected"] = True
    payload["outbound_tcp_probes"][0]["connected"] = True
    client = FakeClient(result_for(payload))
    with pytest.raises(AzureSessionError, match="outbound TCP"):
        run_azure_code_interpreter_canary(client)


def test_canary_fails_if_input_roundtrip_fails():
    payload = good_payload()
    payload["input_roundtrip"] = False
    client = FakeClient(result_for(payload))
    with pytest.raises(AzureSessionError, match="input file"):
        run_azure_code_interpreter_canary(client)



def test_canary_cli_requires_explicit_one_session_hour_acknowledgement(monkeypatch, capsys):
    import software_factory.cli as cli

    class FakeConfig:
        def __init__(self, *, pool_endpoint):
            pass

    class FakeTokenProvider:
        def __init__(self, *, subscription_id):
            assert subscription_id == "00000000-0000-0000-0000-000000000000"

    class FakeVerifier:
        def __init__(self, *, token_provider, transport):
            pass

    class FakeClient:
        def __init__(self, config, *, token_provider, pool_policy_verifier, transport):
            pass

    monkeypatch.setattr(cli, "AzureSessionConfig", FakeConfig)
    monkeypatch.setattr(cli, "AzureCliTokenProvider", FakeTokenProvider)
    monkeypatch.setattr(cli, "AzureArmPoolPolicyVerifier", FakeVerifier)
    monkeypatch.setattr(cli, "AzureCodeInterpreterClient", FakeClient)
    monkeypatch.setattr(
        cli,
        "run_azure_code_interpreter_canary",
        lambda client: {"passed": True, "session_deletion_verified": True},
    )
    endpoint = (
        "https://uaenorth.dynamicsessions.io/subscriptions/"
        "00000000-0000-0000-0000-000000000000/resourceGroups/sf-rg/"
        "sessionPools/sfpythonpool"
    )
    assert cli.main([
        "azure-session", "canary", "--endpoint", endpoint,
        "--acknowledge-one-session-hour",
    ]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["passed"] is True


def test_canary_cli_rejects_missing_cost_acknowledgement():
    from software_factory.cli import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args([
            "azure-session", "canary", "--endpoint",
            "https://uaenorth.dynamicsessions.io/subscriptions/"
            "00000000-0000-0000-0000-000000000000/resourceGroups/sf-rg/"
            "sessionPools/sfpythonpool",
        ])



def test_canary_accepts_current_azure_execution_result_envelope():
    payload = good_payload()
    encoded = json.dumps(payload, sort_keys=True).encode()
    client = FakeClient({
        "execution": {
            "status": "Succeeded",
            "result": {
                "stdout": json.dumps(payload, sort_keys=True),
                "stderr": "",
                "executionTimeInMilliseconds": 12,
            },
        },
        "downloaded_files": {"sf-canary-output.json": encoded},
        "session_deletion_verified": True,
    })
    result = run_azure_code_interpreter_canary(client)
    assert result["passed"] is True
