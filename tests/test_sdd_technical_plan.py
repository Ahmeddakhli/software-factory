from __future__ import annotations

import pytest

from software_factory.sdd_contracts import SDDContractError, validate_technical_plan

def specification():
    return {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "transitx.routes.v1", "project_id": "transitx",
        "work_item_id": "wi-001", "title": "Route search",
        "problem_statement": "Users need to find available routes.",
        "goals": ["Return matching route options."], "non_goals": ["Collect payment."],
        "requirements": [
            {"id": "REQ-001", "statement": "Search routes.", "kind": "functional", "priority": "P1"},
            {"id": "REQ-002", "statement": "Handle no matches.", "kind": "functional", "priority": "P1"},
        ],
        "acceptance_criteria": [
            {"id": "AC-001", "requirement_ids": ["REQ-001"], "given": "routes exist", "when": "search", "then": "matches returned", "verification_method": "unit test"},
            {"id": "AC-002", "requirement_ids": ["REQ-002"], "given": "no route exists", "when": "search", "then": "empty result", "verification_method": "unit test"},
        ],
        "success_criteria": [{"id": "SC-001", "metric": "latency", "target": "under 2s", "measurement": "performance test"}],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    }


def technical_plan():
    return {
        "schema_version": 1,
        "artifact_type": "technical_plan",
        "artifact_id": "transitx.routes.plan.v1",
        "project_id": "transitx",
        "work_item_id": "wi-001",
        "specification_id": "transitx.routes.v1",
        "summary": "Add a bounded route search service.",
        "affected_components": [
            {"id": "COMP-001", "path": "src/routes/search.py", "change": "Add route search service."}
        ],
        "data_changes": [
            {"id": "DATA-001", "description": "Read existing route records.", "migration_required": False, "backward_compatible": True}
        ],
        "security_controls": ["Validate origin and destination inputs.", "Do not expose restricted route metadata."],
        "runtime_requirements": {
            "target_environment": "development",
            "required_isolation": "container",
            "network_access": "none",
            "secrets_required": False,
        },
        "model_and_egress": {
            "model_required": False,
            "data_classification": "internal",
            "remote_egress": "not_required",
            "provider_constraints": [],
            "estimated_cost_microusd": 0,
        },
        "verification_strategy": ["Unit test route matching.", "Integration test empty results."],
        "rollout_and_recovery": {
            "rollout_strategy": "Preview deployment after owner approval.",
            "health_checks": ["Route search health check passes."],
            "rollback_strategy": "Restore previous application revision.",
            "rollback_trigger": "Health check failure or error-rate regression.",
        },
        "alternatives": [
            {"id": "ALT-001", "option": "Search from client.", "rationale_for_rejection": "Would expose internal route inventory."}
        ],
        "policy_check": {
            "status": "proposed",
            "findings": ["Runtime isolation must be qualified before implementation."],
            "independent_review_required": True,
        },
    }


def test_technical_plan_accepts_valid_bound_plan():
    result = validate_technical_plan(technical_plan(), specification=specification())
    assert result["artifact_type"] == "technical_plan"
    assert result["policy_check"]["status"] == "proposed"


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda plan: plan.update(work_item_id="other-work-item"), "does not match specification"),
        (lambda plan: plan["runtime_requirements"].update(network_access="unrestricted"), "network_access is unsupported"),
        (lambda plan: plan["model_and_egress"].update(remote_egress="allow"), "remote_egress is unsupported"),
        (lambda plan: plan["model_and_egress"].update(estimated_cost_microusd=-1), "non-negative integer"),
        (lambda plan: plan["model_and_egress"].update(remote_egress="approval_required"), "not_required/zero"),
        (lambda plan: plan["policy_check"].update(status="approved"), "status is unsupported"),
        (lambda plan: plan["runtime_requirements"].update(secrets_required=1), "must be a boolean"),
    ],
)
def test_technical_plan_rejects_unqualified_or_authority_claims(mutate, message):
    plan = technical_plan()
    mutate(plan)
    with pytest.raises(SDDContractError, match=message):
        validate_technical_plan(plan, specification=specification())


def test_technical_plan_rejects_unknown_fields():
    plan = technical_plan()
    plan["dispatch_now"] = True
    with pytest.raises(SDDContractError, match="unknown"):
        validate_technical_plan(plan, specification=specification())
