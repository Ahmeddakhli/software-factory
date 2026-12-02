import hashlib

import pytest

from software_factory.workforce import (
    ExecutorCandidate,
    WorkforceError,
    list_roles,
    plan_workforce,
)


def item(**overrides):
    value = {
        "work_item_id": "work-123",
        "project_id": "transitx",
        "title": "Add booking validation",
        "description": "Validate booking input before persistence.",
        "acceptance_criteria": ["Invalid booking input is rejected", "Existing valid bookings still work"],
    }
    value.update(overrides)
    return value


def candidate(executor_id, roles, capabilities, digest=None, kind="agent"):
    return ExecutorCandidate(
        executor_id=executor_id,
        executor_kind=kind,
        roles=tuple(roles),
        capabilities=tuple(capabilities),
        qualification_digest=digest or hashlib.sha256(executor_id.encode()).hexdigest(),
    )


def verifier(_claim):
    return True


def test_role_catalogue_is_stable_and_contains_hybrid_specialists():
    roles = list_roles()
    role_ids = [role["role_id"] for role in roles]

    assert role_ids == sorted(role_ids)
    assert {"architect", "developer", "qa_engineer", "security_reviewer", "code_reviewer"} <= set(role_ids)


def test_low_risk_bugfix_builds_team_and_sequential_task_dag_without_executing():
    plan = plan_workforce(
        item(),
        task_type="bugfix",
        risk="low",
        requested_autonomy="L2",
    )

    assert plan["team_pattern"] == "hybrid"
    assert plan["autonomy_model"] == "graduated"
    assert plan["effective_autonomy"] == "L2"
    assert plan["roles"] == ["product_analyst", "developer", "qa_engineer", "code_reviewer"]
    assert len(plan["tasks"]) == 4
    assert plan["tasks"][0]["depends_on"] == []
    assert plan["tasks"][1]["depends_on"] == [plan["tasks"][0]["task_id"]]
    assert plan["execution_enabled"] is False
    assert plan["dispatch_performed"] is False
    assert plan["team_fully_staffed"] is False


def test_high_risk_clamps_autonomy_to_assist_and_requires_human_approval():
    plan = plan_workforce(
        item(),
        task_type="feature",
        risk="high",
        requested_autonomy="L4",
    )

    assert plan["effective_autonomy"] == "L0"
    assert plan["autonomy_clamped"] is True
    assert plan["human_approval_required"] is True
    assert "security_reviewer" in plan["roles"]
    assert plan["execution_ready"] is False


def test_qualified_candidates_are_assigned_by_role_and_reviewer_is_independent():
    candidates = [
        candidate("analyst-1", ["product_analyst"], ["analysis"]),
        candidate("developer-1", ["developer"], ["code_change"]),
        candidate("qa-1", ["qa_engineer"], ["verification"]),
        candidate("reviewer-1", ["code_reviewer"], ["review"]),
    ]
    plan = plan_workforce(
        item(),
        task_type="bugfix",
        risk="low",
        requested_autonomy="L2",
        candidates=candidates,
        qualification_verifier=verifier,
    )

    assigned = {entry["role_id"]: entry["executor_id"] for entry in plan["assignments"]}
    assert assigned == {
        "product_analyst": "analyst-1",
        "developer": "developer-1",
        "qa_engineer": "qa-1",
        "code_reviewer": "reviewer-1",
    }
    assert plan["team_fully_staffed"] is True
    assert plan["execution_ready"] is False
    assert plan["staffing_complete"] is True
    assert plan["execution_enabled"] is False


def test_missing_qualification_verifier_fails_closed():
    candidate_item = candidate("developer-1", ["developer"], ["code_change"])
    plan = plan_workforce(
        item(),
        task_type="bugfix",
        risk="low",
        candidates=[candidate_item],
    )

    developer = next(entry for entry in plan["assignments"] if entry["role_id"] == "developer")
    assert developer["assignment_status"] == "unassigned"
    assert plan["team_fully_staffed"] is False


def test_truthy_non_boolean_qualification_is_not_accepted():
    candidate_item = candidate("developer-1", ["developer"], ["code_change"])
    plan = plan_workforce(
        item(),
        task_type="bugfix",
        risk="low",
        candidates=[candidate_item],
        qualification_verifier=lambda _claim: 1,
    )

    developer = next(entry for entry in plan["assignments"] if entry["role_id"] == "developer")
    assert developer["assignment_status"] == "unassigned"


def test_same_executor_cannot_implement_and_review():
    shared = candidate(
        "multi-role",
        ["product_analyst", "developer", "qa_engineer", "code_reviewer"],
        ["analysis", "code_change", "verification", "review"],
    )
    plan = plan_workforce(
        item(),
        task_type="bugfix",
        risk="low",
        candidates=[shared],
        qualification_verifier=verifier,
    )

    assigned = {entry["role_id"]: entry["executor_id"] for entry in plan["assignments"]}
    assert assigned["developer"] == "multi-role"
    assert assigned["code_reviewer"] is None


def test_executor_cannot_be_reused_for_architect_and_security_review():
    shared = candidate(
        "architect-security",
        ["product_analyst", "architect", "security_reviewer", "code_reviewer"],
        ["analysis", "design", "security_review", "review"],
    )
    plan = plan_workforce(
        item(),
        task_type="architecture",
        risk="high",
        candidates=[shared],
        qualification_verifier=verifier,
    )

    assigned = {entry["role_id"]: entry["executor_id"] for entry in plan["assignments"]}
    assert assigned["architect"] == "architect-security"
    assert assigned["security_reviewer"] is None
    assert assigned["code_reviewer"] is None


def test_candidate_order_does_not_change_plan_digest():
    first = candidate("dev-a", ["developer"], ["code_change"])
    second = candidate("dev-b", ["developer"], ["code_change"])
    kwargs = {
        "task_type": "bugfix",
        "risk": "low",
        "candidates": [first, second],
        "qualification_verifier": verifier,
    }

    left = plan_workforce(item(), **kwargs)
    right = plan_workforce(item(), **{**kwargs, "candidates": [second, first]})

    assert left["plan_digest"] == right["plan_digest"]
    assert next(x for x in left["assignments"] if x["role_id"] == "developer")["executor_id"] == "dev-a"


@pytest.mark.parametrize(
    ("task_type", "risk", "autonomy"),
    [("unknown", "low", "L0"), ("bugfix", "unknown", "L0"), ("bugfix", "low", "L5")],
)
def test_unknown_task_risk_and_autonomy_are_rejected(task_type, risk, autonomy):
    with pytest.raises(WorkforceError):
        plan_workforce(
            item(),
            task_type=task_type,
            risk=risk,
            requested_autonomy=autonomy,
        )


def test_work_item_requires_acceptance_criteria():
    with pytest.raises(WorkforceError, match="acceptance_criteria"):
        plan_workforce(
            item(acceptance_criteria=[]),
            task_type="bugfix",
            risk="low",
        )


def test_duplicate_executor_ids_are_rejected():
    one = candidate("duplicate", ["developer"], ["code_change"])
    two = candidate("duplicate", ["qa_engineer"], ["verification"])
    with pytest.raises(WorkforceError, match="unique"):
        plan_workforce(
            item(),
            task_type="bugfix",
            risk="low",
            candidates=[one, two],
            qualification_verifier=verifier,
        )


def test_plan_digest_is_sha256_of_canonical_plan_without_digest_field():
    plan = plan_workforce(item(), task_type="test", risk="low")
    digest = plan.pop("plan_digest")
    import json

    canonical = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    assert digest == hashlib.sha256(canonical).hexdigest()
