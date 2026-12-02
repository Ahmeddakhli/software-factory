"""Explicit registry contracts for hybrid Workforce executor adapters.

The registry is metadata-only. It never invokes an Agent, Worker, or Tool.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from software_factory.workforce import ExecutorCandidate


class WorkforceAdapterError(ValueError):
    """Raised when an adapter registration or lookup violates the contract."""


@runtime_checkable
class AgentAdapter(Protocol):
    candidate: ExecutorCandidate

    def prepare_invocation(
        self, delegation: dict[str, Any], context: dict[str, Any], route: dict[str, Any]
    ) -> dict[str, Any]: ...


@runtime_checkable
class WorkerAdapter(Protocol):
    candidate: ExecutorCandidate

    def prepare_dispatch(
        self, plan_record: dict[str, Any], delegation: dict[str, Any], request: dict[str, Any]
    ) -> dict[str, Any]: ...


@runtime_checkable
class ToolAdapter(Protocol):
    candidate: ExecutorCandidate

    def prepare_capability_request(
        self, delegation: dict[str, Any], operation: str, resource: str
    ) -> dict[str, Any]: ...


_REQUIRED_METHODS = {
    "agent": "prepare_invocation",
    "worker": "prepare_dispatch",
    "tool": "prepare_capability_request",
}


class WorkforceAdapterRegistry:
    """Explicit, deterministic registry of replaceable Agent/Worker/Tool adapters."""

    def __init__(self) -> None:
        self._adapters: dict[str, Any] = {}

    def register(self, adapter: Any) -> None:
        candidate = getattr(adapter, "candidate", None)
        if not isinstance(candidate, ExecutorCandidate):
            raise WorkforceAdapterError("adapter must expose an ExecutorCandidate as candidate")
        required_method = _REQUIRED_METHODS[candidate.executor_kind]
        if not callable(getattr(adapter, required_method, None)):
            raise WorkforceAdapterError(
                f"{candidate.executor_kind} adapter must implement {required_method}"
            )
        if candidate.executor_id in self._adapters:
            raise WorkforceAdapterError(f"executor_id is already registered: {candidate.executor_id}")
        self._adapters[candidate.executor_id] = adapter

    def resolve(
        self, executor_id: str, *, expected_kind: str | None = None
    ) -> Any:
        if not isinstance(executor_id, str) or not executor_id.strip():
            raise WorkforceAdapterError("executor_id must be a non-empty string")
        adapter = self._adapters.get(executor_id)
        if adapter is None:
            raise WorkforceAdapterError(f"unknown Workforce executor: {executor_id}")
        if expected_kind is not None and adapter.candidate.executor_kind != expected_kind:
            raise WorkforceAdapterError(
                f"executor {executor_id} is {adapter.candidate.executor_kind}, not {expected_kind}"
            )
        return adapter

    def candidates(self) -> list[ExecutorCandidate]:
        """Return candidate metadata in stable order for Workforce planning."""
        return [
            self._adapters[executor_id].candidate
            for executor_id in sorted(self._adapters)
        ]

    def describe(self) -> list[dict[str, Any]]:
        """Return non-secret adapter metadata; never exposes adapter internals."""
        return [
            {
                "executor_id": candidate.executor_id,
                "executor_kind": candidate.executor_kind,
                "roles": list(candidate.roles),
                "capabilities": list(candidate.capabilities),
                "qualification_digest": candidate.qualification_digest,
                "invocation_enabled": False,
            }
            for candidate in self.candidates()
        ]

    def __len__(self) -> int:
        return len(self._adapters)
