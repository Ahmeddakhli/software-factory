"""Versioned, Factory-owned SDD artifact contract validation.

This module validates declarative planning artifacts only. It does not create
WorkItems, approve gates, schedule tasks, dispatch agents, or execute code.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath
from datetime import datetime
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


def validate_analysis_report(
    value: Mapping[str, Any],
    *,
    specification: Mapping[str, Any],
    technical_plan: Mapping[str, Any],
    task_dag: Mapping[str, Any],
    decision_log: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a cross-artifact readiness report; never grant gate authority."""
    spec = validate_specification(specification)
    plan = validate_technical_plan(technical_plan, specification=spec)
    dag = validate_task_dag(task_dag, specification=spec)
    decisions = (
        validate_decision_log(decision_log, specification=spec)
        if decision_log is not None else None
    )
    data = _object(value, "analysis_report")
    _exact_keys(data, {
        "schema_version", "artifact_type", "artifact_id", "project_id",
        "work_item_id", "specification_id", "technical_plan_id", "task_dag_id",
        "decision_log_id", "readiness", "coverage", "unresolved_question_ids",
        "approval_requirements", "runtime_gate", "model_egress_gate",
        "findings", "checked_at", "limitations",
    }, "analysis_report")
    _header(data, "analysis_report")
    if data["project_id"] != spec["project_id"] or data["work_item_id"] != spec["work_item_id"]:
        raise SDDContractError("analysis_report project or WorkItem does not match specification")
    if data["specification_id"] != spec["artifact_id"]:
        raise SDDContractError("analysis_report.specification_id does not match specification")
    if data["technical_plan_id"] != plan["artifact_id"]:
        raise SDDContractError("analysis_report.technical_plan_id does not match technical plan")
    if data["task_dag_id"] != dag["artifact_id"]:
        raise SDDContractError("analysis_report.task_dag_id does not match task DAG")
    expected_decision_id = decisions["artifact_id"] if decisions is not None else None
    if data["decision_log_id"] != expected_decision_id:
        raise SDDContractError("analysis_report.decision_log_id does not match supplied decision log")

    task_requirements = set()
    task_criteria = set()
    for task in dag["tasks"]:
        task_requirements.update(task["requirement_ids"])
        task_criteria.update(task["acceptance_criteria_ids"])
    coverage = _object(data["coverage"], "coverage")
    _exact_keys(coverage, {"requirement_ids", "acceptance_criteria_ids"}, "coverage")
    reported_requirements = _reference_list(
        coverage["requirement_ids"], "coverage.requirement_ids",
        {item["id"] for item in spec["requirements"]}, allow_empty=True,
    )
    reported_criteria = _reference_list(
        coverage["acceptance_criteria_ids"], "coverage.acceptance_criteria_ids",
        {item["id"] for item in spec["acceptance_criteria"]}, allow_empty=True,
    )
    if reported_requirements != task_requirements or reported_criteria != task_criteria:
        raise SDDContractError("analysis_report coverage must exactly match task DAG traceability")
    all_requirements = {item["id"] for item in spec["requirements"]}
    all_criteria = {item["id"] for item in spec["acceptance_criteria"]}
    missing_coverage = (all_requirements - task_requirements) | (all_criteria - task_criteria)
    critical_task_ids = {
        item["id"] for item in dag["tasks"] if item["risk_level"] == "critical"
    }

    open_question_ids = (
        {item["id"] for item in decisions["open_questions"]}
        if decisions is not None
        else {item["id"] for item in spec["unresolved_questions"]}
    )
    reported_open = set(_id_list(data["unresolved_question_ids"], "unresolved_question_ids"))
    if reported_open != open_question_ids:
        raise SDDContractError("analysis_report unresolved questions do not match specification/decision log")

    approvals = _records(data["approval_requirements"], "approval_requirements")
    approval_ids: set[str] = set()
    for index, item in enumerate(approvals):
        where = f"approval_requirements[{index}]"
        _exact_keys(item, {"id", "kind", "reason", "owner_role", "source_question_id"}, where)
        _stable_id(item["id"], f"{where}.id", "APR")
        if item["id"] in approval_ids:
            raise SDDContractError(f"duplicate approval requirement id: {item['id']}")
        approval_ids.add(item["id"])
        _enum(item["kind"], {"owner_decision", "independent_review", "security_review", "model_egress", "release"}, f"{where}.kind")
        _text(item["reason"], f"{where}.reason", _MAX_TEXT)
        _enum(item["owner_role"], _EXECUTOR_ROLES, f"{where}.owner_role")
        source_question_id = item["source_question_id"]
        if item["kind"] == "owner_decision":
            _stable_id(source_question_id, f"{where}.source_question_id", "Q")
        elif source_question_id is not None:
            raise SDDContractError(f"{where}.source_question_id must be null for non-question approvals")
    if decisions is not None:
        required_decisions = {
            item["question_id"] for item in decisions["decisions"] if item["approval_required"]
        }
        recorded_decisions = {
            item["source_question_id"] for item in approvals if item["kind"] == "owner_decision"
        }
        if required_decisions != recorded_decisions:
            raise SDDContractError("owner-decision approval requirements must exactly match approval-required clarification IDs")
    elif any(item["kind"] == "owner_decision" for item in approvals):
        raise SDDContractError("owner_decision approval requirements need the matching decision log")
    if plan["policy_check"]["independent_review_required"] and not any(
        item["kind"] in {"independent_review", "security_review"} for item in approvals
    ):
        raise SDDContractError("approval_requirements must include the required independent review")
    if plan["model_and_egress"]["remote_egress"] == "approval_required" and not any(
        item["kind"] == "model_egress" for item in approvals
    ):
        raise SDDContractError("approval_requirements must include the required model egress approval")

    _enum(data["runtime_gate"], {"not_required", "external_qualification_required", "blocked"}, "runtime_gate")
    isolation = plan["runtime_requirements"]["required_isolation"]
    if isolation == "none" and data["runtime_gate"] != "not_required":
        raise SDDContractError("runtime_gate must be not_required when the plan declares no isolation requirement")
    if isolation != "none" and data["runtime_gate"] == "not_required":
        raise SDDContractError("runtime_gate cannot be not_required when isolation is required")
    expected_egress = {
        "not_required": "not_required",
        "denied": "denied",
        "approval_required": "approval_required",
    }[plan["model_and_egress"]["remote_egress"]]
    _enum(data["model_egress_gate"], {"not_required", "approval_required", "denied"}, "model_egress_gate")
    if data["model_egress_gate"] != expected_egress:
        raise SDDContractError("model_egress_gate does not match technical plan")

    known_reference_ids = (
        {item["id"] for item in spec["requirements"]}
        | {item["id"] for item in spec["acceptance_criteria"]}
        | {item["id"] for item in spec["success_criteria"]}
        | {item["id"] for item in spec["assumptions"]}
        | {item["id"] for item in spec["dependencies"]}
        | {item["id"] for item in spec["unresolved_questions"]}
        | {item["id"] for item in plan["affected_components"]}
        | {item["id"] for item in plan["data_changes"]}
        | {item["id"] for item in plan["alternatives"]}
        | {item["id"] for item in dag["tasks"]}
        | approval_ids
    )
    findings = _records(data["findings"], "findings")
    finding_ids: set[str] = set()
    severities: set[str] = set()
    for index, item in enumerate(findings):
        where = f"findings[{index}]"
        _exact_keys(item, {"id", "category", "severity", "summary", "references"}, where)
        _stable_id(item["id"], f"{where}.id", "FIND")
        if item["id"] in finding_ids:
            raise SDDContractError(f"duplicate finding id: {item['id']}")
        finding_ids.add(item["id"])
        _enum(item["category"], {
            "traceability", "ambiguity", "security", "privacy", "cost",
            "runtime", "verification", "approval", "consistency",
        }, f"{where}.category")
        _enum(item["severity"], {"info", "warning", "blocker"}, f"{where}.severity")
        severities.add(item["severity"])
        _text(item["summary"], f"{where}.summary", _MAX_TEXT)
        references = _id_list(item["references"], f"{where}.references")
        if len(references) != len(set(references)):
            raise SDDContractError(f"{where}.references contains duplicates")
        unknown_references = set(references) - known_reference_ids
        if unknown_references:
            raise SDDContractError(f"{where}.references contains unknown IDs: {', '.join(sorted(unknown_references))}")

    _text(data["checked_at"], "checked_at", 64)
    try:
        checked_at = datetime.fromisoformat(data["checked_at"])
    except ValueError as error:
        raise SDDContractError("checked_at must be an ISO-8601 timestamp with timezone") from error
    if checked_at.tzinfo is None:
        raise SDDContractError("checked_at must include an explicit timezone")
    _string_list(data["limitations"], "limitations")
    if missing_coverage and not any(
        item["category"] == "traceability" and item["severity"] == "blocker"
        and missing_coverage <= set(item["references"])
        for item in findings
    ):
        raise SDDContractError("missing task coverage requires a traceability blocker finding referencing each missing ID")
    if critical_task_ids and not any(
        item["category"] in {"security", "consistency"} and item["severity"] == "blocker"
        and critical_task_ids <= set(item["references"])
        for item in findings
    ):
        raise SDDContractError("critical-risk tasks require a security or consistency blocker finding referencing each task")
    blocking_open_questions = {
        item["id"] for item in spec["unresolved_questions"]
        if item["id"] in open_question_ids and item["blocking"]
    }
    nonblocking_open_questions = open_question_ids - blocking_open_questions
    if blocking_open_questions and not any(
        item["category"] == "ambiguity" and item["severity"] == "blocker"
        and blocking_open_questions <= set(item["references"])
        for item in findings
    ):
        raise SDDContractError("open blocking questions require an ambiguity blocker finding referencing each question")
    if nonblocking_open_questions and not any(
        item["category"] == "ambiguity" and item["severity"] == "warning"
        and nonblocking_open_questions <= set(item["references"])
        for item in findings
    ):
        raise SDDContractError("open non-blocking questions require an ambiguity warning referencing each question")
    if approvals and not any(
        item["category"] == "approval" and item["severity"] == "blocker"
        for item in findings
    ):
        raise SDDContractError("pending approval requirements require an approval blocker finding")
    if data["runtime_gate"] != "not_required" and not any(
        item["category"] == "runtime" and item["severity"] == "blocker"
        for item in findings
    ):
        raise SDDContractError("runtime qualification gate requires a runtime blocker finding")
    if data["model_egress_gate"] != "not_required" and not any(
        item["category"] in {"privacy", "security"} and item["severity"] == "blocker"
        for item in findings
    ):
        raise SDDContractError("model egress gate requires a security or privacy blocker finding")
    if plan["policy_check"]["status"] == "blocked" and not any(
        item["category"] == "consistency" and item["severity"] == "blocker"
        for item in findings
    ):
        raise SDDContractError("blocked technical plan requires a consistency blocker finding")

    expected_readiness = (
        "blocked" if "blocker" in severities
        else "ready_with_warnings" if "warning" in severities
        else "ready"
    )
    _enum(data["readiness"], {"ready", "ready_with_warnings", "blocked"}, "readiness")
    if data["readiness"] != expected_readiness:
        raise SDDContractError("readiness does not match finding severities")
    if data["readiness"] == "ready" and (
        blocking_open_questions or approvals or missing_coverage or critical_task_ids
    ):
        raise SDDContractError("analysis cannot be ready with blocking questions, approvals, missing coverage, or critical-risk tasks")
    return dict(data)


def validate_verification_evidence(
    value: Mapping[str, Any],
    *,
    specification: Mapping[str, Any],
    technical_plan: Mapping[str, Any],
    task_dag: Mapping[str, Any],
    analysis_report: Mapping[str, Any],
    decision_log: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a verification record without accepting it as trusted gate evidence."""
    spec = validate_specification(specification)
    plan = validate_technical_plan(technical_plan, specification=spec)
    dag = validate_task_dag(task_dag, specification=spec)
    analysis = validate_analysis_report(
        analysis_report, specification=spec, technical_plan=plan,
        task_dag=dag, decision_log=decision_log,
    )
    if analysis["readiness"] == "blocked":
        raise SDDContractError("verification evidence cannot bind to a blocked analysis report")

    data = _object(value, "verification_evidence")
    _exact_keys(data, {
        "schema_version", "artifact_type", "artifact_id", "project_id",
        "work_item_id", "specification_id", "task_dag_id", "analysis_report_id",
        "task_ids", "command", "environment", "source_revision", "changed_files",
        "started_at", "finished_at", "exit_code", "execution_classification",
        "project_code_executed", "runtime_qualification_status",
        "runtime_qualification_ref", "acceptance_criteria_covered",
        "acceptance_criteria_not_covered", "result", "output_reference",
        "output_sha256", "verifier_id", "verifier_role", "limitations",
    }, "verification_evidence")
    _header(data, "verification_evidence")
    if data["project_id"] != spec["project_id"] or data["work_item_id"] != spec["work_item_id"]:
        raise SDDContractError("verification_evidence project or WorkItem does not match specification")
    if data["specification_id"] != spec["artifact_id"]:
        raise SDDContractError("verification_evidence.specification_id does not match specification")
    if data["task_dag_id"] != dag["artifact_id"]:
        raise SDDContractError("verification_evidence.task_dag_id does not match task DAG")
    if data["analysis_report_id"] != analysis["artifact_id"]:
        raise SDDContractError("verification_evidence.analysis_report_id does not match analysis report")

    task_ids = _id_list(data["task_ids"], "task_ids")
    if not task_ids or len(task_ids) != len(set(task_ids)):
        raise SDDContractError("task_ids must contain unique task identifiers")
    known_tasks = {item["id"] for item in dag["tasks"]}
    if not set(task_ids) <= known_tasks:
        raise SDDContractError("verification_evidence references unknown task IDs")
    task_criteria = {
        criterion_id
        for task in dag["tasks"] if task["id"] in set(task_ids)
        for criterion_id in task["acceptance_criteria_ids"]
    }
    all_criteria = {item["id"] for item in spec["acceptance_criteria"]}
    covered = _reference_list(
        data["acceptance_criteria_covered"], "acceptance_criteria_covered",
        all_criteria, allow_empty=True,
    )
    not_covered = _reference_list(
        data["acceptance_criteria_not_covered"], "acceptance_criteria_not_covered",
        all_criteria, allow_empty=True,
    )
    if covered & not_covered or covered | not_covered != all_criteria:
        raise SDDContractError("covered and not-covered acceptance criteria must partition the specification")
    if not covered <= task_criteria:
        raise SDDContractError("covered acceptance criteria must belong to the selected tasks")

    _text(data["command"], "command", 2_048)
    environment = _object(data["environment"], "environment")
    _exact_keys(environment, {"os", "runtime", "runner"}, "environment")
    for field in ("os", "runtime", "runner"):
        _text(environment[field], f"environment.{field}", 128)
    revision = data["source_revision"]
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise SDDContractError("source_revision must be a full lowercase Git commit SHA")
    changed_files = _records(data["changed_files"], "changed_files")
    seen_paths: set[str] = set()
    for index, item in enumerate(changed_files):
        where = f"changed_files[{index}]"
        _exact_keys(item, {"path", "sha256"}, where)
        _text(item["path"], f"{where}.path", 512)
        path = item["path"]
        if path.startswith("/") or "\\" in path or "\x00" in path:
            raise SDDContractError(f"{where}.path must be a safe relative POSIX path")
        raw_parts = path.split("/")
        parsed = PurePosixPath(path)
        if (
            any(part in {"", ".", ".."} for part in raw_parts)
            or (parsed.parts and parsed.parts[0].endswith(":"))
        ):
            raise SDDContractError(f"{where}.path must not contain traversal or drive prefixes")
        if path in seen_paths:
            raise SDDContractError(f"duplicate changed file path: {path}")
        seen_paths.add(path)
        if not isinstance(item["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
            raise SDDContractError(f"{where}.sha256 must be a lowercase SHA-256 digest")

    _text(data["started_at"], "started_at", 64)
    _text(data["finished_at"], "finished_at", 64)
    try:
        started = datetime.fromisoformat(data["started_at"])
        finished = datetime.fromisoformat(data["finished_at"])
    except ValueError as error:
        raise SDDContractError("verification timestamps must be ISO-8601 with timezone") from error
    if started.tzinfo is None or finished.tzinfo is None:
        raise SDDContractError("verification timestamps must include explicit timezones")
    if finished < started:
        raise SDDContractError("finished_at must not precede started_at")
    if type(data["exit_code"]) is not int:
        raise SDDContractError("exit_code must be an integer")
    _enum(data["execution_classification"], {"fixture", "real"}, "execution_classification")
    if type(data["project_code_executed"]) is not bool:
        raise SDDContractError("project_code_executed must be a boolean")
    _enum(
        data["runtime_qualification_status"],
        {"not_required", "not_qualified", "reference_only"},
        "runtime_qualification_status",
    )
    qualification_ref = data["runtime_qualification_ref"]
    if data["project_code_executed"]:
        if data["execution_classification"] != "real":
            raise SDDContractError("project code execution cannot be classified as fixture")
        if data["runtime_qualification_status"] != "reference_only":
            raise SDDContractError("project code execution requires an external qualification reference")
        _text(qualification_ref, "runtime_qualification_ref", 512)
    elif data["runtime_qualification_status"] == "reference_only":
        _text(qualification_ref, "runtime_qualification_ref", 512)
    elif qualification_ref is not None:
        raise SDDContractError("runtime_qualification_ref must be null without a qualification reference")

    expected_result = (
        "failed" if data["exit_code"] != 0
        else "partial" if not_covered
        else "passed"
    )
    _enum(data["result"], {"passed", "failed", "partial"}, "result")
    if data["result"] != expected_result:
        raise SDDContractError("result does not match exit_code and acceptance-criteria coverage")
    _text(data["output_reference"], "output_reference", 512)
    if not isinstance(data["output_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", data["output_sha256"]):
        raise SDDContractError("output_sha256 must be a lowercase SHA-256 digest")
    _text(data["verifier_id"], "verifier_id", 128)
    _enum(data["verifier_role"], {"verifier", "security_reviewer", "human_owner"}, "verifier_role")
    _string_list(data["limitations"], "limitations", minimum=1)
    return dict(data)


_SDD_TO_WORKFORCE_ROLE = {
    "analyst": "product_analyst",
    "planner": "product_analyst",
    "architect": "architect",
    "implementer": "developer",
    "verifier": "qa_engineer",
    "reviewer": "code_reviewer",
    "security_reviewer": "security_reviewer",
}


def validate_workforce_binding(
    value: Mapping[str, Any],
    *,
    specification: Mapping[str, Any],
    task_dag: Mapping[str, Any],
    workforce_plan: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate a one-to-one, digest-bound mapping to immutable Workforce delegations."""
    spec = validate_specification(specification)
    dag = validate_task_dag(task_dag, specification=spec)
    plan_record = _object(workforce_plan, "workforce_plan")
    _exact_keys(plan_record, {
        "plan_id", "project_id", "work_item_id", "work_item_version",
        "current_work_item_version", "plan_digest", "plan", "delegations",
    }, "workforce_plan")
    _artifact_id(plan_record["plan_id"], "workforce_plan.plan_id")
    if plan_record["project_id"] != spec["project_id"] or plan_record["work_item_id"] != spec["work_item_id"]:
        raise SDDContractError("Workforce plan project or WorkItem does not match specification")
    version = plan_record["work_item_version"]
    current_version = plan_record["current_work_item_version"]
    if type(version) is not int or version < 0 or type(current_version) is not int or current_version < 0:
        raise SDDContractError("Workforce plan versions must be non-negative integers")
    if version != current_version:
        raise SDDContractError("Workforce plan is stale because the WorkItem version changed")
    digest = plan_record["plan_digest"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise SDDContractError("Workforce plan digest must be a lowercase SHA-256 digest")
    plan = _object(plan_record["plan"], "workforce_plan.plan")
    plan_digest = plan.get("plan_digest")
    canonical_plan = dict(plan)
    canonical_plan.pop("plan_digest", None)
    calculated_plan_digest = hashlib.sha256(
        json.dumps(canonical_plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if plan_digest != digest or calculated_plan_digest != digest:
        raise SDDContractError("persisted Workforce plan digest is invalid")
    if (
        plan.get("project_id") != spec["project_id"]
        or plan.get("work_item_id") != spec["work_item_id"]
        or plan.get("execution_enabled") is not False
        or plan.get("dispatch_performed") is not False
    ):
        raise SDDContractError("Workforce plan scope or execution boundary is invalid")

    plan_tasks = _records(plan.get("tasks"), "workforce_plan.tasks", minimum=1)
    plan_task_by_id: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(plan_tasks):
        task_id = item.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip() or task_id in plan_task_by_id:
            raise SDDContractError("Workforce plan task IDs must be non-empty and unique")
        role_id = item.get("role_id")
        if not isinstance(role_id, str) or not role_id.strip():
            raise SDDContractError("Workforce plan task role IDs must be non-empty strings")
        dependencies = item.get("depends_on")
        if not isinstance(dependencies, list) or any(
            not isinstance(parent, str) or not parent.strip() for parent in dependencies
        ) or len(dependencies) != len(set(dependencies)):
            raise SDDContractError("Workforce plan task dependencies must be unique non-empty IDs")
        plan_task_by_id[task_id] = item
    workforce_graph = {
        task_id: list(item["depends_on"])
        for task_id, item in plan_task_by_id.items()
    }
    for task_id, parents in workforce_graph.items():
        if any(parent not in workforce_graph for parent in parents):
            raise SDDContractError(f"Workforce plan task {task_id} depends on an unknown task")
    _assert_acyclic(workforce_graph)

    delegations = _records(plan_record["delegations"], "workforce_plan.delegations", minimum=1)
    delegation_by_id: dict[str, dict[str, Any]] = {}
    delegation_by_task: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(delegations):
        where = f"workforce_plan.delegations[{index}]"
        _exact_keys(item, {
            "delegation_id", "task_id", "role_id", "status",
            "task_digest", "task",
        }, where)
        _artifact_id(item["delegation_id"], f"{where}.delegation_id")
        if not isinstance(item["task_id"], str) or not item["task_id"].strip():
            raise SDDContractError(f"{where}.task_id must be a non-empty string")
        if not isinstance(item["role_id"], str) or not item["role_id"].strip():
            raise SDDContractError(f"{where}.role_id must be a non-empty string")
        if item["delegation_id"] in delegation_by_id:
            raise SDDContractError("duplicate Workforce delegation ID")
        if item["task_id"] in delegation_by_task:
            raise SDDContractError("duplicate Workforce delegation task ID")
        _enum(item["status"], {"Prepared", "BlockedUnassigned", "BlockedDependency"}, f"{where}.status")
        task = _object(item["task"], f"{where}.task")
        task_digest = item["task_digest"]
        if not isinstance(task_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", task_digest):
            raise SDDContractError(f"{where}.task_digest must be a lowercase SHA-256 digest")
        calculated_task_digest = hashlib.sha256(
            json.dumps(task, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if calculated_task_digest != task_digest:
            raise SDDContractError(f"{where}.task_digest does not match its immutable task")
        plan_task = plan_task_by_id.get(item["task_id"])
        if plan_task is None or plan_task != task or task.get("role_id") != item["role_id"]:
            raise SDDContractError(f"{where} does not match the immutable Workforce plan task")
        delegation_by_id[item["delegation_id"]] = item
        delegation_by_task[item["task_id"]] = item
    if set(delegation_by_task) != set(plan_task_by_id):
        raise SDDContractError("Workforce delegations do not exactly cover persisted plan tasks")

    data = _object(value, "workforce_binding")
    _exact_keys(data, {
        "schema_version", "artifact_type", "artifact_id", "project_id",
        "work_item_id", "specification_id", "task_dag_id", "workforce_plan_id",
        "workforce_plan_digest", "work_item_version", "bindings",
    }, "workforce_binding")
    _header(data, "workforce_binding")
    if data["project_id"] != spec["project_id"] or data["work_item_id"] != spec["work_item_id"]:
        raise SDDContractError("workforce_binding project or WorkItem does not match specification")
    if data["specification_id"] != spec["artifact_id"] or data["task_dag_id"] != dag["artifact_id"]:
        raise SDDContractError("workforce_binding does not match specification or task DAG")
    if data["workforce_plan_id"] != plan_record["plan_id"] or data["workforce_plan_digest"] != digest:
        raise SDDContractError("workforce_binding does not match the persisted Workforce plan")
    if type(data["work_item_version"]) is not int or data["work_item_version"] != version:
        raise SDDContractError("workforce_binding WorkItem version does not match the persisted Workforce plan")

    bindings = _records(data["bindings"], "bindings", minimum=1)
    by_sdd_task: dict[str, dict[str, Any]] = {}
    used_delegations: set[str] = set()
    for index, item in enumerate(bindings):
        where = f"bindings[{index}]"
        _exact_keys(item, {
            "sdd_task_id", "delegation_id", "delegation_task_id", "delegation_task_digest",
        }, where)
        _stable_id(item["sdd_task_id"], f"{where}.sdd_task_id", "TASK")
        _artifact_id(item["delegation_id"], f"{where}.delegation_id")
        _text(item["delegation_task_id"], f"{where}.delegation_task_id", 256)
        if not isinstance(item["delegation_task_digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["delegation_task_digest"]):
            raise SDDContractError(f"{where}.delegation_task_digest must be a lowercase SHA-256 digest")
        if item["sdd_task_id"] in by_sdd_task:
            raise SDDContractError(f"duplicate SDD task binding: {item['sdd_task_id']}")
        delegation = delegation_by_id.get(item["delegation_id"])
        if delegation is None:
            raise SDDContractError(f"{where}.delegation_id is not in the persisted Workforce plan")
        if item["delegation_id"] in used_delegations:
            raise SDDContractError("each Workforce delegation must bind to exactly one SDD task")
        used_delegations.add(item["delegation_id"])
        if (
            item["delegation_task_id"] != delegation["task_id"]
            or item["delegation_task_digest"] != delegation["task_digest"]
        ):
            raise SDDContractError(f"{where} does not match the immutable delegation task")
        by_sdd_task[item["sdd_task_id"]] = item

    sdd_tasks = {item["id"]: item for item in dag["tasks"]}
    if set(by_sdd_task) != set(sdd_tasks):
        raise SDDContractError("workforce_binding must map every SDD task exactly once")
    if used_delegations != set(delegation_by_id):
        raise SDDContractError("workforce_binding must map every persisted Workforce delegation exactly once")

    mapped_workforce_task: dict[str, str] = {}
    for sdd_task_id, binding in by_sdd_task.items():
        sdd_task = sdd_tasks[sdd_task_id]
        delegation = delegation_by_id[binding["delegation_id"]]
        expected_role = _SDD_TO_WORKFORCE_ROLE.get(sdd_task["executor_role"])
        if expected_role is None or delegation["role_id"] != expected_role:
            raise SDDContractError(f"SDD task {sdd_task_id} executor role does not match its Workforce delegation")
        mapped_workforce_task[sdd_task_id] = delegation["task_id"]

    workforce_ancestors: dict[str, set[str]] = {}
    for task_id in plan_task_by_id:
        ancestors: set[str] = set()
        pending = list(plan_task_by_id[task_id].get("depends_on", []))
        while pending:
            parent = pending.pop()
            if parent in ancestors:
                continue
            if parent not in plan_task_by_id:
                raise SDDContractError("Workforce plan task contains an unknown dependency")
            ancestors.add(parent)
            pending.extend(plan_task_by_id[parent].get("depends_on", []))
        workforce_ancestors[task_id] = ancestors
    for sdd_task_id, sdd_task in sdd_tasks.items():
        child_workforce_task = mapped_workforce_task[sdd_task_id]
        for dependency in sdd_task["depends_on"]:
            parent_workforce_task = mapped_workforce_task[dependency]
            if parent_workforce_task not in workforce_ancestors[child_workforce_task]:
                raise SDDContractError(
                    f"Workforce delegation dependencies do not preserve SDD dependency {dependency} -> {sdd_task_id}"
                )
    return dict(data)


def validate_sdd_artifact(
    value: Mapping[str, Any],
    *,
    specification: Mapping[str, Any] | None = None,
    technical_plan: Mapping[str, Any] | None = None,
    task_dag: Mapping[str, Any] | None = None,
    decision_log: Mapping[str, Any] | None = None,
    analysis_report: Mapping[str, Any] | None = None,
    workforce_plan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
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
    if kind == "analysis_report":
        if any(item is None for item in (specification, technical_plan, task_dag)):
            raise SDDContractError("analysis_report validation requires its specification, technical plan, and task DAG")
        return validate_analysis_report(
            data, specification=specification, technical_plan=technical_plan,
            task_dag=task_dag, decision_log=decision_log,
        )
    if kind == "verification_evidence":
        if any(item is None for item in (specification, technical_plan, task_dag, analysis_report)):
            raise SDDContractError("verification_evidence validation requires its specification, technical plan, task DAG, and analysis report")
        return validate_verification_evidence(
            data, specification=specification, technical_plan=technical_plan,
            task_dag=task_dag, analysis_report=analysis_report,
            decision_log=decision_log,
        )
    if kind == "workforce_binding":
        if any(item is None for item in (specification, task_dag, workforce_plan)):
            raise SDDContractError("workforce_binding validation requires its specification, task DAG, and persisted Workforce plan")
        return validate_workforce_binding(
            data, specification=specification, task_dag=task_dag,
            workforce_plan=workforce_plan,
        )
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
