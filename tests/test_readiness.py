from __future__ import annotations

import json

from software_factory.cli import main
from software_factory.readiness import readiness_status


def test_readiness_report_is_read_only_and_fails_closed():
    report = readiness_status()

    assert report["report_schema_version"] == 3
    assert report["read_only"] is True
    assert report["side_effects_performed"] is False
    assert report["project_code_executed"] is False
    assert report["network_requests_performed"] is False
    assert report["assessment"] == "foundation_available_execution_blocked"
    assert report["subsystems"]["sandbox"]["qualification_status"] == "not_qualified"
    assert report["subsystems"]["sandbox"]["worker_execution_enabled"] is False
    assert report["subsystems"]["verification"]["trusted_verifier"] == "disabled"
    assert report["subsystems"]["review"]["trusted_readonly_reviewer"] == "disabled"
    assert report["gates"]["worker_execution"] is False
    assert report["gates"]["trusted_verification"] is False
    assert report["gates"]["trusted_review"] is False
    assert "worker_execution" in report["blocking_gates"]
    assert "deployment" in report["blocking_gates"]
    assert report["gate_assessments"]["worker_execution"]["status"] == "blocked"
    assert report["gate_assessments"]["worker_execution"]["environment_qualification"] == "not_qualified"
    assert report["gate_assessments"]["deployment"]["operational_proof"] == "not_proven"
    assert report["gate_assessments"]["deployment"]["implementation"] == "not_implemented"
    assert report["gate_assessments"]["deployment"]["source"] == "delivery.deployment"
    assert "No deployment broker" in report["gate_assessments"]["deployment"]["reason"]
    assert report["gate_assessments"]["worker_execution"]["environment_qualification"] == "not_qualified"
    assert report["gate_assessments"]["worker_execution"]["implementation"] == "present_fail_closed"
    assert report["gate_assessments"]["remote_model_invocation"]["implementation"] == "adapter_contract_present_invocation_disabled"
    assert report["gate_assessments"]["trusted_verification"]["implementation"] == "fixture_only_trusted_path_unqualified"
    assert report["gate_assessments"]["github_draft_pr_creation"]["implementation"] == "payload_contract_only"
    assert report["evidence_boundaries"]["automated_tests"] == "not_inspected_by_this_read_only_command"
    assert report["evidence_boundaries"]["live_operational_proof"] == "not_proven"
    assert report["evidence_boundaries"]["production_readiness"] == "not_established"


def test_readiness_cli_prints_json_without_database_initialization(capsys):
    exit_code = main(["readiness"])

    captured = capsys.readouterr()
    report = json.loads(captured.out)

    assert exit_code == 0
    assert report["read_only"] is True
    assert report["side_effects_performed"] is False
    assert report["assessment"] == "foundation_available_execution_blocked"
