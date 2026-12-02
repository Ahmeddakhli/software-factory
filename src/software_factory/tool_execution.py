"""Lease-bound Tool Gateway execution handoff.

This layer consumes the Factory's one-time capability and delegates the actual
operation to a separately qualified sandbox runtime. It never executes tools
on the Factory host. No concrete runtime is enabled by this module.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from software_factory import tool_gateway
from software_factory.db import session
from software_factory.service import _append_event, _now


MAX_TOOL_INPUT_BYTES = 1024 * 1024
MAX_TOOL_OUTPUT_BYTES = 1024 * 1024


class ToolRuntimeNotQualified(RuntimeError):
    """Raised when the isolated runtime cannot prove G-A/G-B qualification."""


@dataclass(frozen=True)
class ToolExecutionResult:
    operation: str
    resource: str
    exit_code: int
    read_bytes: bytes = b""
    stdout: bytes = b""
    stderr: bytes = b""
    written_digest: str | None = None

    def __post_init__(self) -> None:
        if self.operation not in {"filesystem.read", "filesystem.write", "process.exec"}:
            raise ValueError("unsupported tool result operation")
        if not isinstance(self.resource, str) or not self.resource:
            raise ValueError("resource must be a non-empty string")
        if type(self.exit_code) is not int:
            raise ValueError("exit_code must be an integer")
        for name in ("read_bytes", "stdout", "stderr"):
            if not isinstance(getattr(self, name), bytes):
                raise ValueError(f"{name} must be bytes")
        if sum(len(getattr(self, name)) for name in ("read_bytes", "stdout", "stderr")) > MAX_TOOL_OUTPUT_BYTES:
            raise ValueError("tool output exceeds the hard 1 MiB response limit")
        if self.written_digest is not None and (
            not isinstance(self.written_digest, str)
            or len(self.written_digest) != 64
            or any(char not in "0123456789abcdef" for char in self.written_digest)
        ):
            raise ValueError("written_digest must be a lowercase SHA-256 digest")
        if self.operation == "filesystem.read" and (self.exit_code != 0 or self.stdout or self.stderr or self.written_digest):
            raise ValueError("filesystem.read result shape is invalid")
        if self.operation == "filesystem.write" and (
            self.exit_code != 0 or self.read_bytes or self.stdout or self.stderr or self.written_digest is None
        ):
            raise ValueError("filesystem.write result shape is invalid")
        if self.operation == "process.exec" and (self.read_bytes or self.written_digest):
            raise ValueError("process.exec result shape is invalid")


class QualifiedToolRuntime(Protocol):
    """Sandbox-owned operation interface; implementations must enforce lease lifetime.

    assert_qualified must verify the exact runtime's independently signed G-A/G-B
    evidence before any capability is consumed.

    execute_tool must re-check the active attempt/Worker/fencing lease before
    touching the workspace, enforce contract paths and resource limits inside
    the sandbox, use descriptor-relative no-follow filesystem access, and kill
    child process groups immediately if the lease is revoked or expires.
    """

    runtime_id: str

    def assert_qualified(self) -> None: ...

    def execute_tool(
        self,
        *,
        attempt_id: str,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
        operation: str,
        resource: str,
        payload: bytes | None,
        max_output_bytes: int,
    ) -> ToolExecutionResult: ...


def execute_tool_call(
    database_path: str | Path,
    *,
    runtime: QualifiedToolRuntime,
    capability_token: str,
    attempt_id: str,
    worker_id: str,
    lease_token: str,
    fencing_token: int,
    operation: str,
    resource: str,
    payload: bytes | None = None,
) -> dict:
    """Consume one exact capability and hand off to a qualified sandbox only."""
    if not isinstance(lease_token, str) or len(lease_token) < 32:
        raise ValueError("lease_token is invalid")
    if type(fencing_token) is not int or fencing_token < 1:
        raise ValueError("fencing_token must be a positive integer")
    if payload is not None and not isinstance(payload, bytes):
        raise ValueError("payload must be bytes or None")
    if payload is not None and len(payload) > MAX_TOOL_INPUT_BYTES:
        raise ValueError("tool input exceeds the hard 1 MiB request limit")
    if operation == "filesystem.write":
        if payload is None:
            raise ValueError("filesystem.write requires a byte payload")
    elif payload is not None:
        raise ValueError("payload is accepted only for filesystem.write")

    runtime_id = getattr(runtime, "runtime_id", None)
    if not isinstance(runtime_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", runtime_id):
        raise ValueError("runtime_id must be a safe non-secret identifier")

    # Fail before consuming a single-use capability if G-A/G-B is unavailable.
    runtime.assert_qualified()

    authorization = tool_gateway.authorize_tool_call(
        database_path,
        capability_token=capability_token,
        attempt_id=attempt_id,
        worker_id=worker_id,
        operation=operation,
        resource=resource,
        lease_token=lease_token,
        fencing_token=fencing_token,
    )
    if authorization.get("authorized") is not True:
        return {
            "authorized": False,
            "executed": False,
            "reason": authorization.get("reason", "tool_authorization_denied"),
        }

    try:
        result = runtime.execute_tool(
            attempt_id=attempt_id,
            worker_id=worker_id,
            lease_token=lease_token,
            fencing_token=fencing_token,
            operation=operation,
            resource=authorization["resource"],
            payload=payload,
            max_output_bytes=MAX_TOOL_OUTPUT_BYTES,
        )
        if not isinstance(result, ToolExecutionResult):
            raise TypeError("qualified tool runtimes must return ToolExecutionResult")
        if result.operation != operation or result.resource != authorization["resource"]:
            raise ValueError("runtime result does not match the consumed capability scope")
        if operation == "filesystem.write":
            expected = hashlib.sha256(payload or b"").hexdigest()
            if result.written_digest != expected:
                raise ValueError("runtime write digest does not match the authorized payload")
        event_type = "ToolExecutionCompleted" if result.exit_code == 0 else "ToolExecutionFailed"
        summary = {
            "attempt_id": attempt_id,
            "worker_id": worker_id,
            "token_id": authorization["token_id"],
            "operation": operation,
            "resource": authorization["resource"],
            "runtime_id": runtime_id,
            "fencing_token": fencing_token,
            "exit_code": result.exit_code,
            "read_digest": hashlib.sha256(result.read_bytes).hexdigest() if result.read_bytes else None,
            "stdout_digest": hashlib.sha256(result.stdout).hexdigest() if result.stdout else None,
            "stderr_digest": hashlib.sha256(result.stderr).hexdigest() if result.stderr else None,
            "written_digest": result.written_digest,
            "output_bytes": len(result.read_bytes) + len(result.stdout) + len(result.stderr),
            "payload_digest": hashlib.sha256(payload).hexdigest() if payload is not None else None,
        }
        _record_execution_event(database_path, event_type, summary)
        return {
            "authorized": True,
            "executed": True,
            "status": "Succeeded" if result.exit_code == 0 else "Failed",
            "operation": operation,
            "resource": authorization["resource"],
            "runtime_id": runtime.runtime_id,
            "exit_code": result.exit_code,
            "read_bytes": result.read_bytes,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "written_digest": result.written_digest,
            "output_bytes": summary["output_bytes"],
        }
    except Exception as error:
        _record_execution_event(database_path, "ToolExecutionFailed", {
            "attempt_id": attempt_id,
            "worker_id": worker_id,
            "token_id": authorization["token_id"],
            "operation": operation,
            "resource": authorization["resource"],
            "runtime_id": runtime_id,
            "fencing_token": fencing_token,
            "failure_type": type(error).__name__,
            "failure_message": str(error)[:512],
            "payload_digest": hashlib.sha256(payload).hexdigest() if payload is not None else None,
        })
        raise


def _record_execution_event(database_path: str | Path, event_type: str, payload: dict) -> None:
    with session(database_path) as connection:
        _append_event(
            connection,
            aggregate_type="ToolExecution",
            aggregate_id=payload["token_id"],
            event_type=event_type,
            payload=payload,
            created_at=_now(),
        )
