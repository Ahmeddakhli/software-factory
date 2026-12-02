"""Versioned, Factory-owned SDD artifact contract validation.

This module validates declarative planning artifacts only. It does not create
WorkItems, approve gates, schedule tasks, dispatch agents, or execute code.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

SCHEMA_VERSION = 1
_MAX_TEXT = 8_000
_MAX_ITEMS = 500
_ID = re.compile(r"^[A-Z][A-Z0-9]*-[0-9]{3,6}$")
_ARTIFACT_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$")
_RISK_LEVELS = {"low", "medium", "high", "critical"}
_EXECUTOR_ROLES = {
    "analyst", "architect", "planner", "implementer", "reviewer",
    "verifier", "security_reviewer", "human_owner",
}
_REQUIREMENT_KINDS = {
    "functional", "non_functional", "security", "performance",
    "reliability", "data", "operational",
}
_PRIORITIES = {"P0", "P1", "P2", "P3"}


class SDDContractError(ValueError):
    """Raised when a Factory-owned SDD artifact violates its v1 contract."""


def validate_specification(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and return a JSON-compatible v1 specification."""
    data = _object(value, "specification")
    _exact_keys(data, {
        "schema_version", "artifact_type", "artifact_id", "project_id",
        "work_item_id", "title", "problem_statement", "goals", "non_goals",
        "requirements", "acceptance_criteria", "success_criteria",
        "assumptions", "dependencies", "unresolved_questions",
    }, "specification")
    _header(data, "specification")
    _text(data["title"], "title", 256)
    _text(data["problem_statement"], "problem_statement", _MAX_TEXT)
    _string_list(data["goals"], "goals", minimum=1)
    _string_list(data["non_goals"], "non_goals")
    requirements = _records(data["requirements"], "requirements", minimum=1)
    requirement_ids: set[str] = set()
    for index, item in enumerate(requirements):
        where = f"requirements[{index}]"
        _exact_keys(item, {"id", "statement", "kind", "priority"}, where)
        _stable_id(item["id"], f"{where}.id", "REQ")
        if item["id"] in requirement_ids:
            raise SDDContractError(f"duplicate requirement id: {item['id']}")
        requirement_ids.add(item["id"])
        _text(item["statement"], f"{where}.statement", _MAX_TEXT)
        _enum(item["kind"], _REQUIREMENT_KINDS, f"{where}.kind")
        _enum(item["priority"], _PRIORITIES, f"{where}.priority")

    criteria = _records(data["acceptance_criteria"], "acceptance_criteria", minimum=1)
    criterion_ids: set[str] = set()
    criterion_requirements: dict[str, set[str]] = {}
    covered_requirements: set[str] = set()
    for index, item in enumerate(criteria):
        where = f"acceptance_criteria[{index}]"
        _exact_keys(item, {"id", "requirement_ids", "given", "when", "then", "verification_method"}, where)
        _stable_id(item["id"], f"{where}.id", "AC")
        if item["id"] in criterion_ids:
            raise SDDContractError(f"duplicate acceptance criterion id: {item['id']}")
        criterion_ids.add(item["id"])
        refs = _reference_list(item["requirement_ids"], f"{where}.requirement_ids", requirement_ids)
        criterion_requirements[item["id"]] = refs
        covered_requirements.update(refs)
        for field in ("given", "when", "then", "verification_method"):
            _text(item[field], f"{where}.{field}", _MAX_TEXT)
    missing = requirement_ids - covered_requirements
    if missing:
        raise SDDContractError(f"requirements lack acceptance coverage: {', '.join(sorted(missing))}")

    success = _records(data["success_criteria"], "success_criteria", minimum=1)
    _validate_identified_text_records(success, "success_criteria", "SC", {"metric", "target", "measurement"})
    _validate_identified_text_records(_records(data["assumptions"], "assumptions"), "assumptions", "ASM", {"statement", "impact"})
    _validate_identified_text_records(_records(data["dependencies"], "dependencies"), "dependencies", "DEP", {"description", "owner"})
    _validate_identified_text_records(_records(data["unresolved_questions"], "unresolved_questions"), "unresolved_questions", "Q", {"question", "blocking"})
    for index, item in enumerate(data["unresolved_questions"]):
        if type(item["blocking"]) is not bool:
            raise SDDContractError(f"unresolved_questions[{index}].blocking must be a boolean")
    return dict(data)


def validate_task_dag(
    value: Mapping[str, Any],
    *,
    specification: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate a declarative task DAG against its specification.

    Parallelizable is planning metadata only; this validator never dispatches.
    """
    spec = validate_specification(specification)
    data = _object(value, "task_dag")
    _exact_keys(data, {
        "schema_version", "artifact_type", "artifact_id", "work_item_id",
        "specification_id", "tasks",
    }, "task_dag")
    _header(data, "task_dag")
    if data["work_item_id"] != spec["work_item_id"]:
        raise SDDContractError("task_dag.work_item_id does not match specification")
    if data["specification_id"] != spec["artifact_id"]:
        raise SDDContractError("task_dag.specification_id does not match specification")
    tasks = _records(data["tasks"], "tasks", minimum=1)
    requirement_ids = {item["id"] for item in spec["requirements"]}
    criterion_ids = {item["id"] for item in spec["acceptance_criteria"]}
    criterion_requirements = {
        item["id"]: set(item["requirement_ids"])
        for item in spec["acceptance_criteria"]
    }
    task_ids: set[str] = set()
    dependencies: dict[str, list[str]] = {}
    for index, item in enumerate(tasks):
        where = f"tasks[{index}]"
        _exact_keys(item, {
            "id", "title", "outcome", "requirement_ids",
            "acceptance_criteria_ids", "depends_on", "executor_role",
            "risk_level", "verification_method", "parallelizable",
            "technical_enabler_rationale",
        }, where)
        _stable_id(item["id"], f"{where}.id", "TASK")
        if item["id"] in task_ids:
            raise SDDContractError(f"duplicate task id: {item['id']}")
        task_ids.add(item["id"])
        _text(item["title"], f"{where}.title", 256)
        _text(item["outcome"], f"{where}.outcome", _MAX_TEXT)
        req_refs = _reference_list(item["requirement_ids"], f"{where}.requirement_ids", requirement_ids, allow_empty=True)
        ac_refs = _reference_list(item["acceptance_criteria_ids"], f"{where}.acceptance_criteria_ids", criterion_ids, allow_empty=True)
        rationale = item["technical_enabler_rationale"]
        if not req_refs:
            if ac_refs:
                raise SDDContractError(f"{where}.acceptance_criteria_ids must be empty for an unlinked technical enabler")
            _text(rationale, f"{where}.technical_enabler_rationale", _MAX_TEXT)
        elif rationale is not None:
            _text(rationale, f"{where}.technical_enabler_rationale", _MAX_TEXT, allow_empty=True)
        _enum(item["executor_role"], _EXECUTOR_ROLES, f"{where}.executor_role")
        _enum(item["risk_level"], _RISK_LEVELS, f"{where}.risk_level")
        if req_refs:
            if not ac_refs:
                raise SDDContractError(f"{where}.acceptance_criteria_ids must cover its requirement_ids")
            linked_requirements = set().union(*(criterion_requirements[criterion_id] for criterion_id in ac_refs))
            if not req_refs <= linked_requirements:
                raise SDDContractError(f"{where}.acceptance_criteria_ids do not cover its requirement_ids")
        _text(item["verification_method"], f"{where}.verification_method", _MAX_TEXT)
        if type(item["parallelizable"]) is not bool:
            raise SDDContractError(f"{where}.parallelizable must be a boolean")
        dependencies[item["id"]] = _id_list(item["depends_on"], f"{where}.depends_on")
    for task_id, parents in dependencies.items():
        if len(parents) != len(set(parents)):
            raise SDDContractError(f"task {task_id} contains duplicate dependencies")
        for parent in parents:
            if parent not in task_ids:
                raise SDDContractError(f"task {task_id} depends on unknown task {parent}")
            if parent == task_id:
                raise SDDContractError(f"task {task_id} cannot depend on itself")
    _assert_acyclic(dependencies)
    return dict(data)


def validate_technical_plan(
    value: Mapping[str, Any],
    *,
    specification: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate a technical plan bound to one specification artifact."""
    spec = validate_specification(specification)
    data = _object(value, "technical_plan")
    _exact_keys(data, {
        "schema_version", "artifact_type", "artifact_id", "project_id",
        "work_item_id", "specification_id", "summary", "affected_components",
        "data_changes", "security_controls", "runtime_requirements",
        "model_and_egress", "verification_strategy", "rollout_and_recovery",
        "alternatives", "policy_check",
    }, "technical_plan")
    _header(data, "technical_plan")
    if data["project_id"] != spec["project_id"] or data["work_item_id"] != spec["work_item_id"]:
        raise SDDContractError("technical_plan project or WorkItem does not match specification")
    if data["specification_id"] != spec["artifact_id"]:
        raise SDDContractError("technical_plan.specification_id does not match specification")
    _text(data["summary"], "summary", _MAX_TEXT)

    components = _records(data["affected_components"], "affected_components", minimum=1)
    _validate_plan_records(components, "affected_components", "COMP", {"path", "change"})
    changes = _records(data["data_changes"], "data_changes")
    _validate_plan_records(
        changes, "data_changes", "DATA",
        {"description", "migration_required", "backward_compatible"},
        boolean_fields={"migration_required", "backward_compatible"},
    )
    _string_list(data["security_controls"], "security_controls", minimum=1)

    runtime = _object(data["runtime_requirements"], "runtime_requirements")
    _exact_keys(runtime, {
        "target_environment", "required_isolation", "network_access", "secrets_required",
    }, "runtime_requirements")
    _enum(runtime["target_environment"], {"local", "development", "preview", "staging", "production"}, "runtime_requirements.target_environment")
    _enum(runtime["required_isolation"], {"none", "process", "container", "vm", "managed_sandbox"}, "runtime_requirements.required_isolation")
    _enum(runtime["network_access"], {"none", "allowlisted", "required"}, "runtime_requirements.network_access")
    if type(runtime["secrets_required"]) is not bool:
        raise SDDContractError("runtime_requirements.secrets_required must be a boolean")

    model = _object(data["model_and_egress"], "model_and_egress")
    _exact_keys(model, {
        "model_required", "data_classification", "remote_egress",
        "provider_constraints", "estimated_cost_microusd",
    }, "model_and_egress")
    if type(model["model_required"]) is not bool:
        raise SDDContractError("model_and_egress.model_required must be a boolean")
    _enum(model["data_classification"], {"public", "internal", "confidential", "restricted"}, "model_and_egress.data_classification")
    _enum(model["remote_egress"], {"not_required", "denied", "approval_required"}, "model_and_egress.remote_egress")
    _string_list(model["provider_constraints"], "model_and_egress.provider_constraints")
    cost = model["estimated_cost_microusd"]
    if type(cost) is not int or cost < 0:
        raise SDDContractError("model_and_egress.estimated_cost_microusd must be a non-negative integer")
    if not model["model_required"] and (model["remote_egress"] != "not_required" or cost != 0):
        raise SDDContractError("model egress and estimated cost must be not_required/zero when no model is required")

    _string_list(data["verification_strategy"], "verification_strategy", minimum=1)
    rollout = _object(data["rollout_and_recovery"], "rollout_and_recovery")
    _exact_keys(rollout, {
        "rollout_strategy", "health_checks", "rollback_strategy", "rollback_trigger",
    }, "rollout_and_recovery")
    _text(rollout["rollout_strategy"], "rollout_and_recovery.rollout_strategy", _MAX_TEXT)
    _string_list(rollout["health_checks"], "rollout_and_recovery.health_checks", minimum=1)
    _text(rollout["rollback_strategy"], "rollout_and_recovery.rollback_strategy", _MAX_TEXT)
    _text(rollout["rollback_trigger"], "rollout_and_recovery.rollback_trigger", _MAX_TEXT)

    alternatives = _records(data["alternatives"], "alternatives", minimum=1)
    _validate_plan_records(alternatives, "alternatives", "ALT", {"option", "rationale_for_rejection"})
    policy = _object(data["policy_check"], "policy_check")
    _exact_keys(policy, {"status", "findings", "independent_review_required"}, "policy_check")
    _enum(policy["status"], {"proposed", "blocked", "ready_for_review"}, "policy_check.status")
    _string_list(policy["findings"], "policy_check.findings")
    if type(policy["independent_review_required"]) is not bool:
        raise SDDContractError("policy_check.independent_review_required must be a boolean")
    return dict(data)


def _validate_plan_records(
    records: list[dict[str, Any]],
    where: str,
    prefix: str,
    fields: set[str],
    *,
    boolean_fields: set[str] | None = None,
) -> None:
    seen: set[str] = set()
    boolean_fields = boolean_fields or set()
    for index, item in enumerate(records):
        location = f"{where}[{index}]"
        _exact_keys(item, {"id", *fields}, location)
        _stable_id(item["id"], f"{location}.id", prefix)
        if item["id"] in seen:
            raise SDDContractError(f"duplicate {where} id: {item['id']}")
        seen.add(item["id"])
        for field in fields:
            if field in boolean_fields:
                if type(item[field]) is not bool:
                    raise SDDContractError(f"{location}.{field} must be a boolean")
            else:
                _text(item[field], f"{location}.{field}", _MAX_TEXT)


def validate_decision_log(
    value: Mapping[str, Any],
    *,
    specification: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate clarification decisions without granting approval authority."""
    spec = validate_specification(specification)
    data = _object(value, "decision_log")
    _exact_keys(data, {
        "schema_version", "artifact_type", "artifact_id", "project_id",
        "work_item_id", "specification_id", "decisions", "open_questions",
    }, "decision_log")
    _header(data, "decision_log")
    if data["project_id"] != spec["project_id"] or data["work_item_id"] != spec["work_item_id"]:
        raise SDDContractError("decision_log project or WorkItem does not match specification")
    if data["specification_id"] != spec["artifact_id"]:
        raise SDDContractError("decision_log.specification_id does not match specification")

    source_questions = {item["id"]: item for item in spec["unresolved_questions"]}
    decisions = _records(data["decisions"], "decisions")
    resolved_questions: set[str] = set()
    decision_questions: set[str] = set()
    decision_ids: set[str] = set()
    questions_that_must_remain_open: set[str] = set()
    for index, item in enumerate(decisions):
        where = f"decisions[{index}]"
        _exact_keys(item, {
            "id", "question_id", "alternatives", "selected_option", "rationale",
            "decision_owner", "decision_source", "approval_required",
            "owner_decision_ref",
        }, where)
        _stable_id(item["id"], f"{where}.id", "DEC")
        if item["id"] in decision_ids:
            raise SDDContractError(f"duplicate decision id: {item['id']}")
        decision_ids.add(item["id"])
        question_id = item["question_id"]
        _stable_id(question_id, f"{where}.question_id", "Q")
        if question_id not in source_questions:
            raise SDDContractError(f"{where}.question_id does not exist in the specification")
        if question_id in decision_questions:
            raise SDDContractError(f"question {question_id} has multiple decision records")
        decision_questions.add(question_id)
        alternatives = _string_list(item["alternatives"], f"{where}.alternatives", minimum=2)
        if item["selected_option"] not in alternatives:
            raise SDDContractError(f"{where}.selected_option must match one of its alternatives")
        _text(item["rationale"], f"{where}.rationale", _MAX_TEXT)
        _text(item["decision_owner"], f"{where}.decision_owner", 128)
        _enum(item["decision_source"], {"agent_recommendation", "owner_input"}, f"{where}.decision_source")
        if type(item["approval_required"]) is not bool:
            raise SDDContractError(f"{where}.approval_required must be a boolean")
        owner_ref = item["owner_decision_ref"]
        if item["decision_source"] == "owner_input":
            _text(owner_ref, f"{where}.owner_decision_ref", 512)
        elif owner_ref is not None:
            raise SDDContractError(f"{where}.owner_decision_ref must be null for agent recommendations")
        if item["decision_source"] == "agent_recommendation" or item["approval_required"]:
            questions_that_must_remain_open.add(question_id)
        else:
            resolved_questions.add(question_id)

    open_questions = _records(data["open_questions"], "open_questions")
    open_ids: set[str] = set()
    for index, item in enumerate(open_questions):
        where = f"open_questions[{index}]"
        _exact_keys(item, {"id", "question", "blocking"}, where)
        _stable_id(item["id"], f"{where}.id", "Q")
        if item["id"] not in source_questions:
            raise SDDContractError(f"{where}.id does not exist in the specification")
        if item["id"] in open_ids:
            raise SDDContractError(f"duplicate open question id: {item['id']}")
        open_ids.add(item["id"])
        _text(item["question"], f"{where}.question", _MAX_TEXT)
        if item["question"] != source_questions[item["id"]]["question"]:
            raise SDDContractError(f"{where}.question does not match the specification")
        if type(item["blocking"]) is not bool:
            raise SDDContractError(f"{where}.blocking must be a boolean")
        if item["blocking"] != source_questions[item["id"]]["blocking"]:
            raise SDDContractError(f"{where}.blocking does not match the specification")

    all_questions = set(source_questions)
    if not questions_that_must_remain_open <= open_ids:
        raise SDDContractError("recommendations and approval-required decisions must remain open")
    if resolved_questions | open_ids != all_questions or resolved_questions & open_ids:
        raise SDDContractError("decision_log must account for every specification question exactly once")
    for question_id in resolved_questions - open_ids:
        decision = next(item for item in decisions if item["question_id"] == question_id)
        if decision["decision_source"] != "owner_input" or decision["approval_required"]:
            raise SDDContractError("only owner input without a further approval requirement can resolve a question")
    return dict(data)


def validate_sdd_artifact(value: Mapping[str, Any], *, specification: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Dispatch validation by artifact_type; unknown types fail closed."""
    data = _object(value, "artifact")
    kind = data.get("artifact_type")
    if kind == "specification":
        if specification is not None:
            raise SDDContractError("specification must not be supplied when validating a specification")
        return validate_specification(data)
    if kind == "task_dag":
        if specification is None:
            raise SDDContractError("task_dag validation requires its specification")
        return validate_task_dag(data, specification=specification)
    if kind == "technical_plan":
        if specification is None:
            raise SDDContractError("technical_plan validation requires its specification")
        return validate_technical_plan(data, specification=specification)
    if kind == "decision_log":
        if specification is None:
            raise SDDContractError("decision_log validation requires its specification")
        return validate_decision_log(data, specification=specification)
    raise SDDContractError("unsupported SDD artifact_type")


def _object(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise SDDContractError(f"{where} must be an object with string keys")
    return dict(value)


def _exact_keys(value: dict[str, Any], expected: set[str], where: str) -> None:
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        details = []
        if missing:
            details.append(f"missing: {', '.join(missing)}")
        if extra:
            details.append(f"unknown: {', '.join(extra)}")
        raise SDDContractError(f"{where} has invalid fields ({'; '.join(details)})")


def _header(data: dict[str, Any], kind: str) -> None:
    if type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION:
        raise SDDContractError("unsupported SDD schema_version")
    if data["artifact_type"] != kind:
        raise SDDContractError(f"artifact_type must be {kind}")
    for field in ("artifact_id", "project_id", "work_item_id"):
        if field in data:
            _artifact_id(data[field], field)
    if kind == "task_dag":
        _artifact_id(data["specification_id"], "specification_id")


def _enum(value: Any, allowed: set[str], where: str) -> None:
    if not isinstance(value, str) or value not in allowed:
        raise SDDContractError(f"{where} is unsupported")


def _artifact_id(value: Any, where: str) -> None:
    if not isinstance(value, str) or not _ARTIFACT_ID.fullmatch(value):
        raise SDDContractError(f"{where} must be a bounded stable identifier")


def _stable_id(value: Any, where: str, prefix: str) -> None:
    if not isinstance(value, str) or not _ID.fullmatch(value) or not value.startswith(prefix + "-"):
        raise SDDContractError(f"{where} must use the {prefix}-NNN identifier format")


def _text(value: Any, where: str, maximum: int, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str) or len(value) > maximum:
        raise SDDContractError(f"{where} must be text of at most {maximum} characters")
    if not allow_empty and not value.strip():
        raise SDDContractError(f"{where} must not be empty")


def _string_list(value: Any, where: str, *, minimum: int = 0) -> list[str]:
    if not isinstance(value, list) or len(value) > _MAX_ITEMS or len(value) < minimum:
        raise SDDContractError(f"{where} must be a list containing {minimum}..{_MAX_ITEMS} items")
    for index, item in enumerate(value):
        _text(item, f"{where}[{index}]", _MAX_TEXT)
    return value


def _records(value: Any, where: str, *, minimum: int = 0) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > _MAX_ITEMS or len(value) < minimum:
        raise SDDContractError(f"{where} must be a list containing {minimum}..{_MAX_ITEMS} records")
    return [_object(item, f"{where}[{index}]") for index, item in enumerate(value)]


def _validate_identified_text_records(
    records: list[dict[str, Any]], where: str, prefix: str, fields: set[str]
) -> None:
    seen: set[str] = set()
    for index, item in enumerate(records):
        location = f"{where}[{index}]"
        _exact_keys(item, {"id", *fields}, location)
        _stable_id(item["id"], f"{location}.id", prefix)
        if item["id"] in seen:
            raise SDDContractError(f"duplicate {where} id: {item['id']}")
        seen.add(item["id"])
        for field in fields:
            if field == "blocking":
                continue
            _text(item[field], f"{location}.{field}", _MAX_TEXT)


def _id_list(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or len(value) > _MAX_ITEMS:
        raise SDDContractError(f"{where} must be a list of at most {_MAX_ITEMS} identifiers")
    result = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not _ID.fullmatch(item):
            raise SDDContractError(f"{where}[{index}] must use a stable ID format")
        result.append(item)
    return result


def _reference_list(
    value: Any, where: str, known: set[str], *, allow_empty: bool = False
) -> set[str]:
    refs = _id_list(value, where)
    if not allow_empty and not refs:
        raise SDDContractError(f"{where} must not be empty")
    if len(refs) != len(set(refs)):
        raise SDDContractError(f"{where} contains duplicate references")
    unknown = set(refs) - known
    if unknown:
        raise SDDContractError(f"{where} references unknown IDs: {', '.join(sorted(unknown))}")
    return set(refs)


def _assert_acyclic(graph: dict[str, list[str]]) -> None:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visiting:
            raise SDDContractError("task dependency graph contains a cycle")
        if node in visited:
            return
        visiting.add(node)
        for dependency in graph[node]:
            visit(dependency)
        visiting.remove(node)
        visited.add(node)

    for node in graph:
        visit(node)
