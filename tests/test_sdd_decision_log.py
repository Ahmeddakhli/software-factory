from __future__ import annotations

import pytest

from software_factory.sdd_contracts import SDDContractError, validate_decision_log


def specification():
    return {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "demo.spec.v1", "project_id": "demo", "work_item_id": "wi-1",
        "title": "Demo", "problem_statement": "Clarify an ambiguous behavior.",
        "goals": ["Resolve scope."], "non_goals": [],
        "requirements": [{"id": "REQ-001", "statement": "Handle cancelled trips.", "kind": "functional", "priority": "P1"}],
        "acceptance_criteria": [{
            "id": "AC-001", "requirement_ids": ["REQ-001"], "given": "a trip is cancelled",
            "when": "search runs", "then": "the policy is applied", "verification_method": "unit test",
        }],
        "success_criteria": [{"id": "SC-001", "metric": "clarity", "target": "explicit policy", "measurement": "review"}],
        "assumptions": [], "dependencies": [],
        "unresolved_questions": [{"id": "Q-001", "question": "Should cancelled trips be hidden?", "blocking": True}],
    }


def decision_log():
    return {
        "schema_version": 1, "artifact_type": "decision_log",
        "artifact_id": "demo.decisions.v1", "project_id": "demo", "work_item_id": "wi-1",
        "specification_id": "demo.spec.v1", "decisions": [],
        "open_questions": [{"id": "Q-001", "question": "Should cancelled trips be hidden?", "blocking": True}],
    }


def test_decision_log_preserves_open_specification_questions():
    result = validate_decision_log(decision_log(), specification=specification())
    assert result["open_questions"][0]["id"] == "Q-001"


def test_agent_recommendation_cannot_close_a_question():
    log = decision_log()
    log["decisions"] = [{
        "id": "DEC-001", "question_id": "Q-001",
        "alternatives": ["Hide cancelled trips", "Show cancelled trips"],
        "selected_option": "Hide cancelled trips",
        "rationale": "Reduces confusion in search results.",
        "decision_owner": "analyst",
        "decision_source": "agent_recommendation",
        "approval_required": False,
        "owner_decision_ref": None,
    }]
    log["open_questions"] = []
    with pytest.raises(SDDContractError, match="recommendations and approval-required"):
        validate_decision_log(log, specification=specification())


def test_owner_input_can_resolve_only_without_additional_approval():
    log = decision_log()
    log["decisions"] = [{
        "id": "DEC-001", "question_id": "Q-001",
        "alternatives": ["Hide cancelled trips", "Show cancelled trips"],
        "selected_option": "Hide cancelled trips",
        "rationale": "Owner chose to hide them from default search.",
        "decision_owner": "human_owner",
        "decision_source": "owner_input",
        "approval_required": False,
        "owner_decision_ref": "owner-event:decision-001",
    }]
    log["open_questions"] = []
    assert validate_decision_log(log, specification=specification())["decisions"][0]["id"] == "DEC-001"


def test_approval_required_owner_input_remains_open():
    log = decision_log()
    log["decisions"] = [{
        "id": "DEC-001", "question_id": "Q-001",
        "alternatives": ["Hide cancelled trips", "Show cancelled trips"],
        "selected_option": "Hide cancelled trips",
        "rationale": "Proposed behavior pending additional approval.",
        "decision_owner": "human_owner",
        "decision_source": "owner_input",
        "approval_required": True,
        "owner_decision_ref": "owner-event:decision-001",
    }]
    assert validate_decision_log(log, specification=specification())["open_questions"]


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda log: log.update(work_item_id="other"), "does not match specification"),
        (lambda log: log["open_questions"][0].update(question="different question"), "does not match the specification"),
        (lambda log: log["open_questions"].clear(), "account for every specification question"),
        (lambda log: log["decisions"].append({
            "id": "DEC-001", "question_id": "Q-999", "alternatives": ["A", "B"],
            "selected_option": "A", "rationale": "Reason", "decision_owner": "owner",
            "decision_source": "owner_input", "approval_required": False,
            "owner_decision_ref": "event:1",
        }), "does not exist in the specification"),
    ],
)
def test_decision_log_rejects_scope_or_question_drift(mutate, message):
    log = decision_log()
    mutate(log)
    with pytest.raises(SDDContractError, match=message):
        validate_decision_log(log, specification=specification())


def test_decision_log_rejects_forged_approval_field():
    log = decision_log()
    log["approved"] = True
    with pytest.raises(SDDContractError, match="unknown"):
        validate_decision_log(log, specification=specification())
