"""One-time, lease-bound Tool Gateway capabilities.

The gateway authorizes operation metadata only. It never reads/writes project files,
starts processes, performs network requests, or invokes a model.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from software_factory.db import session
from software_factory.service import _append_event, _now

_PROTECTED_WRITE_PREFIXES = (
    ".git",
    ".software-factory",
    ".github/workflows",
    "src/software_factory/policy.py",
    "src/software_factory/verification.py",
    "src/software_factory/approvals.py",
    "src/software_factory/tool_gateway.py",
    "src/software_factory/sandbox.py",
)
_OPERATIONS = {"filesystem.read", "filesystem.write", "process.exec"}


class ToolGatewayError(ValueError):
    """Raised when a capability request exceeds the dispatch contract."""


def resource_for_argv(argv: list[str]) -> str:
    if not isinstance(argv, list) or not argv or any(
        not isinstance(part, str) or not part.strip() for part in argv
    ):
        raise ToolGatewayError("argv must be a non-empty string array")
    return json.dumps(argv, ensure_ascii=False, separators=(",", ":"))


def issue_capability(
    database_path: str | Path,
    *,
    attempt_id: str,
    worker_id: str,
    lease_token: str,
    fencing_token: int,
    operation: str,
    resource: str,
    route: str = "local",
    ttl_seconds: int = 60,
) -> dict[str, Any]:
    """Issue one short-lived capability for an exact operation/resource pair."""
    attempt_id = _required(attempt_id, "attempt_id")
    worker_id = _required(worker_id, "worker_id")
    if not isinstance(lease_token, str) or len(lease_token) < 32:
        raise ToolGatewayError("lease_token is invalid")
    if type(fencing_token) is not int or fencing_token < 1:
        raise ToolGatewayError("fencing_token must be a positive integer")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 300:
        raise ToolGatewayError("ttl_seconds must be between 1 and 300")
    if route != "local":
        raise ToolGatewayError("dispatch schema v1 permits only the local tool route")
    if not isinstance(operation, str) or operation not in _OPERATIONS:
        raise ToolGatewayError(f"operation is not permitted by dispatch schema v1: {operation!r}")

    now = _now()
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    token_id = str(uuid.uuid4())

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        attempt = connection.execute(
            "SELECT * FROM dispatch_attempts WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        if attempt is None:
            raise ToolGatewayError(f"Unknown dispatch attempt: {attempt_id}")
        contract = json.loads(attempt["contract_json"])
        _verify_current_lease(
            attempt,
            worker_id=worker_id,
            lease_token=lease_token,
            fencing_token=fencing_token,
            now=now,
        )
        normalized_resource = _authorize_contract_capability(
            contract,
            operation=operation,
            resource=resource,
        )
        lease_expiry = datetime.fromisoformat(attempt["lease_expires_at"])
        contract_expiry = datetime.fromisoformat(contract["expires_at"])
        token_expiry = min(
            datetime.fromisoformat(now) + timedelta(seconds=ttl_seconds),
            lease_expiry,
            contract_expiry,
        )
        if token_expiry <= datetime.fromisoformat(now):
            raise ToolGatewayError("no remaining lease time for a capability token")

        connection.execute(
            """
            INSERT INTO capability_tokens(
                token_id, token_hash, attempt_id, project_id, work_item_id,
                worker_id, operation, resource, route, fencing_token,
                expires_at, status, created_at, updated_at, version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Issued', ?, ?, 0)
            """,
            (
                token_id, token_hash, attempt_id, contract["project_id"],
                contract["work_item_id"], worker_id, operation,
                normalized_resource, route, fencing_token,
                token_expiry.isoformat(), now, now,
            ),
        )
        _append_event(
            connection,
            aggregate_type="CapabilityToken",
            aggregate_id=token_id,
            event_type="CapabilityTokenIssued",
            payload={
                "attempt_id": attempt_id,
                "project_id": contract["project_id"],
                "work_item_id": contract["work_item_id"],
                "worker_id": worker_id,
                "operation": operation,
                "resource": normalized_resource,
                "route": route,
                "fencing_token": fencing_token,
                "expires_at": token_expiry.isoformat(),
                "token_hash_stored": True,
                "token_value_logged": False,
            },
            created_at=now,
        )

    return {
        "token_id": token_id,
        "capability_token": token,
        "attempt_id": attempt_id,
        "worker_id": worker_id,
        "operation": operation,
        "resource": normalized_resource,
        "route": route,
        "fencing_token": fencing_token,
        "expires_at": token_expiry.isoformat(),
        "single_use": True,
        "execution_performed": False,
    }


def authorize_tool_call(
    database_path: str | Path,
    *,
    capability_token: str,
    attempt_id: str,
    worker_id: str,
    operation: str,
    resource: str,
    route: str = "local",
    lease_token: str | None = None,
    fencing_token: int | None = None,
) -> dict[str, Any]:
    """Consume a capability exactly once after rechecking the active attempt lease."""

    if not isinstance(capability_token, str) or len(capability_token) < 32:
        return _denied("invalid_capability_token")
    attempt_id = _required(attempt_id, "attempt_id")
    worker_id = _required(worker_id, "worker_id")
    if route != "local":
        return _denied("route_not_permitted")
    token_hash = hashlib.sha256(capability_token.encode("utf-8")).hexdigest()
    now = _now()

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        token_row = connection.execute(
            "SELECT * FROM capability_tokens WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
        if token_row is None:
            return _denied("unknown_capability_token")
        if token_row["status"] != "Issued":
            return _denied(f"capability_{token_row['status'].lower()}")
        if (
            token_row["attempt_id"] != attempt_id
            or token_row["worker_id"] != worker_id
            or token_row["operation"] != operation
            or token_row["resource"] != resource
            or token_row["route"] != route
        ):
            return _denied("capability_scope_mismatch")

        attempt = connection.execute(
            "SELECT * FROM dispatch_attempts WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        if attempt is None:
            return _denied("dispatch_attempt_missing")
        contract = json.loads(attempt["contract_json"])
        if lease_token is not None:
            if type(fencing_token) is not int or fencing_token < 1:
                return _denied("invalid_fencing_token")
            try:
                _verify_current_lease(
                    attempt,
                    worker_id=worker_id,
                    lease_token=lease_token,
                    fencing_token=fencing_token,
                    now=now,
                )
            except ToolGatewayError:
                return _denied("dispatch_lease_token_mismatch")
            if token_row["fencing_token"] != fencing_token:
                return _denied("capability_fencing_token_mismatch")
        elif fencing_token is not None:
            return _denied("lease_token_required")
        now_dt = datetime.fromisoformat(now)
        if datetime.fromisoformat(token_row["expires_at"]) <= now_dt:
            _expire_token(connection, token_row, now)
            return _denied("capability_expired")
        if (
            attempt["status"] != "Running"
            or attempt["worker_id"] != worker_id
            or attempt["lease_owner"] != worker_id
            or attempt["fencing_token"] != token_row["fencing_token"]
            or token_row["project_id"] != contract["project_id"]
            or token_row["work_item_id"] != contract["work_item_id"]
            or attempt["lease_expires_at"] is None
            or datetime.fromisoformat(attempt["lease_expires_at"]) <= now_dt
            or datetime.fromisoformat(contract["expires_at"]) <= now_dt
        ):
            _expire_token(connection, token_row, now)
            return _denied("dispatch_lease_expired_or_fenced")

        normalized_resource = _authorize_contract_capability(
            contract,
            operation=operation,
            resource=resource,
        )
        if normalized_resource != token_row["resource"]:
            return _denied("capability_resource_mismatch")

        next_version = token_row["version"] + 1
        connection.execute(
            """
            UPDATE capability_tokens
            SET status = 'Consumed', consumed_at = ?, updated_at = ?, version = ?
            WHERE token_id = ? AND status = 'Issued' AND version = ?
            """,
            (now, now, next_version, token_row["token_id"], token_row["version"]),
        )
        _append_event(
            connection,
            aggregate_type="CapabilityToken",
            aggregate_id=token_row["token_id"],
            event_type="CapabilityTokenConsumed",
            payload={
                "attempt_id": attempt_id,
                "worker_id": worker_id,
                "operation": operation,
                "resource": normalized_resource,
                "fencing_token": token_row["fencing_token"],
                "version": next_version,
                "tool_executed": False,
            },
            created_at=now,
        )

    return {
        "authorized": True,
        "token_id": token_row["token_id"],
        "attempt_id": attempt_id,
        "worker_id": worker_id,
        "operation": operation,
        "resource": normalized_resource,
        "route": route,
        "fencing_token": token_row["fencing_token"],
        "token_consumed": True,
        "tool_executed": False,
    }


def list_capabilities(
    database_path: str | Path,
    *,
    attempt_id: str,
) -> list[dict[str, Any]]:
    attempt_id = _required(attempt_id, "attempt_id")
    with session(database_path) as connection:
        rows = connection.execute(
            """
            SELECT token_id, attempt_id, worker_id, operation, resource,
                   route, fencing_token, expires_at, status, created_at,
                   consumed_at, revoked_at, version
            FROM capability_tokens
            WHERE attempt_id = ?
            ORDER BY created_at, token_id
            """,
            (attempt_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def verify_active_lease(
    database_path: str | Path,
    *,
    attempt_id: str,
    worker_id: str,
    lease_token: str,
    fencing_token: int,
) -> dict[str, Any]:
    """Re-check the current attempt lease immediately before sandbox I/O."""
    attempt_id = _required(attempt_id, "attempt_id")
    worker_id = _required(worker_id, "worker_id")
    if not isinstance(lease_token, str) or len(lease_token) < 32:
        raise ToolGatewayError("lease_token is invalid")
    if type(fencing_token) is not int or fencing_token < 1:
        raise ToolGatewayError("fencing_token must be a positive integer")
    with session(database_path) as connection:
        attempt = connection.execute(
            "SELECT * FROM dispatch_attempts WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        if attempt is None:
            raise ToolGatewayError(f"Unknown dispatch attempt: {attempt_id}")
        _verify_current_lease(
            attempt,
            worker_id=worker_id,
            lease_token=lease_token,
            fencing_token=fencing_token,
            now=_now(),
        )
        return {
            "active": True,
            "attempt_id": attempt_id,
            "worker_id": worker_id,
            "fencing_token": fencing_token,
            "lease_expires_at": attempt["lease_expires_at"],
        }


def tool_gateway_status() -> dict[str, Any]:
    return {
        "capability_tokens": "available",
        "token_storage": "sha256_hash_only",
        "token_lifetime": "bounded_by_lease_and_contract",
        "token_replay": "denied_single_use",
        "fencing_revocation": "automatic",
        "authorized_operations": sorted(_OPERATIONS),
        "network_model_git_deployment": "denied_by_dispatch_schema_v1",
        "execution_handoff_contract": "available",
        "tool_execution": "disabled_until_independent_runtime_qualification",
        "execution_backend": "injected_qualified_sandbox_only",
        "sandbox_runtime_adapter": "aca_sandbox_tool_runtime_implemented_unqualified",
        "filesystem_tools": "descriptor_relative_no_follow",
        "process_tools": "unprivileged_nobody_prlimit_timeout",
        "network_proxy": "not_implemented_direct_egress_denied",
        "lease_revalidation": "required_before_each_runtime_operation",
        "worker_execution_enabled": False,
    }


def _authorize_contract_capability(
    contract: dict[str, Any],
    *,
    operation: str,
    resource: str,
) -> str:
    if not isinstance(operation, str) or operation not in _OPERATIONS:
        raise ToolGatewayError(f"operation is not permitted by dispatch schema v1: {operation!r}")
    if not isinstance(resource, str) or not resource or len(resource) > 2048:
        raise ToolGatewayError("resource must be a non-empty string of at most 2048 characters")
    capabilities = contract["capabilities"]

    if operation in {"filesystem.read", "filesystem.write"}:
        path = PurePosixPath(resource)
        raw_parts = resource.split("/")
        if (
            path.is_absolute()
            or any(part in {"", ".", ".."} for part in raw_parts)
            or "\\" in resource
            or ":" in raw_parts[0]
        ):
            raise ToolGatewayError("filesystem resource must be a safe relative POSIX path")
        normalized = path.as_posix()
        if operation == "filesystem.write" and any(
            _within(normalized, protected) for protected in _PROTECTED_WRITE_PREFIXES
        ):
            raise ToolGatewayError("filesystem write targets a Factory-protected path")
        key = "read_paths" if operation == "filesystem.read" else "write_paths"
        allowed = capabilities["filesystem"][key]
        if not any(_within(normalized, prefix) for prefix in allowed):
            raise ToolGatewayError(f"filesystem path is outside contract {key}")
        return normalized

    try:
        argv = json.loads(resource)
    except json.JSONDecodeError as error:
        raise ToolGatewayError("process.exec resource must be a JSON argv array") from error
    if not isinstance(argv, list) or any(not isinstance(part, str) for part in argv):
        raise ToolGatewayError("process.exec resource must be a JSON string array")
    canonical = json.dumps(argv, ensure_ascii=False, separators=(",", ":"))
    process = capabilities["process"]
    if process["max_processes"] < 1 or argv not in process["allowed_argv"]:
        raise ToolGatewayError("process argv is not exactly allowed by the dispatch contract")
    return canonical


def _verify_current_lease(
    attempt,
    *,
    worker_id: str,
    lease_token: str,
    fencing_token: int,
    now: str,
) -> None:
    if attempt["status"] != "Running":
        raise ToolGatewayError("dispatch attempt is not Running")
    if attempt["worker_id"] != worker_id or attempt["lease_owner"] != worker_id:
        raise ToolGatewayError("Worker does not own the active dispatch lease")
    expected_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
    if (
        not attempt["lease_token_hash"]
        or not hmac.compare_digest(attempt["lease_token_hash"], expected_hash)
    ):
        raise ToolGatewayError("dispatch lease token mismatch")
    if attempt["fencing_token"] != fencing_token:
        raise ToolGatewayError("stale dispatch fencing token")
    if (
        attempt["lease_expires_at"] is None
        or datetime.fromisoformat(attempt["lease_expires_at"]) <= datetime.fromisoformat(now)
    ):
        raise ToolGatewayError("dispatch lease has expired")


def _expire_token(connection, token_row, now: str) -> None:
    next_version = token_row["version"] + 1
    connection.execute(
        """
        UPDATE capability_tokens
        SET status = 'Expired', updated_at = ?, version = ?
        WHERE token_id = ? AND status = 'Issued' AND version = ?
        """,
        (now, next_version, token_row["token_id"], token_row["version"]),
    )
    _append_event(
        connection,
        aggregate_type="CapabilityToken",
        aggregate_id=token_row["token_id"],
        event_type="CapabilityTokenExpired",
        payload={"attempt_id": token_row["attempt_id"], "version": next_version},
        created_at=now,
    )


def _within(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


def _required(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ToolGatewayError(f"{label} must not be empty")
    return value.strip()


def _denied(reason: str) -> dict[str, Any]:
    return {
        "authorized": False,
        "reason": reason,
        "tool_executed": False,
    }
