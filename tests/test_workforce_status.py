import json

from software_factory.cli import main
from software_factory.workforce_status import workforce_status


def test_workforce_status_keeps_all_live_execution_gates_closed():
    status = workforce_status()

    assert status["team_pattern"] == "hybrid"
    assert status["autonomy_model"] == "graduated"
    assert status["planning"] == "available"
    assert status["execution_enabled"] is False
    assert status["provider_adapter_qualification"] == "independent_ed25519_manifest_gate_available_unconfigured"
    assert status["readiness"]["agent_invocation"]["status"] == "disabled"
    assert "Resource-aware Workforce Agent invocation is implemented" in status["readiness"]["agent_invocation"]["reason"]
    assert status["readiness"]["worker_execution"]["status"] == "disabled"
    assert status["readiness"]["tool_invocation"]["status"] == "disabled"
    assert status["delegation_lifecycle"] == "append_only_evidence_gated"
    assert status["readiness"]["dependent_task_release"]["status"] == "blocked_until_trusted_verifier"
    assert status["network_requests_performed"] is False
    assert status["processes_started"] is False
    assert status["dispatch_attempts_created"] is False


def test_workforce_status_cli_is_read_only(capsys):
    assert main(["workforce", "status"]) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["execution_enabled"] is False
    assert result["dispatch_contract_bridge"] == "contract_preparation_only"
    assert result["delegation_lifecycle"] == "append_only_evidence_gated"
