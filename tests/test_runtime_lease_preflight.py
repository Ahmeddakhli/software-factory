import pytest

from software_factory.runtime import ExecutionResult, RuntimeSupervisor


class QualifiedRecordingRuntime:
    runtime_name = "test-qualified"

    def __init__(self):
        self.executed = False

    def assert_qualified(self):
        return None

    def execute(self, contract, *, fixture_id=None):
        self.executed = True
        return ExecutionResult(exit_code=0)


def test_invalid_lease_is_rejected_before_runtime_execution(monkeypatch):
    runtime = QualifiedRecordingRuntime()
    supervisor = RuntimeSupervisor(":memory:", runtime)

    def reject_lease(*args, **kwargs):
        raise ValueError("stale fencing token")

    monkeypatch.setattr(
        "software_factory.runtime.assert_active_dispatch_lease",
        reject_lease,
    )
    monkeypatch.setattr(
        "software_factory.runtime.dispatch_store.get_dispatch_attempt",
        lambda *args, **kwargs: pytest.fail("attempt lookup must follow lease validation"),
    )

    with pytest.raises(ValueError, match="stale fencing token"):
        supervisor.run_claimed_attempt(
            attempt_id="attempt-1",
            worker_id="worker-1",
            lease={
                "attempt_id": "attempt-1",
                "worker_id": "worker-1",
                "lease_token": "forged-or-stale",
                "fencing_token": 7,
            },
        )

    assert runtime.executed is False
