from __future__ import annotations

import pytest

from software_factory.sdd_contracts import (
    SDDContractError,
    validate_specification,
    validate_task_dag,
)


def specification():
    return {
        "schema_version": 1,
        "artifact_type": "specification",
        "artifact_id": "transitx.routes.v1",
        "project_id": "transitx",
        "work_item_id": "wi-001",
        "title": "Route search",
        "problem_statement": "Users need to find available routes.",
        "goals": ["Return matching route options."],
        "non_goals": ["Collect payment."],
        "requirements": [
            {"id": "REQ-001", "statement": "Search routes by origin and destination.", "kind": "functional", "priority": "P1"},
            {"id": "REQ-002", "statement": "Return an empty result when no route matches.", "kind": "functional", "priority": "P1"},
        ],
        "acceptance_criteria": [
            {"id": "AC-001", "requirement_ids": ["REQ-001"], "given": "routes exist", "when": "a user searches", "then": "matching routes are returned", "verification_method": "service test"},
            {"id": "AC-002", "requirement_ids": ["REQ-002"], "given": "no route matches", "when": "a user searches", "then": "an empty result is returned", "verification_method": "service test"},
        ],
        "success_criteria": [
            {"id": "SC-001", "metric": "Search completion", "target": "under 2 seconds", "measurement": "automated performance test"},
        ],
        "assumptions": [{"id": "ASM-001", "statement": "Route data is available.", "impact": "Search depends on current route inventory."}],
        "dependencies": [{"id": "DEP-001", "description": "Route inventory service", "owner": "Factory project"}],
        "unresolved_questions": [{"id": "Q-001", "question": "Should cancelled trips be hidden?", "blocking": True}],
    }


def task_dag():
    return {
        "schema_version": 1,
        "artifact_type": "task_dag",
        "artifact_id": "transitx.routes.tasks.v1",
        "work_item_id": "wi-001",
        "specification_id": "transitx.routes.v1",
        "tasks": [
            {
                "id": "TASK-001", "title": "Implement route query", "outcome": "Route query service returns matches.",
                "requirement_ids": ["REQ-001"], "acceptance_criteria_ids": ["AC-001"],
                "depends_on": [], "executor_role": "implementer", "risk_level": "medium",
                "verification_method": "service tests", "parallelizable": False,
                "technical_enabler_rationale": None,
            },
            {
                "id": "TASK-002", "title": "Handle empty results", "outcome": "No-match queries return an empty list.",
                "requirement_ids": ["REQ-002"], "acceptance_criteria_ids": ["AC-002"],
                "depends_on": ["TASK-001"], "executor_role": "implementer", "risk_level": "low",
                "verification_method": "service tests", "parallelizable": False,
                "technical_enabler_rationale": None,
            },
        ],
    }


def test_specification_accepts_valid_versioned_artifact():
    result = validate_specification(specification())
    assert result["schema_version"] == 1
    assert result["artifact_type"] == "specification"


def test_specification_rejects_unknown_fields_and_missing_coverage():
    extra = specification()
    extra["agent_instruction"] = "execute immediately"
    with pytest.raises(SDDContractError, match="unknown"):
        validate_specification(extra)

    uncovered = specification()
    uncovered["acceptance_criteria"].pop()
    with pytest.raises(SDDContractError, match="lack acceptance coverage"):
        validate_specification(uncovered)


def test_specification_rejects_duplicate_ids_and_wrong_id_prefix():
    duplicate = specification()
    duplicate["requirements"][1]["id"] = "REQ-001"
    with pytest.raises(SDDContractError, match="duplicate requirement"):
        validate_specification(duplicate)

    malformed = specification()
    malformed["acceptance_criteria"][0]["id"] = "TEST-001"
    with pytest.raises(SDDContractError, match="AC-NNN"):
        validate_specification(malformed)


def test_task_dag_accepts_valid_traceable_acyclic_graph():
    result = validate_task_dag(task_dag(), specification=specification())
    assert len(result["tasks"]) == 2


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda dag: dag["tasks"][1].update(depends_on=["TASK-999"]), "unknown task"),
        (lambda dag: dag["tasks"][0].update(depends_on=["TASK-002"]), "cycle"),
        (lambda dag: dag["tasks"][0].update(requirement_ids=["REQ-999"]), "unknown IDs"),
        (lambda dag: dag["tasks"][0].update(parallelizable="yes"), "must be a boolean"),
        (lambda dag: dag["tasks"][0].update(status="done"), "unknown"),
    ],
)
def test_task_dag_rejects_invalid_graph_or_authority_fields(mutate, message):
    dag = task_dag()
    mutate(dag)
    with pytest.raises(SDDContractError, match=message):
        validate_task_dag(dag, specification=specification())


def test_task_dag_requires_matching_specification_and_work_item():
    dag = task_dag()
    dag["specification_id"] = "another.spec"
    with pytest.raises(SDDContractError, match="does not match specification"):
        validate_task_dag(dag, specification=specification())


def test_task_dag_requires_rationale_for_unlinked_enabler():
    dag = task_dag()
    task = dag["tasks"][0]
    task["requirement_ids"] = []
    task["acceptance_criteria_ids"] = []
    with pytest.raises(SDDContractError, match="technical_enabler_rationale"):
        validate_task_dag(dag, specification=specification())
    task["technical_enabler_rationale"] = "Shared schema migration required by the platform."
    assert validate_task_dag(dag, specification=specification())["artifact_type"] == "task_dag"

def test_task_dag_requires_acceptance_criteria_for_each_requirement():
    dag = task_dag()
    dag["tasks"][0]["acceptance_criteria_ids"] = []
    with pytest.raises(SDDContractError, match="must cover"):
        validate_task_dag(dag, specification=specification())


def test_untrusted_enum_values_fail_with_contract_error_not_type_error():
    spec = specification()
    spec["requirements"][0]["kind"] = []
    with pytest.raises(SDDContractError, match="kind is unsupported"):
        validate_specification(spec)
