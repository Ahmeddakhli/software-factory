from __future__ import annotations

import pytest

from software_factory.sdd_contracts import (
    SDDContractError,
    validate_verification_evidence,
)


def specification():
    return {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "demo.spec.v1", "project_id": "demo", "work_item_id": "wi-1",
        "title": "Demo", "problem_statement": "A bounded feature.",
        "goals": ["Deliver a bounded feature."], "non_goals": [],
        "requirements": [{"id": "REQ-001", "statement": "Return matching data.", "kind": "functional", "priority": "P1"}],
        "acceptance_criteria": [{
            "id": "AC-001", "requirement_ids": ["REQ-001"], "given": "data exists",
            "when": "requested", "then": "matching data is returned", "verification_method": "unit test",
        }],
        "success_criteria": [{"id": "SC-001", "metric": "correctness", "target": "matches", "measurement": "test"}],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    }


def technical_plan():
    return {
        "schema_version": 1, "artifact_type": "technical_plan",
        "artifact_id": "demo.plan.v1", "project_id": "demo", "work_item_id": "wi-1",
        "specification_id": "demo.spec.v1", "summary": "Implement bounded lookup.",
        "affected_components": [{"id": "COMP-001", "path": "src/lookup.py", "change": "Add lookup service."}],
        "data_changes": [], "security_controls": ["Validate request parameters."],
        "runtime_requirements": {
            "target_environment": "development", "required_isolation": "none",
            "network_access": "none", "secrets_required": False,
        },
        "model_and_egress": {
            "model_required": False, "data_classification": "internal",
            "remote_egress": "not_required", "provider_constraints": [],
            "estimated_cost_microusd": 0,
        },
        "verification_strategy": ["Run unit tests."],
        "rollout_and_recovery": {
            "rollout_strategy": "Preview after review.", "health_checks": ["Health check passes."],
            "rollback_strategy": "Restore prior revision.", "rollback_trigger": "Health check fails.",
        },
        "alternatives": [{"id": "ALT-001", "option": "Client-side lookup.", "rationale_for_rejection": "Would expose internal data."}],
        "policy_check": {"status": "ready_for_review", "findings": [], "independent_review_required": False},
    }


def task_dag():
    return {
        "schema_version": 1, "artifact_type": "task_dag",
        "artifact_id": "demo.tasks.v1", "work_item_id": "wi-1",
        "specification_id": "demo.spec.v1",
        "tasks": [{
            "id": "TASK-001", "title": "Implement lookup", "outcome": "Lookup returns matching data.",
            "requirement_ids": ["REQ-001"], "acceptance_criteria_ids": ["AC-001"],
            "depends_on": [], "executor_role": "implementer", "risk_level": "low",
            "verification_method": "Unit test.", "parallelizable": False,
            "technical_enabler_rationale": None,
        }],
    }


def analysis_report():
    return {
        "schema_version": 1, "artifact_type": "analysis_report",
        "artifact_id": "demo.analysis.v1", "project_id": "demo", "work_item_id": "wi-1",
        "specification_id": "demo.spec.v1", "technical_plan_id": "demo.plan.v1",
        "task_dag_id": "demo.tasks.v1", "decision_log_id": None,
        "readiness": "ready",
        "coverage": {"requirement_ids": ["REQ-001"], "acceptance_criteria_ids": ["AC-001"]},
        "unresolved_question_ids": [], "approval_requirements": [],
        "runtime_gate": "not_required", "model_egress_gate": "not_required",
        "findings": [], "checked_at": "2026-12-02T18:00:00+02:00",
        "limitations": ["Readiness report is not an execution authorization."],
    }


def evidence():
    return {
        "schema_version": 1, "artifact_type": "verification_evidence",
        "artifact_id": "demo.verify.v1", "project_id": "demo", "work_item_id": "wi-1",
        "specification_id": "demo.spec.v1", "task_dag_id": "demo.tasks.v1",
        "analysis_report_id": "demo.analysis.v1", "task_ids": ["TASK-001"],
        "command": "python -m pytest tests/test_lookup.py -q",
        "environment": {"os": "Linux", "runtime": "Python 3.12", "runner": "local fixture"},
        "source_revision": "a" * 40,
        "changed_files": [{"path": "src/lookup.py", "sha256": "b" * 64}],
        "started_at": "2026-12-02T18:00:00+02:00",
        "finished_at": "2026-12-02T18:00:02+02:00",
        "exit_code": 0, "execution_classification": "fixture",
        "project_code_executed": False,
        "runtime_qualification_status": "not_qualified",
        "runtime_qualification_ref": None,
        "acceptance_criteria_covered": ["AC-001"],
        "acceptance_criteria_not_covered": [],
        "result": "passed", "output_reference": "artifact://sha256/test-output",
        "output_sha256": "c" * 64, "verifier_id": "ci-fixture",
        "verifier_role": "verifier",
        "limitations": ["Fixture evidence is not real project execution or trusted acceptance evidence."],
    }


def validate(item):
    return validate_verification_evidence(
        item, specification=specification(), technical_plan=technical_plan(),
        task_dag=task_dag(), analysis_report=analysis_report(),
    )


def test_verification_evidence_accepts_explicit_fixture_record():
    result = validate(evidence())
    assert result["result"] == "passed"
    assert result["execution_classification"] == "fixture"


def test_project_code_execution_requires_real_classification_and_external_reference():
    item = evidence()
    item["project_code_executed"] = True
    with pytest.raises(SDDContractError, match="cannot be classified as fixture"):
        validate(item)

    item["execution_classification"] = "real"
    with pytest.raises(SDDContractError, match="external qualification reference"):
        validate(item)

    item["runtime_qualification_status"] = "reference_only"
    item["runtime_qualification_ref"] = "qualification-evidence:sha256:abc123"
    assert validate(item)["execution_classification"] == "real"


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda item: item.update(result="passed", exit_code=1), "does not match exit_code"),
        (lambda item: item["changed_files"][0].update(path="../secret.txt"), "traversal"),
        (lambda item: item["changed_files"][0].update(path="src/./secret.py"), "traversal"),
        (lambda item: item["changed_files"][0].update(path="src//secret.py"), "traversal"),
        (lambda item: item["changed_files"][0].update(path="C:/secret.py"), "traversal"),
        (lambda item: item["changed_files"][0].update(sha256="invalid"), "SHA-256 digest"),
        (lambda item: item.update(finished_at="2026-12-02T17:59:59+02:00"), "must not precede"),
        (lambda item: item.update(acceptance_criteria_not_covered=["AC-001"]), "must partition"),
        (lambda item: item.update(source_revision="main"), "full lowercase Git commit SHA"),
    ],
)
def test_verification_evidence_rejects_malformed_or_misleading_records(mutate, message):
    item = evidence()
    mutate(item)
    with pytest.raises(SDDContractError, match=message):
        validate(item)


def test_verification_evidence_rejects_blocked_analysis_report():
    report = analysis_report()
    report["readiness"] = "blocked"
    report["findings"] = [{
        "id": "FIND-001", "category": "runtime", "severity": "blocker",
        "summary": "Runtime is not qualified.", "references": ["COMP-001"],
    }]
    with pytest.raises(SDDContractError, match="blocked analysis report"):
        validate_verification_evidence(
            evidence(), specification=specification(), technical_plan=technical_plan(),
            task_dag=task_dag(), analysis_report=report,
        )


def test_verification_evidence_rejects_unknown_authority_fields():
    item = evidence()
    item["accepted"] = True
    with pytest.raises(SDDContractError, match="unknown"):
        validate(item)
