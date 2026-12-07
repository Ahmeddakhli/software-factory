"""Persistent dispatch attempts with idempotency, leases, fencing, and cancellation."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from software_factory.db import session
from software_factory.dispatch import validate_dispatch_contract
from software_factory.service import _append_event, _now
from software_factory.artifacts import ArtifactStore
from software_factory.workspace import verify_workspace_artifact


def create_dispatch_attempt(
    database_path: str | Path,
    contract_data: dict[str, Any],
    *,
    artifact_store: ArtifactStore | None = None,
) -> dict[str, Any]:
    """Persist one validated dispatch and atomically consume its exact worker approvals."""
    contract = validate_dispatch_contract(contract_data)
    if "workspace" in contract:
        if artifact_store is None:
            raise ValueError("workspace dispatch requires a verified ArtifactStore")
        verify_workspace_artifact(artifact_store, contract["workspace"])
    now = _now()

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT * FROM dispatch_attempts WHERE dispatch_id = ?",
            (contract["dispatch_id"],),
        ).fetchone()
        if existing is not None:
            if existing["contract_digest"] != contract["contract_digest"]:
                raise ValueError("dispatch idempotency conflict: contract digest changed")
            return _record(existing)

        if datetime.fromisoformat(contract["expires_at"]) <= datetime.fromisoformat(now):
            raise ValueError("dispatch contract has expired")

        reused_attempt = connection.execute(
            "SELECT dispatch_id FROM dispatch_attempts WHERE attempt_id = ?",
            (contract["attempt_id"],),
        ).fetchone()
        if reused_attempt is not None:
            raise ValueError("attempt_id is already registered to another dispatch")

        work_item = connection.execute(
            "SELECT project_id, status, version FROM work_items WHERE work_item_id = ?",
            (contract["work_item_id"],),
        ).fetchone()
        if work_item is None:
            raise ValueError(f"Unknown WorkItem: {contract['work_item_id']}")
        if work_item["project_id"] != contract["project_id"]:
            raise ValueError("dispatch project_id does not match the WorkItem")
        if work_item["status"] != "Ready":
            raise ValueError(f"WorkItem must be Ready before dispatch; current status is {work_item['status']}")
        if work_item["version"] != contract["work_item_version"]:
            raise ValueError(
                f"WorkItem version conflict: contract has {contract['work_item_version']}, "
                f"current {work_item['version']}"
            )

        for approval_id in contract["approval_ids"]:
            approval = connection.execute(
                """
                SELECT approval_id, work_item_id, action, subject_digest,
                       scope_json, status, expires_at, version
                FROM approvals WHERE approval_id = ?
                """,
                (approval_id,),
            ).fetchone()
            if approval is None:
                raise ValueError(f"Unknown approval: {approval_id}")
            if approval["work_item_id"] != contract["work_item_id"]:
                raise ValueError("approval WorkItem mismatch")
            if approval["action"] != "worker.execute":
                raise ValueError("dispatch requires worker.execute approvals")
            if approval["subject_digest"] != contract["task_digest"]:
                raise ValueError("approval task digest does not match dispatch contract")
            if approval["status"] != "Approved":
                raise ValueError(f"approval is not approved: {approval['status']}")

            # A caller-asserted Approved status is not sufficient authority to enqueue
            # executable work. Require the immutable, authenticated owner binding for
            # this exact current decision version while the write transaction is held.
            decision_binding = connection.execute(
                """
                SELECT b.decision_version, b.decision_status, b.issuer, b.subject_id,
                       b.roles_json, b.authn_context, b.assurance_level, b.signer_id,
                       b.claims_digest, c.assertion_id, c.audience,
                       c.session_binding_digest, c.operation_kind, c.operation_id
                FROM approval_decision_principal_bindings b
                JOIN principal_assertion_consumptions c
                  ON c.issuer = b.issuer
                 AND c.subject_id = b.subject_id
                 AND c.claims_digest = b.claims_digest
                WHERE b.approval_id = ?
                  AND b.decision_version = ?
                  AND c.operation_kind = 'approval.operation.decide'
                  AND c.operation_id = ?
                  AND c.audience = ?
                """,
                (
                    approval_id,
                    approval["version"],
                    f"{approval_id}:{approval['version']}",
                    f"software-factory:approval:{approval_id}:Approved:{approval['version']}",
                ),
            ).fetchone()
            if decision_binding is None:
                raise ValueError(
                    "worker.execute approval lacks an authenticated owner decision binding"
                )
            try:
                decision_roles = json.loads(decision_binding["roles_json"])
            except (TypeError, ValueError):
                decision_roles = None
            if (
                decision_binding["decision_status"] != "Approved"
                or not isinstance(decision_roles, list)
                or "owner" not in decision_roles
                or not decision_binding["issuer"]
                or not decision_binding["subject_id"]
                or not decision_binding["authn_context"]
                or decision_binding["assurance_level"] != "high"
                or not decision_binding["signer_id"]
                or not decision_binding["assertion_id"]
                or len(decision_binding["session_binding_digest"]) != 64
                or any(char not in "0123456789abcdef" for char in decision_binding["session_binding_digest"])
                or len(decision_binding["claims_digest"]) != 64
                or any(char not in "0123456789abcdef" for char in decision_binding["claims_digest"])
            ):
                raise ValueError(
                    "worker.execute approval decision binding is not an authenticated owner approval"
                )

            if datetime.fromisoformat(approval["expires_at"]) <= datetime.fromisoformat(now):
                raise ValueError("approval has expired")

            approval_scope = json.loads(approval["scope_json"])
            required_scope = {
                "project_id": contract["project_id"],
                "work_item_id": contract["work_item_id"],
                "dispatch_id": contract["dispatch_id"],
                "attempt_id": contract["attempt_id"],
                "policy_digest": contract["policy_digest"],
            }
            if "workspace" in contract:
                required_scope.update({
                    "workspace_artifact_digest": contract["workspace"]["artifact_digest"],
                    "workspace_manifest_digest": contract["workspace"]["manifest_digest"],
                })
                if "source_revision" in contract["workspace"]:
                    required_scope["workspace_source_revision"] = contract["workspace"]["source_revision"]
                if "source_repository" in contract["workspace"]:
                    required_scope["workspace_source_repository"] = contract["workspace"]["source_repository"]
            if any(approval_scope.get(key) != value for key, value in required_scope.items()):
                raise ValueError("approval scope does not match dispatch contract")

            next_approval_version = approval["version"] + 1
            connection.execute(
                """
                UPDATE approvals
                SET status = 'Consumed', version = ?, updated_at = ?, consumed_at = ?
                WHERE approval_id = ? AND version = ?
                """,
                (next_approval_version, now, now, approval_id, approval["version"]),
            )
            _append_event(
                connection,
                aggregate_type="Approval",
                aggregate_id=approval_id,
                event_type="ApprovalConsumed",
                payload={
                    "work_item_id": contract["work_item_id"],
                    "dispatch_id": contract["dispatch_id"],
                    "attempt_id": contract["attempt_id"],
                    "action": "worker.execute",
                    "subject_digest": contract["task_digest"],
                    "status": "Consumed",
                    "version": next_approval_version,
                },
                created_at=now,
            )

        contract_json = json.dumps(
            contract, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        connection.execute(
            """
            INSERT INTO dispatch_attempts(
                dispatch_id, attempt_id, work_item_id, worker_id,
                contract_digest, contract_json, status, fencing_token,
                created_at, updated_at, version
            ) VALUES (?, ?, ?, ?, ?, ?, 'Created', 0, ?, ?, 0)
            """,
            (
                contract["dispatch_id"], contract["attempt_id"], contract["work_item_id"],
                contract["worker_id"], contract["contract_digest"], contract_json, now, now,
            ),
        )
        _append_event(
            connection,
            aggregate_type="DispatchAttempt",
            aggregate_id=contract["attempt_id"],
            event_type="DispatchAttemptCreated",
            payload={
                "dispatch_id": contract["dispatch_id"],
                "work_item_id": contract["work_item_id"],
                "worker_id": contract["worker_id"],
                "contract_digest": contract["contract_digest"],
                "status": "Created",
            },
            created_at=now,
        )

        row = connection.execute(
            "SELECT * FROM dispatch_attempts WHERE attempt_id = ?",
            (contract["attempt_id"],),
        ).fetchone()
    return _record(row)


def claim_dispatch_attempt(
    database_path: str | Path,
    *,
    attempt_id: str,
    worker_id: str,
    lease_seconds: int = 60,
) -> dict[str, Any]:
    """Claim or reclaim an attempt while enforcing one active attempt per worker."""
    attempt_id = _required(attempt_id, "attempt id")
    worker_id = _required(worker_id, "worker id")
    _validate_lease_seconds(lease_seconds)
    now = _now()

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _select_attempt(connection, attempt_id)
        if row is None:
            raise ValueError(f"Unknown dispatch attempt: {attempt_id}")
        if row["worker_id"] != worker_id:
            raise ValueError("worker_id does not match the dispatch contract")
        other_running = connection.execute(
            """
            SELECT attempt_id FROM dispatch_attempts
            WHERE worker_id = ? AND status = 'Running' AND attempt_id != ?
            ORDER BY created_at, attempt_id LIMIT 1
            """,
            (worker_id, attempt_id),
        ).fetchone()
        if other_running is not None:
            raise ValueError(
                f"worker already has a running attempt: {other_running['attempt_id']}"
            )
        global_running = connection.execute(
            """
            SELECT attempt_id, worker_id FROM dispatch_attempts
            WHERE status = 'Running' AND attempt_id != ?
            ORDER BY created_at, attempt_id LIMIT 1
            """,
            (attempt_id,),
        ).fetchone()
        if global_running is not None:
            raise ValueError(
                f"global worker concurrency limit (1) is occupied by "
                f"{global_running['worker_id']}:{global_running['attempt_id']}"
            )
        if row["status"] not in {"Created", "Running"}:
            raise ValueError(f"dispatch attempt cannot be claimed from {row['status']}")
        return _claim_row(connection, row, worker_id, now, lease_seconds)


def claim_next_dispatch_attempt(
    database_path: str | Path,
    *,
    worker_id: str,
    lease_seconds: int = 60,
) -> dict[str, Any]:
    """Atomically claim the oldest queued attempt for a worker, or recover its expired lease."""
    worker_id = _required(worker_id, "worker id")
    _validate_lease_seconds(lease_seconds)
    now = _now()

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        running = connection.execute(
            """
            SELECT * FROM dispatch_attempts
            WHERE worker_id = ? AND status = 'Running'
            ORDER BY created_at, attempt_id LIMIT 1
            """,
            (worker_id,),
        ).fetchone()
        if running is not None:
            contract = json.loads(running["contract_json"])
            now_dt = datetime.fromisoformat(now)
            contract_expires = datetime.fromisoformat(contract["expires_at"])
            if contract_expires <= now_dt:
                _set_expired(connection, running, now)
            else:
                lease_expires = (
                    datetime.fromisoformat(running["lease_expires_at"])
                    if running["lease_expires_at"] else now_dt
                )
                if lease_expires > now_dt:
                    return {
                        "attempt_id": running["attempt_id"],
                        "status": "Busy",
                        "claimed": False,
                        "active_attempt_id": running["attempt_id"],
                    }
                return _claim_row(connection, running, worker_id, now, lease_seconds)

        global_running = connection.execute(
            """
            SELECT attempt_id, worker_id FROM dispatch_attempts
            WHERE status = 'Running'
            ORDER BY created_at, attempt_id LIMIT 1
            """
        ).fetchone()
        if global_running is not None:
            return {
                "attempt_id": global_running["attempt_id"],
                "status": "Busy",
                "claimed": False,
                "active_attempt_id": global_running["attempt_id"],
                "active_worker_id": global_running["worker_id"],
                "reason": "global_worker_concurrency_limit",
            }

        queued = connection.execute(
            """
            SELECT * FROM dispatch_attempts
            WHERE worker_id = ? AND status = 'Created'
            ORDER BY created_at, attempt_id LIMIT 1
            """,
            (worker_id,),
        ).fetchone()
        if queued is None:
            return {"status": "Idle", "claimed": False}
        return _claim_row(connection, queued, worker_id, now, lease_seconds)


def _claim_row(connection, row, worker_id: str, now: str, lease_seconds: int) -> dict[str, Any]:
    contract = json.loads(row["contract_json"])
    contract_expires = datetime.fromisoformat(contract["expires_at"])
    now_dt = datetime.fromisoformat(now)
    if contract_expires <= now_dt:
        _set_expired(connection, row, now)
        return {"attempt_id": row["attempt_id"], "status": "Expired", "claimed": False}

    if row["status"] == "Running":
        lease_expiry = (
            datetime.fromisoformat(row["lease_expires_at"])
            if row["lease_expires_at"] else now_dt
        )
        if lease_expiry > now_dt:
            raise ValueError("dispatch attempt already has an active lease")
        event_type = "DispatchAttemptLeaseReclaimed"
    else:
        event_type = "DispatchAttemptClaimed"

    lease_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
    lease_expires = min(now_dt + timedelta(seconds=lease_seconds), contract_expires)
    fencing_token = row["fencing_token"] + 1
    next_version = row["version"] + 1
    connection.execute(
        """
        UPDATE dispatch_attempts
        SET status = 'Running', lease_owner = ?, lease_token_hash = ?,
            lease_expires_at = ?, fencing_token = ?, updated_at = ?, version = ?
        WHERE attempt_id = ? AND version = ?
        """,
        (
            worker_id, token_hash, lease_expires.isoformat(), fencing_token,
            now, next_version, row["attempt_id"], row["version"],
        ),
    )
    _append_event(
        connection,
        aggregate_type="DispatchAttempt",
        aggregate_id=row["attempt_id"],
        event_type=event_type,
        payload={
            "dispatch_id": row["dispatch_id"],
            "worker_id": worker_id,
            "fencing_token": fencing_token,
            "lease_expires_at": lease_expires.isoformat(),
            "version": next_version,
        },
        created_at=now,
    )
    return {
        "attempt_id": row["attempt_id"],
        "status": "Running",
        "worker_id": worker_id,
        "lease_token": lease_token,
        "fencing_token": fencing_token,
        "lease_expires_at": lease_expires.isoformat(),
        "version": next_version,
        "claimed": True,
    }


def renew_dispatch_lease(
    database_path: str | Path,
    *,
    attempt_id: str,
    worker_id: str,
    lease_token: str,
    fencing_token: int,
    lease_seconds: int = 60,
) -> dict[str, Any]:
    """Renew an active lease without changing its fencing generation."""
    attempt_id = _required(attempt_id, "attempt id")
    worker_id = _required(worker_id, "worker id")
    _validate_lease_seconds(lease_seconds)
    now = _now()
    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _select_attempt(connection, attempt_id)
        if row is None:
            raise ValueError(f"Unknown dispatch attempt: {attempt_id}")
        _verify_lease(row, worker_id, lease_token, fencing_token, now)
        contract = json.loads(row["contract_json"])
        contract_expires = datetime.fromisoformat(contract["expires_at"])
        lease_expires = min(
            datetime.fromisoformat(now) + timedelta(seconds=lease_seconds),
            contract_expires,
        )
        if lease_expires <= datetime.fromisoformat(now):
            raise ValueError("dispatch contract has expired")
        next_version = row["version"] + 1
        connection.execute(
            """
            UPDATE dispatch_attempts
            SET lease_expires_at = ?, updated_at = ?, version = ?
            WHERE attempt_id = ? AND version = ?
            """,
            (lease_expires.isoformat(), now, next_version, attempt_id, row["version"]),
        )
        _append_event(
            connection,
            aggregate_type="DispatchAttempt",
            aggregate_id=attempt_id,
            event_type="DispatchAttemptLeaseRenewed",
            payload={
                "worker_id": worker_id,
                "fencing_token": fencing_token,
                "lease_expires_at": lease_expires.isoformat(),
                "version": next_version,
            },
            created_at=now,
        )
    return {
        "attempt_id": attempt_id,
        "lease_expires_at": lease_expires.isoformat(),
        "fencing_token": fencing_token,
        "version": next_version,
    }


def finish_dispatch_attempt(
    database_path: str | Path,
    *,
    attempt_id: str,
    worker_id: str,
    lease_token: str,
    fencing_token: int,
    outcome: str,
    failure_reason: str | None = None,
) -> dict[str, Any]:
    """Finish a running attempt only when its current lease and fencing token match."""
    attempt_id = _required(attempt_id, "attempt id")
    worker_id = _required(worker_id, "worker id")
    if outcome not in {"Succeeded", "Failed"}:
        raise ValueError("outcome must be Succeeded or Failed")
    if failure_reason is not None:
        if not isinstance(failure_reason, str) or len(failure_reason) > 1024:
            raise ValueError("failure_reason must be a string up to 1024 characters")
        failure_reason = failure_reason.strip() or None
    if outcome == "Succeeded" and failure_reason is not None:
        raise ValueError("successful attempts cannot have a failure_reason")

    now = _now()
    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _select_attempt(connection, attempt_id)
        if row is None:
            raise ValueError(f"Unknown dispatch attempt: {attempt_id}")
        _verify_lease(row, worker_id, lease_token, fencing_token, now)
        contract = json.loads(row["contract_json"])
        if datetime.fromisoformat(contract["expires_at"]) <= datetime.fromisoformat(now):
            raise ValueError("dispatch contract has expired")
        next_version = row["version"] + 1
        connection.execute(
            """
            UPDATE dispatch_attempts
            SET status = ?, lease_owner = NULL, lease_token_hash = NULL,
                lease_expires_at = NULL, updated_at = ?, version = ?,
                finished_at = ?, failure_reason = ?
            WHERE attempt_id = ? AND version = ?
            """,
            (outcome, now, next_version, now, failure_reason, attempt_id, row["version"]),
        )
        _append_event(
            connection,
            aggregate_type="DispatchAttempt",
            aggregate_id=attempt_id,
            event_type=f"DispatchAttempt{outcome}",
            payload={
                "dispatch_id": row["dispatch_id"],
                "worker_id": worker_id,
                "fencing_token": fencing_token,
                "status": outcome,
                "failure_reason": failure_reason,
                "version": next_version,
            },
            created_at=now,
        )
    return {"attempt_id": attempt_id, "status": outcome, "version": next_version}


def cancel_dispatch_attempt(
    database_path: str | Path,
    *,
    attempt_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Cancel an unstarted or running attempt and fence out its current lease."""
    attempt_id = _required(attempt_id, "attempt id")
    if reason is not None:
        if not isinstance(reason, str) or len(reason) > 1024:
            raise ValueError("reason must be a string up to 1024 characters")
        reason = reason.strip() or None
    now = _now()
    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _select_attempt(connection, attempt_id)
        if row is None:
            raise ValueError(f"Unknown dispatch attempt: {attempt_id}")
        if row["status"] not in {"Created", "Running"}:
            raise ValueError(f"dispatch attempt cannot be cancelled from {row['status']}")
        next_version = row["version"] + 1
        next_fence = row["fencing_token"] + 1
        connection.execute(
            """
            UPDATE dispatch_attempts
            SET status = 'Cancelled', lease_owner = NULL, lease_token_hash = NULL,
                lease_expires_at = NULL, fencing_token = ?, updated_at = ?,
                version = ?, finished_at = ?, failure_reason = ?
            WHERE attempt_id = ? AND version = ?
            """,
            (next_fence, now, next_version, now, reason, attempt_id, row["version"]),
        )
        _append_event(
            connection,
            aggregate_type="DispatchAttempt",
            aggregate_id=attempt_id,
            event_type="DispatchAttemptCancelled",
            payload={
                "dispatch_id": row["dispatch_id"],
                "fencing_token": next_fence,
                "reason": reason,
                "version": next_version,
            },
            created_at=now,
        )
    return {"attempt_id": attempt_id, "status": "Cancelled", "version": next_version, "fencing_token": next_fence}


def get_dispatch_attempt(database_path: str | Path, *, attempt_id: str) -> dict[str, Any]:
    attempt_id = _required(attempt_id, "attempt id")
    with session(database_path) as connection:
        row = _select_attempt(connection, attempt_id)
    if row is None:
        raise ValueError(f"Unknown dispatch attempt: {attempt_id}")
    return _record(row)


def list_dispatch_attempts(
    database_path: str | Path,
    *,
    work_item_id: str,
) -> list[dict[str, Any]]:
    work_item_id = _required(work_item_id, "work item id")
    with session(database_path) as connection:
        rows = connection.execute(
            """
            SELECT * FROM dispatch_attempts
            WHERE work_item_id = ?
            ORDER BY created_at, attempt_id
            """,
            (work_item_id,),
        ).fetchall()
    return [_record(row) for row in rows]


def _select_attempt(connection, attempt_id: str):
    return connection.execute(
        "SELECT * FROM dispatch_attempts WHERE attempt_id = ?",
        (attempt_id,),
    ).fetchone()


def _record(row) -> dict[str, Any]:
    result = dict(row)
    result.pop("lease_token_hash", None)
    result["contract"] = json.loads(result.pop("contract_json"))
    return result


def _verify_lease(row, worker_id: str, lease_token: str, fencing_token: int, now: str) -> None:
    if row["status"] != "Running":
        raise ValueError(f"dispatch attempt is not running: {row['status']}")
    if row["lease_owner"] != worker_id:
        raise ValueError("lease owner mismatch")
    if not isinstance(lease_token, str) or not lease_token:
        raise ValueError("lease token is required")
    token_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(token_hash, row["lease_token_hash"] or ""):
        raise ValueError("lease token mismatch")
    if type(fencing_token) is not int or fencing_token != row["fencing_token"]:
        raise ValueError("stale fencing token")
    if not row["lease_expires_at"] or datetime.fromisoformat(row["lease_expires_at"]) <= datetime.fromisoformat(now):
        raise ValueError("dispatch lease has expired")


def _set_expired(connection, row, now: str) -> None:
    next_version = row["version"] + 1
    connection.execute(
        """
        UPDATE dispatch_attempts
        SET status = 'Expired', lease_owner = NULL, lease_token_hash = NULL,
            lease_expires_at = NULL, fencing_token = fencing_token + 1,
            updated_at = ?, version = ?, finished_at = ?
        WHERE attempt_id = ? AND version = ?
        """,
        (now, next_version, now, row["attempt_id"], row["version"]),
    )
    _append_event(
        connection,
        aggregate_type="DispatchAttempt",
        aggregate_id=row["attempt_id"],
        event_type="DispatchAttemptExpired",
        payload={"dispatch_id": row["dispatch_id"], "version": next_version},
        created_at=now,
    )


def _validate_lease_seconds(value: int) -> None:
    if type(value) is not int or not 10 <= value <= 3600:
        raise ValueError("lease_seconds must be between 10 and 3600")


def _required(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must not be empty")
    return value.strip()
