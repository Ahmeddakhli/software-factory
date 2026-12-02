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
