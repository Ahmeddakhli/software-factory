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
    """Placeholder adapter. It is intentionally unavailable until G-A is proven."""

    runtime_name = "local-sandbox"

    def assert_qualified(self) -> None:
        raise RuntimeNotQualified(
            "LocalSandboxRuntime is disabled: the Local Sandbox Proof Suite (G-A) "
            "has not qualified filesystem, process, resource, and network isolation."
        )

    def execute(
        self,
        contract: dict[str, Any],
        *,
        fixture_id: str | None = None,
    ) -> ExecutionResult:
        self.assert_qualified()
        raise RuntimeNotQualified("unreachable: local sandbox is not qualified")


class RuntimeSupervisor:
    """Supervises one claimed attempt with a qualified runtime adapter."""

    def __init__(self, database_path: str | Path, runtime: RuntimeAdapter):
        self.database_path = database_path
        self.runtime = runtime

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

        try:
            result = self.runtime.execute(attempt["contract"], fixture_id=fixture_id)
            if not isinstance(result, ExecutionResult):
                raise TypeError("runtime adapters must return ExecutionResult")
        except Exception as error:
            finished = dispatch_store.finish_dispatch_attempt(
                self.database_path,
                attempt_id=attempt_id,
                worker_id=worker_id,
                lease_token=lease["lease_token"],
                fencing_token=lease["fencing_token"],
                outcome="Failed",
                failure_reason=f"runtime raised {type(error).__name__}",
            )
            return {
                "attempt_id": attempt_id,
                "runtime": self.runtime.runtime_name,
                "status": finished["status"],
                "error_type": type(error).__name__,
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
