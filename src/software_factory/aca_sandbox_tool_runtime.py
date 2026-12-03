"""Qualified ACA Sandbox runtime for lease-bound Tool Gateway operations.

This is the G-B execution adapter. It never executes tools on the Factory host;
all process commands and filesystem operations are delegated to a qualified,
disposable ACA sandbox. Direct network operations remain denied by dispatch v1.
"""
from __future__ import annotations

import json
import queue
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from software_factory.aca_sandbox_runtime import (
    AcaSandboxCleanupError,
    AcaSandboxError,
    AcaSandboxSpec,
    QualificationGate,
    WorkspaceTransferResult,
)
from software_factory.aca_sandbox_sdk_client import AcaSandboxSdkClient
from software_factory.artifacts import ArtifactStore
from software_factory.db import session
from software_factory.tool_execution import ToolExecutionResult
from software_factory.tool_gateway import ToolGatewayError, verify_active_lease
from software_factory.workspace import verify_workspace_artifact


class AcaSandboxToolRuntime:
    """Per-attempt, lease-bound Tool Gateway runtime backed by one ACA sandbox."""

    runtime_id = "aca-sandbox-tool-runtime"

    def __init__(
        self,
        database_path: str | Path,
        *,
        client: AcaSandboxSdkClient,
        qualification_gate: QualificationGate,
        artifact_store: ArtifactStore,
        spec: AcaSandboxSpec,
        attempt_id: str,
        worker_id: str,
        lease_token: str,
        fencing_token: int,
    ) -> None:
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise ValueError("attempt_id must not be empty")
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must not be empty")
        if not isinstance(lease_token, str) or len(lease_token) < 32:
            raise ValueError("lease_token is invalid")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("fencing_token must be positive")
        self.database_path = Path(database_path)
        self.client = client
        self.qualification_gate = qualification_gate
        self.artifact_store = artifact_store
        self.spec = spec
        self.attempt_id = attempt_id
        self.worker_id = worker_id
        self.lease_token = lease_token
        self.fencing_token = fencing_token
        self.sandbox_id: str | None = None
        self.workspace: dict[str, Any] | None = None
        self._deadline: datetime | None = None
        self.cpu_seconds: int | None = None
        self.allowed_argv: list[list[str]] | None = None
        self.max_output_bytes: int | None = None
        self._output_bytes_used = 0
        self._opened = False

    def assert_qualified(self) -> None:
        try:
            self.qualification_gate.assert_qualified(self.spec.adapter_id)
        except Exception:
            if self.sandbox_id is not None:
                self.close()
            raise

    def _assert_lease(self, attempt_id: str, worker_id: str, lease_token: str, fencing_token: int) -> None:
        if (
            attempt_id != self.attempt_id
            or worker_id != self.worker_id
            or lease_token != self.lease_token
            or fencing_token != self.fencing_token
        ):
            raise ToolGatewayError("tool runtime request does not match its bound attempt and lease")
        if self._deadline is not None and datetime.now(timezone.utc) >= self._deadline:
            raise ToolGatewayError("dispatch wall-time limit has expired")
        verify_active_lease(
            self.database_path,
            attempt_id=self.attempt_id,
            worker_id=self.worker_id,
            lease_token=self.lease_token,
            fencing_token=self.fencing_token,
        )

    def _assert_lease_or_close(self) -> None:
        try:
            self._assert_lease(
                self.attempt_id,
                self.worker_id,
                self.lease_token,
                self.fencing_token,
            )
        except Exception as error:
            self.close()
            raise ToolGatewayError("dispatch lease was revoked or expired; sandbox session terminated") from error

    def _load_dispatch_contract(self) -> dict[str, Any]:
        with session(self.database_path) as connection:
            row = connection.execute(
                "SELECT contract_json FROM dispatch_attempts WHERE attempt_id = ?",
                (self.attempt_id,),
            ).fetchone()
        if row is None:
            raise ToolGatewayError("tool runtime dispatch attempt does not exist")
        try:
            contract = json.loads(row["contract_json"])
        except (TypeError, json.JSONDecodeError) as error:
            raise ToolGatewayError("tool runtime dispatch contract is invalid") from error
        if (
            not isinstance(contract, dict)
            or contract.get("attempt_id") != self.attempt_id
            or contract.get("worker_id") != self.worker_id
        ):
            raise ToolGatewayError("tool runtime dispatch contract does not bind this worker and attempt")
        capabilities = contract.get("capabilities")
        limits = contract.get("limits")
        if not isinstance(capabilities, dict) or not isinstance(limits, dict):
            raise ToolGatewayError("tool runtime dispatch contract lacks capabilities or limits")
        if (
            capabilities.get("network") != "deny"
            or capabilities.get("model") != "none"
            or capabilities.get("git") != "none"
            or capabilities.get("deployment") != "none"
        ):
            raise ToolGatewayError("sandbox tool runtime v1 requires network, model, git, and deployment to be denied")
        process = capabilities.get("process")
        allowed_argv = process.get("allowed_argv") if isinstance(process, dict) else None
        if (
            not isinstance(process, dict)
            or type(process.get("max_processes")) is not int
            or process["max_processes"] != 1
            or not isinstance(allowed_argv, list)
            or not allowed_argv
            or any(
                not isinstance(argv, list) or not argv
                or any(not isinstance(part, str) or not part or "\x00" in part for part in argv)
                for argv in allowed_argv
            )
        ):
            raise ToolGatewayError("sandbox tool runtime v1 requires an exact process argv allowlist and one process")
        self.allowed_argv = allowed_argv
        if (
            type(limits.get("wall_seconds")) is not int
            or not 1 <= limits["wall_seconds"] <= self.spec.max_runtime_seconds
            or type(limits.get("cpu_seconds")) is not int
            or not 1 <= limits["cpu_seconds"] <= self.spec.max_runtime_seconds
            or type(limits.get("memory_mb")) is not int
            or not 1 <= limits["memory_mb"] <= self.spec.memory_mib
            or type(limits.get("max_output_bytes")) is not int
            or not 1 <= limits["max_output_bytes"] <= 1024 * 1024
        ):
            raise ToolGatewayError("dispatch resource limits exceed the qualified sandbox tier")
        created_at = datetime.fromisoformat(contract["created_at"])
        contract_expires_at = datetime.fromisoformat(contract["expires_at"])
        wall_deadline = created_at + timedelta(seconds=limits["wall_seconds"])
        cpu_budget_wall_bound = created_at + timedelta(
            seconds=limits["cpu_seconds"] * 1000 / self.spec.cpu_millicores
        )
        self._deadline = min(contract_expires_at, wall_deadline, cpu_budget_wall_bound)
        self.cpu_seconds = limits["cpu_seconds"]
        self.max_output_bytes = limits["max_output_bytes"]
        workspace = contract.get("workspace")
        if not isinstance(workspace, dict):
            raise ToolGatewayError("dispatch contract has no immutable workspace descriptor")
        self.workspace = workspace
        return contract

    def open(self) -> "AcaSandboxToolRuntime":
        if self._opened:
            raise AcaSandboxError("tool runtime session is already open")
        self.assert_qualified()
        self._assert_lease(self.attempt_id, self.worker_id, self.lease_token, self.fencing_token)
        self._load_dispatch_contract()
        self._assert_lease_or_close()
        assert self.workspace is not None
        verify_workspace_artifact(self.artifact_store, self.workspace)
        archive = self.artifact_store.get_bytes(self.workspace["artifact_digest"])
        if self.client.verify_disk_image(self.spec.disk_image_id, self.spec.image_digest) is not True:
            raise AcaSandboxError("disk image content digest does not match the pinned image digest")

        try:
            self.sandbox_id = self.client.create_sandbox(self.spec.create_request)
            if not isinstance(self.sandbox_id, str) or not self.sandbox_id:
                raise AcaSandboxError("ACA Sandbox client returned an invalid sandbox ID")
            if self.client.get_sandbox_state(self.sandbox_id) != "Running":
                raise AcaSandboxError("ACA Sandbox did not reach Running state")
            effective_policy = self.client.get_effective_egress_policy(self.sandbox_id)
            if dict(effective_policy) != self.spec.expected_egress_policy:
                raise AcaSandboxError("effective HTTP/TDS/transport egress policy is not exact deny-by-default")
            self._assert_lease_or_close()
            transfer = self.client.transfer_workspace(self.sandbox_id, archive, self.workspace)
            if not isinstance(transfer, WorkspaceTransferResult):
                raise AcaSandboxError("workspace transfer did not return verified transfer evidence")
            expected = {
                "archive_digest": self.workspace["artifact_digest"],
                "manifest_digest": self.workspace["manifest_digest"],
                "file_count": self.workspace["file_count"],
                "source_repository": self.workspace["source_repository"],
                "source_revision": self.workspace["source_revision"],
            }
            actual = {
                "archive_digest": transfer.archive_digest,
                "manifest_digest": transfer.manifest_digest,
                "file_count": transfer.file_count,
                "source_repository": transfer.source_repository,
                "source_revision": transfer.source_revision,
            }
            if actual != expected:
                raise AcaSandboxError("workspace transfer evidence differs from the dispatch contract")
            self._assert_lease(self.attempt_id, self.worker_id, self.lease_token, self.fencing_token)
            self._opened = True
            return self
        except Exception:
            if self.sandbox_id is not None:
                try:
                    if self.client.delete_sandbox(self.sandbox_id) is not True:
                        raise AcaSandboxCleanupError("failed to confirm sandbox deletion after session setup failure")
                    self.sandbox_id = None
                except AcaSandboxCleanupError:
                    raise
                except Exception as error:
                    raise AcaSandboxCleanupError("sandbox cleanup failed after session setup failure") from error
            raise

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
    ) -> ToolExecutionResult:
        if not self._opened or self.sandbox_id is None:
            raise AcaSandboxError("tool runtime session is not open")
        self.assert_qualified()
        if (
            attempt_id != self.attempt_id
            or worker_id != self.worker_id
            or lease_token != self.lease_token
            or fencing_token != self.fencing_token
        ):
            raise ToolGatewayError("tool runtime request does not match its bound attempt and lease")
        self._assert_lease_or_close()
        if type(max_output_bytes) is not int or not 1 <= max_output_bytes <= 1024 * 1024:
            raise ValueError("max_output_bytes is invalid")
        if self.max_output_bytes is None:
            raise AcaSandboxError("dispatch output budget is not initialized")
        remaining_output = self.max_output_bytes - self._output_bytes_used
        effective_output_limit = min(max_output_bytes, remaining_output)
        if effective_output_limit < 1:
            self.close()
            raise AcaSandboxError("dispatch output budget is exhausted")

        if operation == "filesystem.read":
            data = self.client.read_workspace_file(
                self.sandbox_id,
                resource,
                max_bytes=min(effective_output_limit, 512 * 1024),
            )
            self._assert_lease_or_close()
            if len(data) > effective_output_limit:
                self.close()
                raise AcaSandboxError("filesystem read exceeds the remaining dispatch output budget")
            self._output_bytes_used += len(data)
            return ToolExecutionResult(
                operation=operation,
                resource=resource,
                exit_code=0,
                read_bytes=data,
            )
        if operation == "filesystem.write":
            if payload is None:
                raise ValueError("filesystem.write requires a byte payload")
            digest = self.client.write_workspace_file(self.sandbox_id, resource, payload)
            self._assert_lease_or_close()
            return ToolExecutionResult(
                operation=operation,
                resource=resource,
                exit_code=0,
                written_digest=digest,
            )
        if operation == "process.exec":
            try:
                argv = json.loads(resource)
            except json.JSONDecodeError as error:
                raise ValueError("process.exec resource is not canonical JSON argv") from error
            if (
                not isinstance(argv, list) or not argv or any(not isinstance(part, str) for part in argv)
                or self.allowed_argv is None or argv not in self.allowed_argv
            ):
                raise ToolGatewayError("process.exec argv is not in the exact dispatch allowlist")
            result_queue: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)
            active_sandbox_id = self.sandbox_id

            def run_sandbox_command() -> None:
                try:
                    result_queue.put((True, self.client.execute_argv(
                        active_sandbox_id,
                        argv,
                        allowed_argv=self.allowed_argv,
                        timeout_seconds=min(60, max(1, self.spec.max_runtime_seconds - 5)),
                        cpu_seconds=self.cpu_seconds,
                        max_output_bytes=min(effective_output_limit, 64 * 1024),
                    )))
                except BaseException as error:
                    result_queue.put((False, error))

            worker = threading.Thread(target=run_sandbox_command, daemon=True)
            worker.start()
            while True:
                try:
                    succeeded, value = result_queue.get(timeout=0.25)
                    if not succeeded:
                        self.close()
                        raise value
                    result = value
                    break
                except queue.Empty:
                    self._assert_lease_or_close()
            self._assert_lease_or_close()
            stdout = result.stdout.encode("utf-8")
            stderr = result.stderr.encode("utf-8")
            output_size = len(stdout) + len(stderr)
            if output_size > effective_output_limit:
                self.close()
                raise AcaSandboxError("process output exceeds the remaining dispatch output budget")
            self._output_bytes_used += output_size
            return ToolExecutionResult(
                operation=operation,
                resource=resource,
                exit_code=result.exit_code,
                stdout=stdout,
                stderr=stderr,
            )
        raise ValueError(f"unsupported tool operation: {operation!r}")

    def close(self) -> None:
        if self.sandbox_id is None:
            self._opened = False
            return
        sandbox_id = self.sandbox_id
        if self.client.delete_sandbox(sandbox_id) is not True:
            raise AcaSandboxCleanupError("ACA Sandbox deletion could not be confirmed")
        self.sandbox_id = None
        self._opened = False

    def __enter__(self) -> "AcaSandboxToolRuntime":
        return self.open()

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()
