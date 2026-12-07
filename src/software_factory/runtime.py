"""Runtime adapter interfaces and a fixture-only supervisor.

No project source code is executed by this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from software_factory import dispatch_store
from software_factory.lease_validation import assert_active_dispatch_lease


class RuntimeNotQualified(RuntimeError):
    """Raised when an execution runtime has not passed its qualification gate."""


@dataclass(frozen=True)
class ExecutionResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    artifacts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.exit_code) is not int:
            raise ValueError("exit_code must be an integer")
        if not isinstance(self.stdout, str) or not isinstance(self.stderr, str):
            raise ValueError("stdout and stderr must be strings")
        if not isinstance(self.artifacts, tuple) or any(
            not isinstance(item, str) or not item for item in self.artifacts
        ):
            raise ValueError("artifacts must be a tuple of non-empty strings")


class RuntimeAdapter(Protocol):
    runtime_name: str

    def assert_qualified(self) -> None: ...

    def execute(self, contract: dict[str, Any], *, fixture_id: str | None = None) -> ExecutionResult: ...


@dataclass
class FixtureRuntime:
    """Returns pre-registered deterministic results; never starts a process."""

    fixtures: dict[str, ExecutionResult]
    runtime_name: str = field(default="fixture", init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.fixtures, dict) or any(
            not isinstance(key, str) or not key
            or not isinstance(value, ExecutionResult)
            for key, value in self.fixtures.items()
        ):
            raise ValueError("fixtures must map non-empty IDs to ExecutionResult values")

    def assert_qualified(self) -> None:
        return None

    def execute(
        self,
        contract: dict[str, Any],
        *,
        fixture_id: str | None = None,
    ) -> ExecutionResult:
        if not fixture_id or fixture_id not in self.fixtures:
            raise ValueError(f"unknown fixture: {fixture_id!r}")
        result = self.fixtures[fixture_id]
        if not isinstance(result, ExecutionResult):
            raise TypeError("fixture values must be ExecutionResult instances")
        return result


class LocalSandboxRuntime:
    """bwrap/seccomp/cgroup runtime. Unusable unless a qualification gate is supplied
    and passes on every call; the default (no gate) keeps it disabled."""

    runtime_name = "local-sandbox"

    def __init__(
        self,
        *,
        qualification_gate: Any = None,
        command_provider: Any = None,
        workspace_root: str | Path | None = None,
        workspace_populator: Any = None,
        artifact_collector: Any = None,
        limits: Any = None,
    ) -> None:
        self.qualification_gate = qualification_gate
        self.command_provider = command_provider
        self.workspace_root = Path(workspace_root) if workspace_root is not None else None
        self.workspace_populator = workspace_populator
        self.artifact_collector = artifact_collector
        self.limits = limits

    def assert_qualified(self) -> None:
        if self.qualification_gate is None:
            raise RuntimeNotQualified(
                "LocalSandboxRuntime is disabled: no signed, host-bound Local Sandbox Proof "
                "report (G-A) has been supplied via a qualification gate."
            )
        self.qualification_gate.assert_qualified()

    def execute(
        self,
        contract: dict[str, Any],
        *,
        fixture_id: str | None = None,
    ) -> ExecutionResult:
        import shutil
        import tempfile

        from software_factory.local_sandbox import Limits, run_sandboxed

        if fixture_id is not None:
            raise ValueError("LocalSandboxRuntime does not accept fixture IDs")
        self.assert_qualified()
        if not isinstance(contract, dict):
            raise ValueError("dispatch contract must be an object")
        if self.command_provider is None or self.workspace_root is None:
            raise RuntimeNotQualified("LocalSandboxRuntime requires a command provider and workspace root")
        argv = self.command_provider(contract)
        if not isinstance(argv, list) or not argv or any(not isinstance(a, str) for a in argv):
            raise ValueError("command provider must return a non-empty list of strings")
        limits = self._contract_limits(contract, argv)
        root = self.workspace_root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        workspace = Path(tempfile.mkdtemp(prefix="sf-attempt-", dir=root))
        artifacts: tuple[str, ...] = ()
        try:
            workspace.chmod(0o700)
            if self.workspace_populator is not None:
                self.workspace_populator(contract, workspace)
            result = run_sandboxed(argv, workspace, limits)
            if self.artifact_collector is not None:
                artifacts = tuple(self.artifact_collector(workspace))
        finally:
            shutil.rmtree(workspace)  # failure to clean up raises: fail closed
        limits_cap = contract["limits"]["max_output_bytes"]
        stdout = result.stdout.encode()[:limits_cap].decode("utf-8", "ignore")
        stderr = result.stderr.encode()[:limits_cap].decode("utf-8", "ignore")
        if result.timed_out:
            return ExecutionResult(124, stdout, stderr + "\nsandbox wall-clock timeout", artifacts)
        return ExecutionResult(result.exit_code, stdout, stderr, artifacts)

    def _contract_limits(self, contract: dict[str, Any], argv: list[str]) -> Any:
        """Enforce the approved contract: deny-network, exact argv allow-list, and its limits
        (never above this runtime's own ceiling)."""
        from software_factory.local_sandbox import Limits

        ceiling = self.limits or Limits()
        caps, lim = contract.get("capabilities"), contract.get("limits")
        if not isinstance(caps, dict) or not isinstance(lim, dict):
            raise ValueError("dispatch contract must include capabilities and limits")
        if caps.get("network") != "deny":
            raise RuntimeNotQualified("LocalSandboxRuntime only runs contracts with network=deny")
        process = caps.get("process")
        allowed = process.get("allowed_argv") if isinstance(process, dict) else None
        if not isinstance(allowed, list) or argv not in allowed:
            raise ValueError("command is not in the contract's allowed_argv")
        for key in ("wall_seconds", "cpu_seconds", "memory_mb", "max_output_bytes"):
            if type(lim.get(key)) is not int or lim[key] <= 0:
                raise ValueError(f"contract limit {key} must be a positive integer")
        max_processes = process.get("max_processes")
        if type(max_processes) is not int or max_processes <= 0:
            raise ValueError("contract process.max_processes must be a positive integer")
        return Limits(
            wall_seconds=min(ceiling.wall_seconds, lim["wall_seconds"]),
            cpu_seconds=min(ceiling.cpu_seconds, lim["cpu_seconds"]),
            memory_bytes=min(ceiling.memory_bytes, lim["memory_mb"] * 1024 * 1024),
            max_processes=min(ceiling.max_processes, max_processes),
            max_file_bytes=ceiling.max_file_bytes,
            max_open_files=ceiling.max_open_files,
            cpu_quota_percent=ceiling.cpu_quota_percent,
        )


class RuntimeSupervisor:
    """Supervises one claimed attempt with a qualified runtime adapter."""

    def __init__(self, database_path: str | Path, runtime: RuntimeAdapter, *, binding_verifier: Any = None):
        self.database_path = database_path
        self.runtime = runtime
        if getattr(runtime, "requires_dispatch_binding", False):
            # A runtime that declares the requirement can never run with a weaker or missing verifier.
            from software_factory.workforce_lifecycle import verify_dispatch_binding

            binding_verifier = verify_dispatch_binding
        self.binding_verifier = binding_verifier

    def run_attempt(
        self,
        *,
        attempt_id: str,
        worker_id: str,
        fixture_id: str | None = None,
        lease_seconds: int = 60,
    ) -> dict[str, Any]:
        self.runtime.assert_qualified()
        lease = dispatch_store.claim_dispatch_attempt(
            self.database_path,
            attempt_id=attempt_id,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
        )
        if not lease.get("claimed", True):
            return {
                "attempt_id": attempt_id,
                "status": lease["status"],
                "runtime": self.runtime.runtime_name,
            }
        return self.run_claimed_attempt(
            attempt_id=attempt_id,
            worker_id=worker_id,
            lease=lease,
            fixture_id=fixture_id,
        )

    def run_next(
        self,
        *,
        worker_id: str,
        fixture_id: str | None = None,
        lease_seconds: int = 60,
    ) -> dict[str, Any]:
        """Claim and supervise at most one queued attempt for this Worker."""
        self.runtime.assert_qualified()
        lease = dispatch_store.claim_next_dispatch_attempt(
            self.database_path,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
        )
        if not lease.get("claimed", False):
            return {
                "attempt_id": lease.get("attempt_id"),
                "status": lease["status"],
                "runtime": self.runtime.runtime_name,
                "claimed": False,
            }
        return self.run_claimed_attempt(
            attempt_id=lease["attempt_id"],
            worker_id=worker_id,
            lease=lease,
            fixture_id=fixture_id,
        )

    def run_claimed_attempt(
        self,
        *,
        attempt_id: str,
        worker_id: str,
        lease: dict[str, Any],
        fixture_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute only after the runtime and the supplied lease are qualified."""
        self.runtime.assert_qualified()
        if (
            not isinstance(lease, dict)
            or lease.get("attempt_id") != attempt_id
            or lease.get("worker_id") != worker_id
            or not isinstance(lease.get("lease_token"), str)
            or type(lease.get("fencing_token")) is not int
        ):
            raise ValueError("lease does not match the requested attempt and worker")

        # A caller may invoke this entrypoint directly. Verify the bearer token,
        # owner, expiry, and fencing generation before asking the runtime to execute.
        assert_active_dispatch_lease(
            self.database_path,
            attempt_id=attempt_id,
            worker_id=worker_id,
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
        )
        attempt = dispatch_store.get_dispatch_attempt(
            self.database_path, attempt_id=attempt_id
        )
        if attempt["status"] != "Running":
            return {
                "attempt_id": attempt_id,
                "runtime": self.runtime.runtime_name,
                "status": attempt["status"],
                "execution_performed": False,
            }

        if self.binding_verifier is not None:
            # Before the runtime (and therefore before any model request) runs. A rejected attempt is failed
            # terminally: its lease is released and its already-consumed approval can never run it again.
            try:
                self.binding_verifier(self.database_path, attempt_id=attempt_id)
            except Exception as error:
                try:
                    finished = dispatch_store.finish_dispatch_attempt(
                        self.database_path, attempt_id=attempt_id, worker_id=worker_id,
                        lease_token=lease["lease_token"], fencing_token=lease["fencing_token"],
                        outcome="Failed", failure_reason="dispatch binding rejected",
                    )
                    status = finished["status"]
                    lease_lost = False
                except ValueError:
                    current = dispatch_store.get_dispatch_attempt(self.database_path, attempt_id=attempt_id)
                    status = current["status"]
                    lease_lost = True
                return {
                    "attempt_id": attempt_id, "runtime": self.runtime.runtime_name, "status": status,
                    "execution_performed": False, "binding_rejected": True, "lease_lost": lease_lost,
                    "error_type": type(error).__name__, "error": str(error)[:200],
                }

        try:
            if getattr(self.runtime, "requires_dispatch_binding", False):
                result = self.runtime.execute(
                    attempt["contract"],
                    fixture_id=fixture_id,
                    execution_context={
                        "attempt_id": attempt_id,
                        "dispatch_id": attempt["dispatch_id"],
                        "worker_id": worker_id,
                        "contract_digest": attempt["contract_digest"],
                        "lease_token": lease["lease_token"],
                        "fencing_token": lease["fencing_token"],
                    },
                )
            else:
                result = self.runtime.execute(attempt["contract"], fixture_id=fixture_id)
            if not isinstance(result, ExecutionResult):
                raise TypeError("runtime adapters must return ExecutionResult")
        except Exception as error:
            try:
                finished = dispatch_store.finish_dispatch_attempt(
                    self.database_path,
                    attempt_id=attempt_id,
                    worker_id=worker_id,
                    lease_token=lease["lease_token"],
                    fencing_token=lease["fencing_token"],
                    outcome="Failed",
                    failure_reason=f"runtime raised {type(error).__name__}",
                )
                status = finished["status"]
                lease_lost = False
            except ValueError:
                current = dispatch_store.get_dispatch_attempt(self.database_path, attempt_id=attempt_id)
                status = current["status"]
                lease_lost = True
            return {
                "attempt_id": attempt_id,
                "runtime": self.runtime.runtime_name,
                "status": status,
                "error_type": type(error).__name__,
                "execution_performed": False,
                "lease_lost": lease_lost,
            }

        outcome = "Succeeded" if result.exit_code == 0 else "Failed"
        failure_reason = None if outcome == "Succeeded" else (
            f"runtime exited with code {result.exit_code}"
        )
        finished = dispatch_store.finish_dispatch_attempt(
            self.database_path,
            attempt_id=attempt_id,
            worker_id=worker_id,
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            outcome=outcome,
            failure_reason=failure_reason,
        )
        return {
            "attempt_id": attempt_id,
            "runtime": self.runtime.runtime_name,
            "status": finished["status"],
            "execution": {
                "exit_code": result.exit_code,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "artifacts": list(result.artifacts),
            },
        }


def runtime_status() -> dict[str, Any]:
    """Describe currently available execution modes without probing or executing."""
    return {
        "fixture_runtime": "available",
        "local_sandbox_runtime": "disabled",
        "local_sandbox_qualification": "not_qualified",
        "aca_sandbox_runtime": "disabled",
        "aca_sandbox_qualification": "not_qualified",
        "execution_performed": False,
        "reason": "G-A/G-B isolation, egress, and independent-attestation gates have not passed in a qualified environment.",
    }
