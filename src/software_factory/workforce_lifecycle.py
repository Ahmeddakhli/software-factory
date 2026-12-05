"""Append-only Workforce delegation lifecycle backed by existing Factory evidence.

This module binds persisted delegations to already-created dispatch attempts and
accepts completion only from trusted, passing verification evidence. It never
creates dispatch attempts, approvals, capabilities, or runtime executions.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from software_factory.db import session
from software_factory.dispatch import validate_dispatch_contract
from software_factory.service import _append_event, _now
from software_factory.verification import TrustedVerificationAdapter, VerificationNotQualified

_ROLE_TO_DISPATCH_ROLE = {
    "product_analyst": "planner",
    "architect": "planner",
    "developer": "implementer",
    "docs_writer": "implementer",
    "qa_engineer": "verifier",
    "security_reviewer": "reviewer",
    "code_reviewer": "reviewer",
}


class WorkforceLifecycleError(ValueError):
    """Raised when a delegation lifecycle transition lacks trusted evidence."""


def bind_dispatch_attempt(
    database_path: str | Path,
    *,
    plan_id: str,
    delegation_id: str,
    attempt_id: str,
) -> dict[str, Any]:
    """Bind a persisted Worker delegation to an existing, exact dispatch attempt."""
    for value, name in (
        (plan_id, "plan_id"),
        (delegation_id, "delegation_id"),
        (attempt_id, "attempt_id"),
    ):
        if not isinstance(value, str) or not value.strip():
            raise WorkforceLifecycleError(f"{name} must be a non-empty string")

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        plan = connection.execute(
            "SELECT * FROM workforce_plans WHERE plan_id = ?", (plan_id,)
        ).fetchone()
        if plan is None:
            raise WorkforceLifecycleError(f"Unknown Workforce plan: {plan_id}")
        delegation = connection.execute(
            "SELECT * FROM workforce_delegations WHERE delegation_id = ? AND plan_id = ?",
            (delegation_id, plan_id),
        ).fetchone()
        if delegation is None:
            raise WorkforceLifecycleError("delegation does not belong to the supplied plan")
        if delegation["executor_kind"] != "worker" or not delegation["executor_id"]:
            raise WorkforceLifecycleError("only assigned Worker delegations can bind process dispatch attempts")

        task = json.loads(delegation["task_json"])
        canonical_task = json.dumps(task, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if hashlib.sha256(canonical_task.encode("utf-8")).hexdigest() != delegation["task_digest"]:
            raise WorkforceLifecycleError("persisted delegation task digest is invalid")

        prior = connection.execute(
            """
            SELECT attempt_id, contract_digest FROM workforce_delegation_events
            WHERE delegation_id = ? AND event_type = 'WorkforceDispatchBound'
            """,
            (delegation_id,),
        ).fetchone()
        attempt = connection.execute(
            "SELECT * FROM dispatch_attempts WHERE attempt_id = ?", (attempt_id,)
        ).fetchone()
        if attempt is None:
            raise WorkforceLifecycleError(f"Unknown dispatch attempt: {attempt_id}")
        contract = json.loads(attempt["contract_json"])
        try:
            contract = validate_dispatch_contract(contract)
        except (TypeError, ValueError) as error:
            raise WorkforceLifecycleError("stored dispatch contract is invalid") from error
        if (
            attempt["worker_id"] != delegation["executor_id"]
            or contract.get("attempt_id") != attempt_id
            or contract.get("dispatch_id") != attempt["dispatch_id"]
            or contract.get("contract_digest") != attempt["contract_digest"]
            or contract.get("project_id") != plan["project_id"]
            or contract.get("work_item_id") != plan["work_item_id"]
            or contract.get("work_item_version") != plan["work_item_version"]
            or contract.get("worker_id") != delegation["executor_id"]
            or contract.get("task_digest") != delegation["task_digest"]
            or contract.get("role") != _ROLE_TO_DISPATCH_ROLE.get(delegation["role_id"])
        ):
            raise WorkforceLifecycleError("dispatch attempt does not exactly match the persisted delegation")
        if attempt["status"] not in {"Created", "Running", "Succeeded"}:
            raise WorkforceLifecycleError("only active or succeeded dispatch attempts can be bound")
        current_item = connection.execute(
            "SELECT project_id, version FROM work_items WHERE work_item_id = ?",
            (plan["work_item_id"],),
        ).fetchone()
        if (
            current_item is None
            or current_item["project_id"] != plan["project_id"]
            or current_item["version"] != plan["work_item_version"]
        ):
            raise WorkforceLifecycleError("WorkItem scope or version changed since the Workforce plan")
        if prior is not None:
            if prior["attempt_id"] == attempt_id and prior["contract_digest"] == attempt["contract_digest"]:
                return {
                    "delegation_id": delegation_id,
                    "attempt_id": attempt_id,
                    "contract_digest": attempt["contract_digest"],
                    "idempotent_replay": True,
                    "dispatch_attempt_status": attempt["status"],
                }
            raise WorkforceLifecycleError("delegation is already bound to a different dispatch attempt")

        # A task with prerequisites is bindable only after every prerequisite
        # has a trusted completion event backed by a passing trusted verifier.
        completed_ids = _completed_task_ids(connection, plan_id)
        missing = set(task.get("depends_on", [])) - completed_ids
        if missing:
            raise WorkforceLifecycleError("delegation dependencies are not yet trusted-complete")

        now = _now()
        payload = {
            "plan_id": plan_id,
            "dispatch_id": attempt["dispatch_id"],
            "attempt_id": attempt_id,
            "contract_digest": attempt["contract_digest"],
            "worker_id": delegation["executor_id"],
            "task_digest": delegation["task_digest"],
            "work_item_version": plan["work_item_version"],
        }
        connection.execute(
            """
            INSERT INTO workforce_delegation_events(
                event_id, delegation_id, event_type, attempt_id, verification_id,
                contract_digest, payload_json, created_at
            ) VALUES (?, ?, 'WorkforceDispatchBound', ?, NULL, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()), delegation_id, attempt_id,
                attempt["contract_digest"],
                json.dumps(payload, sort_keys=True, separators=(",", ":")), now,
            ),
        )
        _append_event(
            connection,
            aggregate_type="WorkforceDelegation",
            aggregate_id=delegation_id,
            event_type="WorkforceDispatchBound",
            payload=payload,
            created_at=now,
        )

    return {
        "delegation_id": delegation_id,
        "attempt_id": attempt_id,
        "contract_digest": attempt["contract_digest"],
        "idempotent_replay": False,
        "dispatch_attempt_status": attempt["status"],
    }


def verify_dispatch_binding(database_path: str | Path, *, attempt_id: str,
                            require_running: bool = False) -> dict[str, Any]:
    """Read-only gate the Coordinator runs before any Worker execution (and so before any model request).

    Passes only when exactly one ``WorkforceDispatchBound`` event ties this attempt to a persisted Worker
    delegation and every identifier, the canonical task digest and the WorkItem version still match.
    Creates, consumes and changes nothing; raises ``WorkforceLifecycleError`` otherwise. All reads share ONE
    snapshot (explicit read transaction), so the verdict is internally consistent; it is still only a point-in-time
    verdict, which is why the experimental runtime re-runs it immediately before and after its model call.
    ``require_running`` additionally demands the attempt be claimed (``Running``), as it is at execution time.
    """
    if not isinstance(attempt_id, str) or not attempt_id.strip():
        raise WorkforceLifecycleError("attempt_id must be a non-empty string")
    with session(database_path) as connection:
        connection.execute("BEGIN")  # one consistent read snapshot for every SELECT below
        attempt = connection.execute("SELECT * FROM dispatch_attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
        if attempt is None:
            raise WorkforceLifecycleError(f"Unknown dispatch attempt: {attempt_id}")
        events = connection.execute(
            "SELECT * FROM workforce_delegation_events WHERE attempt_id = ? AND event_type = 'WorkforceDispatchBound'",
            (attempt_id,),
        ).fetchall()
        if not events:
            raise WorkforceLifecycleError("attempt has no workforce dispatch binding")
        if len(events) != 1:
            raise WorkforceLifecycleError("attempt has more than one dispatch binding")
        event = events[0]
        delegation_id = event["delegation_id"]
        bindings = connection.execute(
            "SELECT attempt_id FROM workforce_delegation_events "
            "WHERE delegation_id = ? AND event_type = 'WorkforceDispatchBound'",
            (delegation_id,),
        ).fetchall()
        if len(bindings) != 1 or bindings[0]["attempt_id"] != attempt_id:
            raise WorkforceLifecycleError("delegation is bound to a different attempt")
        delegation = connection.execute(
            "SELECT * FROM workforce_delegations WHERE delegation_id = ?", (delegation_id,)
        ).fetchone()
        plan = None if delegation is None else connection.execute(
            "SELECT * FROM workforce_plans WHERE plan_id = ?", (delegation["plan_id"],)
        ).fetchone()
        if delegation is None or plan is None:
            raise WorkforceLifecycleError("binding references an unknown delegation or plan")
        if delegation["executor_kind"] != "worker" or not delegation["executor_id"]:
            raise WorkforceLifecycleError("bound delegation is not an assigned Worker delegation")
        try:
            payload = json.loads(event["payload_json"])
            contract = validate_dispatch_contract(json.loads(attempt["contract_json"]))
            canonical = json.dumps(json.loads(delegation["task_json"]), ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":"))
        except (TypeError, ValueError) as error:
            raise WorkforceLifecycleError("stored binding, contract or task is invalid") from error
        task_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        expected_payload = {
            "plan_id": plan["plan_id"], "dispatch_id": attempt["dispatch_id"], "attempt_id": attempt_id,
            "contract_digest": attempt["contract_digest"], "worker_id": delegation["executor_id"],
            "task_digest": task_digest, "work_item_version": plan["work_item_version"],
        }
        if (
            payload != expected_payload
            or event["contract_digest"] != attempt["contract_digest"]
            or delegation["task_digest"] != task_digest
            or attempt["worker_id"] != delegation["executor_id"]
            or contract["attempt_id"] != attempt_id
            or contract["dispatch_id"] != attempt["dispatch_id"]
            or contract["contract_digest"] != attempt["contract_digest"]
            or contract["task_digest"] != task_digest
            or contract["worker_id"] != delegation["executor_id"]
            or contract["project_id"] != plan["project_id"]
            or contract["work_item_id"] != plan["work_item_id"]
            or contract["work_item_version"] != plan["work_item_version"]
            or contract["role"] != _ROLE_TO_DISPATCH_ROLE.get(delegation["role_id"])
        ):
            raise WorkforceLifecycleError("dispatch binding does not match the attempt, delegation and task digest")
        if attempt["status"] not in ({"Running"} if require_running else {"Created", "Running"}):
            raise WorkforceLifecycleError("bound attempt is not executable")
        current = connection.execute(
            "SELECT project_id, version FROM work_items WHERE work_item_id = ?", (plan["work_item_id"],)
        ).fetchone()
        if current is None or current["project_id"] != plan["project_id"] or current["version"] != plan["work_item_version"]:
            raise WorkforceLifecycleError("dispatch binding is stale: WorkItem scope or version changed")
        if datetime.fromisoformat(contract["expires_at"]) <= datetime.now(timezone.utc):
            raise WorkforceLifecycleError("dispatch binding is stale: the contract has expired")
    return {"attempt_id": attempt_id, "delegation_id": delegation_id, "plan_id": plan["plan_id"],
            "dispatch_id": attempt["dispatch_id"], "work_item_id": plan["work_item_id"], "task_digest": task_digest}


def record_delegation_completion(
    database_path: str | Path,
    *,
    plan_id: str,
    delegation_id: str,
    verification_id: str,
) -> dict[str, Any]:
    """Record completion only after the Factory's trusted verifier is qualified."""
    try:
        TrustedVerificationAdapter().assert_qualified()
    except VerificationNotQualified as error:
        raise WorkforceLifecycleError(
            "delegation completion is disabled until the trusted verification adapter is qualified"
        ) from error

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        delegation = connection.execute(
            """
            SELECT d.*, p.work_item_id, p.project_id, p.work_item_version
            FROM workforce_delegations AS d
            JOIN workforce_plans AS p ON p.plan_id = d.plan_id
            WHERE d.delegation_id = ? AND d.plan_id = ?
            """,
            (delegation_id, plan_id),
        ).fetchone()
        if delegation is None:
            raise WorkforceLifecycleError("delegation does not belong to the supplied plan")
        binding = connection.execute(
            """
            SELECT attempt_id, contract_digest FROM workforce_delegation_events
            WHERE delegation_id = ? AND event_type = 'WorkforceDispatchBound'
            """,
            (delegation_id,),
        ).fetchone()
        if binding is None:
            raise WorkforceLifecycleError("delegation has no bound dispatch attempt")
        prior = connection.execute(
            """
            SELECT verification_id FROM workforce_delegation_events
            WHERE delegation_id = ? AND event_type = 'WorkforceDelegationCompleted'
            """,
            (delegation_id,),
        ).fetchone()
        if prior is not None:
            if prior["verification_id"] == verification_id:
                return {
                    "delegation_id": delegation_id,
                    "verification_id": verification_id,
                    "completed": True,
                    "idempotent_replay": True,
                }
            raise WorkforceLifecycleError("delegation already has a different completion record")

        attempt = connection.execute(
            "SELECT status, contract_digest, work_item_id FROM dispatch_attempts WHERE attempt_id = ?",
            (binding["attempt_id"],),
        ).fetchone()
        if (
            attempt is None
            or attempt["status"] != "Succeeded"
            or attempt["contract_digest"] != binding["contract_digest"]
            or attempt["work_item_id"] != delegation["work_item_id"]
        ):
            raise WorkforceLifecycleError("bound dispatch attempt has not succeeded with the bound contract")

        verification = connection.execute(
            """
            SELECT verification_id, work_item_id, attempt_id, work_item_version,
                   contract_digest, verifier_kind, trusted, result_status
            FROM verification_runs WHERE verification_id = ?
            """,
            (verification_id,),
        ).fetchone()
        if verification is None:
            raise WorkforceLifecycleError("unknown verification evidence")
        if (
            verification["work_item_id"] != delegation["work_item_id"]
            or verification["attempt_id"] != binding["attempt_id"]
            or verification["work_item_version"] < delegation["work_item_version"]
            or verification["contract_digest"] != binding["contract_digest"]
            or verification["verifier_kind"] != "trusted"
            or verification["trusted"] != 1
            or verification["result_status"] != "Passed"
        ):
            raise WorkforceLifecycleError("completion requires matching trusted passing verification evidence")

        checks = connection.execute(
            """
            SELECT criterion_index, criterion_text, status, evidence_type, evidence_digest
            FROM verification_checks WHERE verification_id = ?
            ORDER BY criterion_index
            """,
            (verification_id,),
        ).fetchall()
        work_item = connection.execute(
            "SELECT acceptance_criteria_json FROM work_items WHERE work_item_id = ?",
            (delegation["work_item_id"],),
        ).fetchone()
        criteria = json.loads(work_item["acceptance_criteria_json"])
        if (
            len(checks) != len(criteria)
            or any(
                row["criterion_index"] != index
                or row["criterion_text"] != criteria[index]
                or row["status"] != "Passed"
                or row["evidence_type"] == "fixture"
                or len(row["evidence_digest"]) != 64
                for index, row in enumerate(checks)
            )
        ):
            raise WorkforceLifecycleError("trusted verification does not contain passing evidence for every criterion")

        now = _now()
        payload = {
            "plan_id": plan_id,
            "attempt_id": binding["attempt_id"],
            "verification_id": verification_id,
            "contract_digest": binding["contract_digest"],
            "work_item_version": delegation["work_item_version"],
            "trusted": True,
            "result_status": "Passed",
        }
        connection.execute(
            """
            INSERT INTO workforce_delegation_events(
                event_id, delegation_id, event_type, attempt_id, verification_id,
                contract_digest, payload_json, created_at
            ) VALUES (?, ?, 'WorkforceDelegationCompleted', ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()), delegation_id, binding["attempt_id"],
                verification_id, binding["contract_digest"],
                json.dumps(payload, sort_keys=True, separators=(",", ":")), now,
            ),
        )
        _append_event(
            connection,
            aggregate_type="WorkforceDelegation",
            aggregate_id=delegation_id,
            event_type="WorkforceDelegationCompleted",
            payload=payload,
            created_at=now,
        )

    return {
        "delegation_id": delegation_id,
        "verification_id": verification_id,
        "completed": True,
        "idempotent_replay": False,
    }


def get_workforce_plan_lifecycle(
    database_path: str | Path, *, plan_id: str
) -> dict[str, Any]:
    """Return an evidence-derived status projection; persisted envelopes stay immutable."""
    with session(database_path) as connection:
        plan = connection.execute(
            "SELECT * FROM workforce_plans WHERE plan_id = ?", (plan_id,)
        ).fetchone()
        if plan is None:
            raise WorkforceLifecycleError(f"Unknown Workforce plan: {plan_id}")
        rows = connection.execute(
            "SELECT * FROM workforce_delegations WHERE plan_id = ?",
            (plan_id,),
        ).fetchall()
        by_task = {row["task_id"]: row for row in rows}
        completed_ids = _completed_task_ids(connection, plan_id)
        items = []
        for row in rows:
            task = json.loads(row["task_json"])
            binding = connection.execute(
                """
                SELECT attempt_id, contract_digest FROM workforce_delegation_events
                WHERE delegation_id = ? AND event_type = 'WorkforceDispatchBound'
                """,
                (row["delegation_id"],),
            ).fetchone()
            completed = row["task_id"] in completed_ids
            attempt_status = None
            attempt_id = None
            if binding is not None:
                attempt_id = binding["attempt_id"]
                attempt = connection.execute(
                    "SELECT status FROM dispatch_attempts WHERE attempt_id = ?",
                    (attempt_id,),
                ).fetchone()
                attempt_status = attempt["status"] if attempt is not None else "Missing"
            if completed:
                lifecycle_status = "Completed"
            elif binding is not None:
                lifecycle_status = {
                    "Created": "Dispatched",
                    "Running": "Running",
                    "Succeeded": "SucceededAwaitingTrustedVerification",
                    "Failed": "Failed",
                    "Cancelled": "Cancelled",
                    "Expired": "Expired",
                }.get(attempt_status, "DispatchBindingInvalid")
            elif not row["executor_id"]:
                lifecycle_status = "BlockedUnassigned"
            elif set(task.get("depends_on", [])) - completed_ids:
                lifecycle_status = "BlockedDependency"
            else:
                lifecycle_status = "ReadyForDispatch"
            items.append({
                "delegation_id": row["delegation_id"],
                "task_id": row["task_id"],
                "role_id": row["role_id"],
                "executor_id": row["executor_id"],
                "executor_kind": row["executor_kind"],
                "persisted_status": row["status"],
                "lifecycle_status": lifecycle_status,
                "dispatch_ready": lifecycle_status == "ReadyForDispatch" and row["executor_kind"] == "worker",
                "attempt_id": attempt_id,
                "dispatch_attempt_status": attempt_status,
                "depends_on": task.get("depends_on", []),
            })
    items.sort(key=lambda item: next(
        (index for index, task in enumerate(json.loads(plan["plan_json"]).get("tasks", []))
         if task["task_id"] == item["task_id"]),
        len(items),
    ))
    return {
        "plan_id": plan_id,
        "work_item_id": plan["work_item_id"],
        "project_id": plan["project_id"],
        "work_item_version": plan["work_item_version"],
        "delegations": items,
        "completed_task_ids": sorted(completed_ids),
        "execution_enabled": False,
        "dispatch_attempts_created": False,
        "completion_requires_trusted_verification": True,
    }


def _completed_task_ids(connection, plan_id: str) -> set[str]:
    rows = connection.execute(
        """
        SELECT e.delegation_id, e.attempt_id, e.verification_id, e.contract_digest,
               d.task_id, p.work_item_id, p.work_item_version
        FROM workforce_delegation_events AS e
        JOIN workforce_delegations AS d ON d.delegation_id = e.delegation_id
        JOIN workforce_plans AS p ON p.plan_id = d.plan_id
        JOIN dispatch_attempts AS da ON da.attempt_id = e.attempt_id
        JOIN verification_runs AS vr ON vr.verification_id = e.verification_id
        WHERE d.plan_id = ? AND e.event_type = 'WorkforceDelegationCompleted'
          AND da.status = 'Succeeded'
          AND da.contract_digest = e.contract_digest
          AND vr.attempt_id = e.attempt_id
          AND vr.contract_digest = e.contract_digest
          AND vr.work_item_id = p.work_item_id
          AND vr.work_item_version >= p.work_item_version
          AND vr.verifier_kind = 'trusted' AND vr.trusted = 1
          AND vr.result_status = 'Passed'
        """,
        (plan_id,),
    ).fetchall()
    return {row["task_id"] for row in rows}
