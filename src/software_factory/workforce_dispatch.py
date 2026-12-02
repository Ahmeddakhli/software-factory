"""Safe bridge from a persisted Workforce delegation to the existing dispatch contract.

The bridge prepares and validates a contract only. It never creates an approval,
consumes an approval, persists a dispatch attempt, or starts a runtime.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from software_factory.dispatch import validate_dispatch_contract

_ROLE_TO_DISPATCH_ROLE = {
    "product_analyst": "planner",
    "architect": "planner",
    "developer": "implementer",
    "docs_writer": "implementer",
    "qa_engineer": "verifier",
    "security_reviewer": "reviewer",
    "code_reviewer": "reviewer",
}
_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class WorkforceDispatchError(ValueError):
    """Raised when a delegation cannot be mapped to a safe dispatch contract."""


def prepare_dispatch_contract(
    plan_record: dict[str, Any],
    delegation: dict[str, Any],
    *,
    worker_id: str,
    dispatch_id: str,
    attempt_id: str,
    policy_digest: str,
    approval_ids: list[str],
    created_at: str,
    expires_at: str,
    capabilities: dict[str, Any],
    limits: dict[str, Any],
    workspace: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a validated existing-schema dispatch contract for one ready Worker task."""
    if not isinstance(plan_record, dict) or not isinstance(delegation, dict):
        raise WorkforceDispatchError("plan_record and delegation must be objects")
    plan = plan_record.get("plan")
    if not isinstance(plan, dict):
        raise WorkforceDispatchError("persisted plan payload is missing")
    plan_digest = plan_record.get("plan_digest")
    if not isinstance(plan_digest, str) or plan.get("plan_digest") != plan_digest:
        raise WorkforceDispatchError("persisted plan digest metadata does not match")
    canonical_plan = json.dumps(
        {key: value for key, value in plan.items() if key != "plan_digest"},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    if hashlib.sha256(canonical_plan.encode("utf-8")).hexdigest() != plan_digest:
        raise WorkforceDispatchError("persisted plan content digest is invalid")

    for field in ("plan_id", "work_item_id", "project_id", "work_item_version"):
        if field not in plan_record:
            raise WorkforceDispatchError(f"persisted plan is missing {field}")
    if type(plan_record["work_item_version"]) is not int or plan_record["work_item_version"] < 0:
        raise WorkforceDispatchError("persisted WorkItem version is invalid")
    if (
        plan.get("work_item_id") != plan_record["work_item_id"]
        or plan.get("project_id") != plan_record["project_id"]
        or plan.get("execution_enabled") is not False
        or plan.get("dispatch_performed") is not False
    ):
        raise WorkforceDispatchError("persisted plan scope or execution boundary is invalid")

    stored_delegations = plan_record.get("delegations")
    if not isinstance(stored_delegations, list):
        raise WorkforceDispatchError("persisted delegation list is missing")
    stored = next(
        (item for item in stored_delegations if item.get("delegation_id") == delegation.get("delegation_id")),
        None,
    )
    if stored is None or stored != delegation:
        raise WorkforceDispatchError("delegation does not belong to the supplied persisted plan")
    if delegation.get("status") != "Prepared":
        raise WorkforceDispatchError("only Prepared delegations can be converted to a dispatch contract")
    if delegation.get("executor_kind") != "worker":
        raise WorkforceDispatchError("only Worker adapters map to the current process dispatch contract")
    executor_id = delegation.get("executor_id")
    if not isinstance(executor_id, str) or not _SLUG.fullmatch(executor_id):
        raise WorkforceDispatchError("Worker executor_id must be a lowercase dispatch-compatible slug")
    if worker_id != executor_id:
        raise WorkforceDispatchError("worker_id must exactly match the qualified delegation executor_id")

    role_id = delegation.get("role_id")
    dispatch_role = _ROLE_TO_DISPATCH_ROLE.get(role_id)
    if dispatch_role is None:
        raise WorkforceDispatchError(f"Workforce role has no dispatch mapping: {role_id!r}")
    task = delegation.get("task")
    if (
        not isinstance(task, dict)
        or task.get("task_id") != delegation.get("task_id")
        or task.get("role_id") != role_id
        or task.get("project_id") != plan_record["project_id"]
        or task.get("work_item_id") != plan_record["work_item_id"]
    ):
        raise WorkforceDispatchError("delegation task scope does not match its persisted plan")
    canonical_task = json.dumps(
        task, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    task_digest = hashlib.sha256(canonical_task.encode("utf-8")).hexdigest()
    if task_digest != delegation.get("task_digest"):
        raise WorkforceDispatchError("delegation task digest is invalid")

    contract_data = {
        "schema_version": 1,
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "project_id": plan_record["project_id"],
        "work_item_id": plan_record["work_item_id"],
        "work_item_version": plan_record["work_item_version"],
        "worker_id": worker_id,
        "role": dispatch_role,
        "task_digest": task_digest,
        "policy_digest": policy_digest,
        "approval_ids": approval_ids,
        "created_at": created_at,
        "expires_at": expires_at,
        "capabilities": capabilities,
        "limits": limits,
    }
    if workspace is not None:
        contract_data["workspace"] = workspace
    try:
        return validate_dispatch_contract(contract_data)
    except (TypeError, ValueError) as error:
        raise WorkforceDispatchError(f"dispatch contract validation failed: {error}") from error
