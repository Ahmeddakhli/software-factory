from __future__ import annotations

import pytest

from software_factory.sdd_contracts import (
    SDDContractError,
    validate_analysis_report,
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


def technical_plan(isolation="none", independent_review=False):
    return {
        "schema_version": 1, "artifact_type": "technical_plan",
        "artifact_id": "demo.plan.v1", "project_id": "demo", "work_item_id": "wi-1",
        "specification_id": "demo.spec.v1", "summary": "Implement bounded data lookup.",
        "affected_components": [{"id": "COMP-001", "path": "src/lookup.py", "change": "Add lookup service."}],
        "data_changes": [],
        "security_controls": ["Validate request parameters."],
        "runtime_requirements": {
            "target_environment": "development", "required_isolation": isolation,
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
        "policy_check": {
            "status": "ready_for_review", "findings": [],
            "independent_review_required": independent_review,
        },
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


def analysis_report(plan=None, *, readiness="ready", findings=None, runtime_gate="not_required", approvals=None):
    plan = plan or technical_plan()
    return {
        "schema_version": 1, "artifact_type": "analysis_report",
        "artifact_id": "demo.analysis.v1", "project_id": "demo", "work_item_id": "wi-1",
        "specification_id": "demo.spec.v1", "technical_plan_id": plan["artifact_id"],
        "task_dag_id": "demo.tasks.v1", "decision_log_id": None,
        "readiness": readiness,
        "coverage": {"requirement_ids": ["REQ-001"], "acceptance_criteria_ids": ["AC-001"]},
        "unresolved_question_ids": [], "approval_requirements": approvals or [],
        "runtime_gate": runtime_gate, "model_egress_gate": "not_required",
        "findings": findings or [], "checked_at": "2026-12-02T18:00:00+02:00",
        "limitations": ["Structural validation does not verify external runtime attestations."],
    }


def test_analysis_report_accepts_ready_cross_artifact_report():
    result = validate_analysis_report(
        analysis_report(), specification=specification(),
        technical_plan=technical_plan(), task_dag=task_dag(),
    )
    assert result["readiness"] == "ready"


def test_analysis_report_requires_runtime_blocker_when_isolation_is_required():
    plan = technical_plan(isolation="container")
    report = analysis_report(
        plan, readiness="blocked", runtime_gate="external_qualification_required",
        findings=[{
            "id": "FIND-001", "category": "runtime", "severity": "blocker",
            "summary": "Container isolation has not been externally qualified.",
            "references": ["COMP-001"],
        }],
    )
    assert validate_analysis_report(
        report, specification=specification(), technical_plan=plan, task_dag=task_dag(),
    )["readiness"] == "blocked"


def test_analysis_report_rejects_ready_claim_with_unqualified_runtime():
    plan = technical_plan(isolation="container")
    report = analysis_report(plan)
    with pytest.raises(SDDContractError, match="runtime_gate cannot be not_required"):
        validate_analysis_report(
            report, specification=specification(), technical_plan=plan, task_dag=task_dag(),
        )


def test_analysis_report_rejects_forged_coverage():
    report = analysis_report()
    report["coverage"]["requirement_ids"] = []
    with pytest.raises(SDDContractError, match="exactly match"):
        validate_analysis_report(
            report, specification=specification(),
            technical_plan=technical_plan(), task_dag=task_dag(),
        )


def test_analysis_report_requires_approval_blocker_and_never_approves():
    plan = technical_plan(independent_review=True)
    report = analysis_report(
        plan, readiness="blocked",
        approvals=[{
            "id": "APR-001", "kind": "independent_review",
            "reason": "Independent review is required.", "owner_role": "security_reviewer",
            "source_question_id": None,
        }],
        findings=[{
            "id": "FIND-001", "category": "approval", "severity": "blocker",
            "summary": "Independent review is pending.", "references": ["APR-001"],
        }],
    )
    assert validate_analysis_report(
        report, specification=specification(), technical_plan=plan, task_dag=task_dag(),
    )["readiness"] == "blocked"


def test_analysis_report_rejects_unknown_authority_fields():
    report = analysis_report()
    report["approved"] = True
    with pytest.raises(SDDContractError, match="unknown"):
        validate_analysis_report(
            report, specification=specification(),
            technical_plan=technical_plan(), task_dag=task_dag(),
        )



def test_analysis_report_requires_critical_risk_blocker():
    dag = task_dag()
    dag["tasks"][0]["risk_level"] = "critical"
    report = analysis_report()
    with pytest.raises(SDDContractError, match="critical-risk tasks require"):
        validate_analysis_report(
            report, specification=specification(),
            technical_plan=technical_plan(), task_dag=dag,
        )
    report["readiness"] = "blocked"
    report["findings"] = [{
        "id": "FIND-001", "category": "security", "severity": "blocker",
        "summary": "Critical-risk task requires independent risk treatment.",
        "references": ["TASK-001"],
    }]
    assert validate_analysis_report(
        report, specification=specification(),
        technical_plan=technical_plan(), task_dag=dag,
    )["readiness"] == "blocked"


def test_analysis_report_requires_approval_record_for_remote_model_egress():
    plan = technical_plan()
    plan["model_and_egress"].update({
        "model_required": True,
        "remote_egress": "approval_required",
        "provider_constraints": ["approved provider only"],
        "estimated_cost_microusd": 250,
    })
    report = analysis_report(
        plan, readiness="blocked",
        approvals=[{
            "id": "APR-001", "kind": "model_egress",
            "reason": "Remote model egress requires broker approval.",
            "owner_role": "human_owner", "source_question_id": None,
        }],
        findings=[{
            "id": "FIND-001", "category": "privacy", "severity": "blocker",
            "summary": "Remote model egress approval is pending.",
            "references": ["COMP-001"],
        }, {
            "id": "FIND-002", "category": "approval", "severity": "blocker",
            "summary": "The exact model-egress operation has not been approved.",
            "references": ["APR-001"],
        }],
    )
    report["model_egress_gate"] = "approval_required"
    assert validate_analysis_report(
        report, specification=specification(), technical_plan=plan, task_dag=task_dag(),
    )["readiness"] == "blocked"

    report["approval_requirements"] = []
    with pytest.raises(SDDContractError, match="required model egress approval"):
        validate_analysis_report(
            report, specification=specification(), technical_plan=plan, task_dag=task_dag(),
        )
