from datetime import datetime, timedelta, timezone
import uuid

import pytest

from software_factory import dispatch_store, lease_validation, service
from software_factory.runtime import (
    ExecutionResult,
    FixtureRuntime,
    LocalSandboxRuntime,
    RuntimeNotQualified,
    RuntimeSupervisor,
    runtime_status,
)


def make_attempt(database):
    service.initialize(database)
    service.register_project(
        database,
        project_id="transitx",
        name="TransitX",
        repository="Ahmeddakhli/TransitX",
    )
    item = service.create_work_item(
        database,
        project_id="transitx",
        title="Fixture supervisor test",
        description="No project code is executed",
        acceptance_criteria=["Fixture result is recorded"],
    )
    for version, target in enumerate(["Clarifying", "Specified", "Planned", "Ready"]):
        service.transition_work_item(
            database,
            work_item_id=item["work_item_id"],
            target_status=target,
            expected_version=version,
        )

    dispatch_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    task_digest = "a" * 64
    policy_digest = "b" * 64
    scope = {
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "policy_digest": policy_digest,
    }
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest=task_digest,
        scope=scope,
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    now = datetime.now(timezone.utc)
    contract = {
        "schema_version": 1,
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "work_item_version": 4,
        "worker_id": "implementer-01",
        "role": "implementer",
        "task_digest": task_digest,
        "policy_digest": policy_digest,
        "approval_ids": [approval["approval_id"]],
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
        "capabilities": {
            "filesystem": {"read_paths": ["src", "tests"], "write_paths": ["src"]},
            "process": {"allowed_argv": [["python", "-m", "pytest"]], "max_processes": 1},
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": {
            "wall_seconds": 600,
            "cpu_seconds": 300,
            "memory_mb": 2048,
            "max_output_bytes": 1048576,
        },
    }
    attempt = dispatch_store.create_dispatch_attempt(database, contract)
    return attempt


def test_fixture_runtime_completes_attempt_without_executing_code(tmp_path):
    database = tmp_path / "factory.sqlite3"
    attempt = make_attempt(database)
    runtime = FixtureRuntime({
        "pytest-pass": ExecutionResult(exit_code=0, stdout="12 passed"),
    })
    supervisor = RuntimeSupervisor(str(database), runtime)

    result = supervisor.run_attempt(
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        fixture_id="pytest-pass",
    )

    assert result["status"] == "Succeeded"
    assert result["execution"]["stdout"] == "12 passed"
    stored = dispatch_store.get_dispatch_attempt(database, attempt_id=attempt["attempt_id"])
    assert stored["status"] == "Succeeded"


def test_fixture_failure_is_recorded(tmp_path):
    database = tmp_path / "factory.sqlite3"
    attempt = make_attempt(database)
    runtime = FixtureRuntime({
        "pytest-fail": ExecutionResult(exit_code=1, stderr="2 tests failed"),
    })
    supervisor = RuntimeSupervisor(str(database), runtime)

    result = supervisor.run_attempt(
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        fixture_id="pytest-fail",
    )

    assert result["status"] == "Failed"
    stored = dispatch_store.get_dispatch_attempt(database, attempt_id=attempt["attempt_id"])
    assert stored["status"] == "Failed"
    assert stored["failure_reason"] == "runtime exited with code 1"


def test_unknown_fixture_fails_attempt_without_running_project_code(tmp_path):
    database = tmp_path / "factory.sqlite3"
    attempt = make_attempt(database)
    supervisor = RuntimeSupervisor(str(database), FixtureRuntime({}))

    result = supervisor.run_attempt(
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        fixture_id="not-registered",
    )

    assert result["status"] == "Failed"
    assert result["error_type"] == "ValueError"
    assert "error" not in result
    assert dispatch_store.get_dispatch_attempt(database, attempt_id=attempt["attempt_id"])["status"] == "Failed"


def test_local_sandbox_runtime_refuses_before_claiming_attempt(tmp_path):
    database = tmp_path / "factory.sqlite3"
    attempt = make_attempt(database)
    supervisor = RuntimeSupervisor(str(database), LocalSandboxRuntime())

    with pytest.raises(RuntimeNotQualified, match="G-A"):
        supervisor.run_attempt(
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
        )

    stored = dispatch_store.get_dispatch_attempt(database, attempt_id=attempt["attempt_id"])
    assert stored["status"] == "Created"
    assert stored["fencing_token"] == 0


def test_fixture_runtime_requires_registered_fixture():
    runtime = FixtureRuntime({})
    with pytest.raises(ValueError, match="unknown fixture"):
        runtime.execute({}, fixture_id="missing")


def test_runtime_status_reports_local_sandbox_disabled():
    status = runtime_status()

    assert status["fixture_runtime"] == "available"
    assert status["local_sandbox_runtime"] == "disabled"
    assert status["local_sandbox_qualification"] == "not_qualified"
    assert status["execution_performed"] is False



class RecordingRuntime:
    runtime_name = "recording-test"

    def __init__(self):
        self.calls = 0

    def assert_qualified(self):
        return None

    def execute(self, contract, *, fixture_id=None):
        self.calls += 1
        return ExecutionResult(exit_code=0)


def _claim_for_direct_supervisor_call(database, attempt):
    return dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_seconds=30,
    )


def test_direct_supervisor_call_rejects_forged_lease_before_runtime(tmp_path):
    database = tmp_path / "factory.sqlite3"
    attempt = make_attempt(database)
    lease = _claim_for_direct_supervisor_call(database, attempt)
    runtime = RecordingRuntime()
    supervisor = RuntimeSupervisor(str(database), runtime)

    forged = dict(lease, lease_token="not-the-issued-bearer-token")
    with pytest.raises(ValueError, match="lease token mismatch"):
        supervisor.run_claimed_attempt(
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease=forged,
        )

    assert runtime.calls == 0
    assert dispatch_store.get_dispatch_attempt(database, attempt_id=attempt["attempt_id"])["status"] == "Running"


def test_direct_supervisor_call_rejects_wrong_worker_before_runtime(tmp_path):
    database = tmp_path / "factory.sqlite3"
    attempt = make_attempt(database)
    lease = _claim_for_direct_supervisor_call(database, attempt)
    runtime = RecordingRuntime()
    supervisor = RuntimeSupervisor(str(database), runtime)

    with pytest.raises(ValueError, match="lease does not match"):
        supervisor.run_claimed_attempt(
            attempt_id=attempt["attempt_id"],
            worker_id="different-worker",
            lease=lease,
        )

    assert runtime.calls == 0


def test_direct_supervisor_call_rejects_expired_lease_before_runtime(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    attempt = make_attempt(database)
    base = datetime.now(timezone.utc)
    monkeypatch.setattr(dispatch_store, "_now", lambda: base.isoformat())
    lease = _claim_for_direct_supervisor_call(database, attempt)
    monkeypatch.setattr(
        lease_validation,
        "_now",
        lambda: (base + timedelta(seconds=31)).isoformat(),
    )
    runtime = RecordingRuntime()
    supervisor = RuntimeSupervisor(str(database), runtime)

    with pytest.raises(ValueError, match="dispatch lease has expired"):
        supervisor.run_claimed_attempt(
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease=lease,
        )

    assert runtime.calls == 0
