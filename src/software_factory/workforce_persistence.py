"""Immutable Workforce plan persistence and bounded delegation preparation.

This module records plans and delegation envelopes only. It never creates
approvals, dispatch attempts, capabilities, model calls, or runtime executions.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any, Callable

from software_factory.db import session
from software_factory.service import _append_event, _now


class WorkforcePersistenceError(ValueError):
    """Raised when a Workforce plan cannot be safely persisted."""


def persist_workforce_plan(
    database_path: str | Path,
    plan: dict[str, Any],
    *,
    expected_work_item_version: int | None = None,
    qualification_verifier: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """Persist an immutable plan and role-scoped delegation envelopes atomically."""
    normalized = _validate_plan(plan)
    if expected_work_item_version is not None and (
        type(expected_work_item_version) is not int or expected_work_item_version < 0
    ):
        raise WorkforcePersistenceError("expected_work_item_version must be a non-negative integer")

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        item = connection.execute(
            """
            SELECT project_id, title, description, acceptance_criteria_json,
                   status, version
            FROM work_items WHERE work_item_id = ?
            """,
            (normalized["work_item_id"],),
        ).fetchone()
        if item is None:
            raise WorkforcePersistenceError("WorkItem is not registered in this Factory")
        if item["project_id"] != normalized["project_id"]:
            raise WorkforcePersistenceError("plan project does not match registered WorkItem")
        if item["status"] not in {"Planned", "Ready"}:
            raise WorkforcePersistenceError("WorkItem must be Planned or Ready before plan persistence")
        if expected_work_item_version is not None and item["version"] != expected_work_item_version:
            raise WorkforcePersistenceError("WorkItem version changed before plan persistence")

        criteria = json.loads(item["acceptance_criteria_json"])
        if any(task["acceptance_criteria"] != criteria for task in normalized["tasks"]):
            raise WorkforcePersistenceError("task acceptance criteria do not match the registered WorkItem")

        for assignment in normalized["assignments"]:
            if assignment["assignment_status"] == "assigned":
                if qualification_verifier is None:
                    raise WorkforcePersistenceError(
                        "assigned executors require a trusted qualification_verifier at persistence time"
                    )
                claim = {
                    "executor_id": assignment["executor_id"],
                    "executor_kind": assignment["executor_kind"],
                    "role_id": assignment["role_id"],
                    "qualification_digest": assignment["qualification_digest"],
                    "project_id": normalized["project_id"],
                    "work_item_id": normalized["work_item_id"],
                    "work_item_version": item["version"],
                    "plan_digest": normalized["plan_digest"],
                }
                if qualification_verifier(claim) is not True:
                    raise WorkforcePersistenceError(
                        f"executor qualification failed at persistence time: "
                        f"{assignment['executor_id']} / {assignment['role_id']}"
                    )

        plan_id = str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"software-factory:workforce-plan:{normalized['work_item_id']}:{item['version']}:{normalized['plan_digest']}",
        ))
        existing = connection.execute(
            "SELECT plan_id, plan_digest FROM workforce_plans WHERE plan_id = ?",
            (plan_id,),
        ).fetchone()
        if existing is not None:
            if existing["plan_digest"] != normalized["plan_digest"]:
                raise WorkforcePersistenceError("deterministic plan identity conflict")
            rows = connection.execute(
                "SELECT status FROM workforce_delegations WHERE plan_id = ?",
                (plan_id,),
            ).fetchall()
            return {
                "plan_id": plan_id,
                "plan_digest": normalized["plan_digest"],
                "work_item_version": item["version"],
                "delegation_count": len(rows),
                "prepared_count": sum(row["status"] == "Prepared" for row in rows),
                "blocked_count": sum(row["status"] != "Prepared" for row in rows),
                "idempotent_replay": True,
                "execution_enabled": False,
                "dispatch_performed": False,
            }

        now = _now()
        connection.execute(
            """
            INSERT INTO workforce_plans(
                plan_id, work_item_id, project_id, work_item_version,
                plan_digest, plan_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                plan_id,
                normalized["work_item_id"],
                normalized["project_id"],
                item["version"],
                normalized["plan_digest"],
                json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                now,
            ),
        )
        _append_event(
            connection,
            aggregate_type="WorkforcePlan",
            aggregate_id=plan_id,
            event_type="WorkforcePlanPersisted",
            payload={
                "work_item_id": normalized["work_item_id"],
                "project_id": normalized["project_id"],
                "work_item_version": item["version"],
                "plan_digest": normalized["plan_digest"],
                "delegation_count": len(normalized["tasks"]),
            },
            created_at=now,
        )

        assignments = {entry["role_id"]: entry for entry in normalized["assignments"]}
        task_ids = {task["task_id"] for task in normalized["tasks"]}
        prepared_count = 0
        blocked_count = 0
        for task in normalized["tasks"]:
            unknown_dependencies = set(task["depends_on"]) - task_ids
            if unknown_dependencies:
                raise WorkforcePersistenceError("task DAG contains an unknown dependency")
            assignment = assignments[task["role_id"]]
            executor_id = assignment["executor_id"]
            executor_kind = assignment["executor_kind"]
            if assignment["assignment_status"] != "assigned" or not executor_id:
                status = "BlockedUnassigned"
            elif task["depends_on"]:
                # Dependencies are merely assigned, not completed. Keep this
                # task blocked until a later lifecycle gate records completion.
                status = "BlockedDependency"
            else:
                status = "Prepared"
            prepared_count += status == "Prepared"
            blocked_count += status != "Prepared"

            task_json = json.dumps(task, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            task_digest = hashlib.sha256(task_json.encode("utf-8")).hexdigest()
            delegation_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"software-factory:workforce-delegation:{plan_id}:{task['task_id']}",
            ))
            connection.execute(
                """
                INSERT INTO workforce_delegations(
                    delegation_id, plan_id, task_id, role_id, executor_id,
                    executor_kind, status, task_digest, task_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    delegation_id, plan_id, task["task_id"], task["role_id"],
                    executor_id, executor_kind, status, task_digest, task_json, now,
                ),
            )
            _append_event(
                connection,
                aggregate_type="WorkforceDelegation",
                aggregate_id=delegation_id,
                event_type="WorkforceDelegationPrepared",
                payload={
                    "plan_id": plan_id,
                    "task_id": task["task_id"],
                    "role_id": task["role_id"],
                    "executor_id": executor_id,
                    "status": status,
                    "task_digest": task_digest,
                },
                created_at=now,
            )

        return {
            "plan_id": plan_id,
            "plan_digest": normalized["plan_digest"],
            "work_item_version": item["version"],
            "delegation_count": len(normalized["tasks"]),
            "prepared_count": prepared_count,
            "blocked_count": blocked_count,
            "idempotent_replay": False,
            "execution_enabled": False,
            "dispatch_performed": False,
        }


def get_workforce_plan(database_path: str | Path, *, plan_id: str) -> dict[str, Any]:
    with session(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM workforce_plans WHERE plan_id = ?", (plan_id,)
        ).fetchone()
        if row is None:
            raise WorkforcePersistenceError(f"Unknown Workforce plan: {plan_id}")
        delegations = connection.execute(
            """
            SELECT delegation_id, task_id, role_id, executor_id, executor_kind,
                   status, task_digest, task_json, created_at
            FROM workforce_delegations
            WHERE plan_id = ? ORDER BY created_at, task_id
            """,
            (plan_id,),
        ).fetchall()
    result = dict(row)
    result["plan"] = json.loads(result.pop("plan_json"))
    result["delegations"] = []
    for item in delegations:
        delegation = dict(item)
        delegation["task"] = json.loads(delegation.pop("task_json"))
        result["delegations"].append(delegation)
    task_order = {
        task["task_id"]: index
        for index, task in enumerate(result["plan"].get("tasks", []))
    }
    result["delegations"].sort(key=lambda item: task_order.get(item["task_id"], len(task_order)))
    return result


def list_workforce_plans(
    database_path: str | Path, *, work_item_id: str | None = None
) -> list[dict[str, Any]]:
    with session(database_path) as connection:
        if work_item_id is None:
            rows = connection.execute(
                """
                SELECT plan_id, work_item_id, project_id, work_item_version,
                       plan_digest, created_at
                FROM workforce_plans ORDER BY created_at, plan_id
                """
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT plan_id, work_item_id, project_id, work_item_version,
                       plan_digest, created_at
                FROM workforce_plans WHERE work_item_id = ?
                ORDER BY created_at, plan_id
                """,
                (work_item_id,),
            ).fetchall()
    return [dict(row) for row in rows]


def _validate_plan(plan: Any) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise WorkforcePersistenceError("plan must be an object")
    normalized = dict(plan)
    digest = normalized.pop("plan_digest", None)
    if not isinstance(digest, str) or len(digest) != 64:
        raise WorkforcePersistenceError("plan_digest must be a SHA-256 digest")
    canonical = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != digest:
        raise WorkforcePersistenceError("plan_digest does not match plan content")
    if (
        normalized.get("schema_version") != 1
        or normalized.get("team_pattern") != "hybrid"
        or normalized.get("autonomy_model") != "graduated"
        or normalized.get("execution_enabled") is not False
        or normalized.get("dispatch_performed") is not False
    ):
        raise WorkforcePersistenceError("plan schema or execution boundary is not supported")
    for field in ("work_item_id", "project_id"):
        value = normalized.get(field)
        if not isinstance(value, str) or not value.strip():
            raise WorkforcePersistenceError(f"plan.{field} must be a non-empty string")
    roles = normalized.get("roles")
    assignments = normalized.get("assignments")
    tasks = normalized.get("tasks")
    if (
        not isinstance(roles, list) or not roles
        or not isinstance(assignments, list) or len(assignments) != len(roles)
        or not isinstance(tasks, list) or len(tasks) != len(roles)
    ):
        raise WorkforcePersistenceError("plan roles, assignments, and tasks must be aligned non-empty lists")
    assignment_by_role = {}
    for assignment in assignments:
        if not isinstance(assignment, dict) or assignment.get("role_id") not in roles:
            raise WorkforcePersistenceError("plan contains an invalid role assignment")
        role_id = assignment["role_id"]
        if role_id in assignment_by_role:
            raise WorkforcePersistenceError("plan contains duplicate role assignments")
        status = assignment.get("assignment_status")
        executor_id = assignment.get("executor_id")
        executor_kind = assignment.get("executor_kind")
        if status not in {"assigned", "unassigned"}:
            raise WorkforcePersistenceError("assignment_status must be assigned or unassigned")
        qualification_digest = assignment.get("qualification_digest")
        if status == "assigned":
            if not isinstance(executor_id, str) or not executor_id.strip():
                raise WorkforcePersistenceError("assigned roles require an executor_id")
            if executor_kind not in {"agent", "worker", "tool"}:
                raise WorkforcePersistenceError("assigned roles require a valid executor_kind")
            if not isinstance(qualification_digest, str) or len(qualification_digest) != 64 or any(
                char not in "0123456789abcdef" for char in qualification_digest
            ):
                raise WorkforcePersistenceError("assigned roles require a lowercase SHA-256 qualification_digest")
        elif executor_id is not None or executor_kind is not None or qualification_digest is not None:
            raise WorkforcePersistenceError("unassigned roles must not name an executor")
        assignment_by_role[role_id] = assignment
    if set(assignment_by_role) != set(roles):
        raise WorkforcePersistenceError("every role must have exactly one assignment")
    seen_tasks = set()
    for task in tasks:
        if not isinstance(task, dict):
            raise WorkforcePersistenceError("each task must be an object")
        task_id = task.get("task_id")
        role_id = task.get("role_id")
        if (
            not isinstance(task_id, str) or not task_id.strip()
            or task_id in seen_tasks or role_id not in roles
            or task.get("project_id") != normalized["project_id"]
            or task.get("work_item_id") != normalized["work_item_id"]
            or not isinstance(task.get("acceptance_criteria"), list)
            or not isinstance(task.get("depends_on"), list)
        ):
            raise WorkforcePersistenceError("task identity, scope, criteria, or dependencies are invalid")
        if not all(isinstance(value, str) and value.strip() for value in task["acceptance_criteria"]):
            raise WorkforcePersistenceError("task acceptance criteria must be non-empty strings")
        if not all(isinstance(value, str) and value.strip() for value in task["depends_on"]):
            raise WorkforcePersistenceError("task dependencies must be non-empty task IDs")
        if any(dependency not in seen_tasks for dependency in task["depends_on"]):
            raise WorkforcePersistenceError("task DAG must be topologically ordered with dependencies before dependents")
        seen_tasks.add(task_id)
    if len(seen_tasks) != len(roles) or {task["role_id"] for task in tasks} != set(roles):
        raise WorkforcePersistenceError("each role must map to exactly one delegation task")
    return {**normalized, "plan_digest": digest}
