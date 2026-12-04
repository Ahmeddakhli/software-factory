from __future__ import annotations

import json

from software_factory.cli import main
from software_factory.readiness import readiness_status


def test_readiness_report_is_read_only_and_fails_closed():
    report = readiness_status()

    assert report["report_schema_version"] == 5
    assert report["read_only"] is True
    assert report["side_effects_performed"] is False
    assert report["project_code_executed"] is False
    assert report["network_requests_performed"] is False
    assert report["assessment"] == "foundation_available_execution_blocked"
    assert report["subsystems"]["backup"]["encrypted_backup"] == "available"
    assert report["subsystems"]["backup"]["operational_proof"] == "not_proven"
    assert report["gates"]["backup_restore"] is False
    assert report["gate_assessments"]["backup_restore"]["implementation"] == "present_operational_drill_required"
    assert report["gate_assessments"]["backup_restore"]["status"] == "blocked"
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
    assert report["gate_assessments"]["deployment"]["implementation"] == "persistent_broker_and_provider_adapter_present_fail_closed"
    assert report["gate_assessments"]["deployment"]["source"] == "deployment_ledger.live_deployment_enabled"
    deployment = report["subsystems"]["deployment"]
    assert deployment["sandbox_provider_client"] == "not_configured"
    assert deployment["build_artifact_handoff"] == "sdk_adapter_and_manifest_verified_collection_present_provider_environment_unconfigured"
    assert "qualified isolated build runtime" in report["gate_assessments"]["deployment"]["reason"]
    assert "manifest-verified build-output collection are implemented" in report["gate_assessments"]["deployment"]["reason"]
    assert "runtime-to-deployment orchestration is absent" in report["gate_assessments"]["deployment"]["reason"]
    assert report["gate_assessments"]["worker_execution"]["environment_qualification"] == "not_qualified"
    assert report["gate_assessments"]["worker_execution"]["implementation"] == "present_fail_closed"
    assert report["gate_assessments"]["remote_model_invocation"]["implementation"] == "adapter_contract_present_invocation_disabled"
    assert report["gate_assessments"]["trusted_verification"]["implementation"] == "fixture_only_trusted_path_unqualified"
    assert report["gate_assessments"]["github_draft_pr_creation"]["implementation"] == "payload_contract_only"
    assert report["evidence_boundaries"]["automated_tests"] == "not_inspected_by_this_read_only_command"
    assert report["evidence_boundaries"]["live_operational_proof"] == "not_proven"
    assert report["evidence_boundaries"]["production_readiness"] == "not_established"


def test_readiness_gate_evidence_is_bound_to_live_subsystem_sources():
    report = readiness_status()
    subsystems = report["subsystems"]
    expected_sources = {
        "backup_restore": ("backup.operational_proof", subsystems["backup"]["operational_proof"]),
        "worker_execution": ("sandbox.worker_execution_enabled", subsystems["sandbox"]["worker_execution_enabled"]),
        "agent_invocation": ("workforce.readiness.agent_invocation.status", subsystems["workforce"]["readiness"]["agent_invocation"]["status"]),
        "tool_execution": ("tool_gateway.worker_execution_enabled", subsystems["tool_gateway"]["worker_execution_enabled"]),
        "trusted_verification": ("verification.trusted_verifier", subsystems["verification"]["trusted_verifier"]),
        "trusted_review": ("review.trusted_readonly_reviewer", subsystems["review"]["trusted_readonly_reviewer"]),
        "remote_model_invocation": ("model.provider_invocation", subsystems["model"]["provider_invocation"]),
        "github_draft_pr_creation": ("delivery.github_draft_pr_creation", subsystems["delivery"]["github_draft_pr_creation"]),
        "merge": ("delivery.merge", subsystems["delivery"]["merge"]),
        "deployment": ("deployment_ledger.live_deployment_enabled", subsystems["deployment"]["live_deployment_enabled"]),
    }

    assert set(report["gate_assessments"]) == set(report["gates"]) == set(expected_sources)

    for gate, (source, source_status) in expected_sources.items():
        assessment = report["gate_assessments"][gate]
        assert assessment["source"] == source
        assert assessment["source_status"] == source_status
        assert assessment["status"] == ("available" if report["gates"][gate] else "blocked")
        assert assessment["operational_proof"] == "not_proven"
        assert isinstance(assessment["reason"], str) and assessment["reason"].strip()


def test_readiness_does_not_promote_blocked_gate_to_available():
    report = readiness_status()

    for gate, enabled in report["gates"].items():
        if not enabled:
            assert report["gate_assessments"][gate]["status"] == "blocked"


def test_readiness_cli_prints_json_without_database_initialization(capsys):
    exit_code = main(["readiness"])

    captured = capsys.readouterr()
    report = json.loads(captured.out)

    assert exit_code == 0
    assert report["read_only"] is True
    assert report["side_effects_performed"] is False
    assert report["assessment"] == "foundation_available_execution_blocked"
