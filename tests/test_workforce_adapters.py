import hashlib

import pytest

from software_factory.workforce import ExecutorCandidate
from software_factory.workforce_adapters import (
    WorkforceAdapterError,
    WorkforceAdapterRegistry,
)


def candidate(executor_id, kind):
    return ExecutorCandidate(
        executor_id=executor_id,
        executor_kind=kind,
        roles=("developer",),
        capabilities=("code_change",),
        qualification_digest=hashlib.sha256(executor_id.encode()).hexdigest(),
    )


class Agent:
    def __init__(self, executor_id="agent-a"):
        self.candidate = candidate(executor_id, "agent")

    def prepare_invocation(self, delegation, context, route):
        raise AssertionError("registry must never invoke Agent adapters")


class Worker:
    def __init__(self, executor_id="worker-a"):
        self.candidate = candidate(executor_id, "worker")

    def prepare_dispatch(self, plan_record, delegation, request):
        raise AssertionError("registry must never invoke Worker adapters")


class Tool:
    def __init__(self, executor_id="tool-a"):
        self.candidate = candidate(executor_id, "tool")

    def prepare_capability_request(self, delegation, operation, resource):
        raise AssertionError("registry must never invoke Tool adapters")


def test_registry_accepts_all_hybrid_adapter_kinds_without_invoking_them():
    registry = WorkforceAdapterRegistry()
    registry.register(Worker())
    registry.register(Tool())
    registry.register(Agent())

    assert len(registry) == 3
    assert [item.executor_id for item in registry.candidates()] == [
        "agent-a", "tool-a", "worker-a"
    ]
    assert {item["executor_kind"] for item in registry.describe()} == {
        "agent", "worker", "tool"
    }
    assert all(item["invocation_enabled"] is False for item in registry.describe())


def test_registry_resolves_adapter_with_expected_kind():
    registry = WorkforceAdapterRegistry()
    worker = Worker()
    registry.register(worker)

    assert registry.resolve("worker-a", expected_kind="worker") is worker

    with pytest.raises(WorkforceAdapterError, match="not agent"):
        registry.resolve("worker-a", expected_kind="agent")


def test_registry_rejects_duplicate_executor_identity():
    registry = WorkforceAdapterRegistry()
    registry.register(Agent())

    with pytest.raises(WorkforceAdapterError, match="already registered"):
        registry.register(Agent())


def test_registry_rejects_adapter_missing_kind_specific_contract():
    class IncompleteWorker:
        candidate = candidate("incomplete", "worker")

    registry = WorkforceAdapterRegistry()
    with pytest.raises(WorkforceAdapterError, match="prepare_dispatch"):
        registry.register(IncompleteWorker())


def test_registry_rejects_non_candidate_metadata():
    class Invalid:
        candidate = {"executor_id": "fake", "executor_kind": "worker"}

    with pytest.raises(WorkforceAdapterError, match="ExecutorCandidate"):
        WorkforceAdapterRegistry().register(Invalid())


def test_registry_does_not_allow_unknown_executor_lookup():
    with pytest.raises(WorkforceAdapterError, match="unknown"):
        WorkforceAdapterRegistry().resolve("missing")
