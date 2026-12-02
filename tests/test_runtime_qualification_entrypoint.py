import pytest

from software_factory.runtime import LocalSandboxRuntime, RuntimeNotQualified, RuntimeSupervisor


def test_direct_claimed_attempt_entrypoint_rechecks_runtime_qualification(monkeypatch):
    supervisor = RuntimeSupervisor(":memory:", LocalSandboxRuntime())

    def unexpected_database_access(*args, **kwargs):
        raise AssertionError("database access must not occur before qualification")

    monkeypatch.setattr(
        "software_factory.runtime.dispatch_store.get_dispatch_attempt",
        unexpected_database_access,
    )

    with pytest.raises(RuntimeNotQualified):
        supervisor.run_claimed_attempt(
            attempt_id="attempt-1",
            worker_id="worker-1",
            lease={
                "attempt_id": "attempt-1",
                "worker_id": "worker-1",
                "lease_token": "untrusted-token",
                "fencing_token": 1,
            },
        )
