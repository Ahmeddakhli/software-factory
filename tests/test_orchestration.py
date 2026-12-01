import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest

from software_factory import dispatch_store, service
from software_factory.cli import main
from software_factory.coordinator import Coordinator, coordinator_status
from software_factory.runtime import (
    ExecutionResult,
    FixtureRuntime,
    LocalSandboxRuntime,
    RuntimeNotQualified,
)


def create_attempt(database, *, worker_id="implementer-01"):
    service.initialize(database)
    if not service.list_projects(database):
        service.register_project(
            database,
            project_id="transitx",
            name="TransitX",
            repository="Ahmeddakhli/TransitX",
        )
    item = service.create_work_item(
        database,
        project_id="transitx",
        title="Coordinator queue test",
        description="Queue processing must claim only one attempt per worker",
        acceptance_criteria=["The selected attempt is completed"],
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
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest=task_digest,
        scope={
            "project_id": "transitx",
            "work_item_id": item["work_item_id"],
            "dispatch_id": dispatch_id,
            "attempt_id": attempt_id,
            "policy_digest": policy_digest,
        },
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
        "worker_id": worker_id,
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
    return dispatch_store.create_dispatch_attempt(database, contract)


def test_claim_next_dispatch_attempt_is_ordered_and_worker_exclusive(tmp_path):
    database = tmp_path / "factory.sqlite3"
    first = create_attempt(database)
    second = create_attempt(database)

    first_lease = dispatch_store.claim_next_dispatch_attempt(
        database, worker_id="implementer-01"
    )
    assert first_lease["attempt_id"] == min(
        [first, second], key=lambda item: (item["created_at"], item["attempt_id"])
    )["attempt_id"]

    busy = dispatch_store.claim_next_dispatch_attempt(
        database, worker_id="implementer-01"
    )
    assert busy["status"] == "Busy"
    assert busy["active_attempt_id"] == first_lease["attempt_id"]

    other = second["attempt_id"] if first_lease["attempt_id"] == first["attempt_id"] else first["attempt_id"]
    with pytest.raises(ValueError, match="worker already has a running attempt"):
        dispatch_store.claim_dispatch_attempt(
            database, attempt_id=other, worker_id="implementer-01"
        )

    dispatch_store.finish_dispatch_attempt(
        database,
        attempt_id=first_lease["attempt_id"],
        worker_id="implementer-01",
        lease_token=first_lease["lease_token"],
        fencing_token=first_lease["fencing_token"],
        outcome="Succeeded",
    )
    next_lease = dispatch_store.claim_next_dispatch_attempt(
        database, worker_id="implementer-01"
    )
    assert next_lease["attempt_id"] == other
    assert next_lease["status"] == "Running"


def test_claim_next_reclaims_expired_worker_lease_and_fences_old_token(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    attempt = create_attempt(database)
    base = datetime.now(timezone.utc)
    monkeypatch.setattr(dispatch_store, "_now", lambda: base.isoformat())
    first = dispatch_store.claim_next_dispatch_attempt(
        database, worker_id="implementer-01", lease_seconds=10
    )

    monkeypatch.setattr(
        dispatch_store,
        "_now",
        lambda: (base + timedelta(seconds=11)).isoformat(),
    )
    second = dispatch_store.claim_next_dispatch_attempt(
        database, worker_id="implementer-01", lease_seconds=30
    )

    assert second["attempt_id"] == attempt["attempt_id"]
    assert second["fencing_token"] == first["fencing_token"] + 1
    with pytest.raises(ValueError, match="lease token mismatch|stale fencing token"):
        dispatch_store.finish_dispatch_attempt(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=first["lease_token"],
            fencing_token=first["fencing_token"],
            outcome="Succeeded",
        )


def test_concurrent_claim_next_calls_only_return_one_active_worker_lease(tmp_path):
    database = tmp_path / "factory.sqlite3"
    create_attempt(database)
    create_attempt(database)
    start = Barrier(2)

    def claim():
        start.wait(timeout=5)
        return dispatch_store.claim_next_dispatch_attempt(
            database, worker_id="implementer-01"
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: claim(), range(2)))

    claimed = [result for result in results if result.get("claimed") is True]
    busy = [result for result in results if result.get("status") == "Busy"]
    assert len(claimed) == 1
    assert len(busy) == 1


def test_global_worker_concurrency_limit_blocks_other_worker_claims(tmp_path):
    database = tmp_path / "factory.sqlite3"
    first = create_attempt(database, worker_id="implementer-01")
    second = create_attempt(database, worker_id="reviewer-02")

    first_lease = dispatch_store.claim_next_dispatch_attempt(
        database, worker_id="implementer-01"
    )
    assert first_lease["attempt_id"] == first["attempt_id"]

    blocked = dispatch_store.claim_next_dispatch_attempt(
        database, worker_id="reviewer-02"
    )
    assert blocked["status"] == "Busy"
    assert blocked["claimed"] is False
    assert blocked["active_attempt_id"] == first["attempt_id"]
    assert blocked["active_worker_id"] == "implementer-01"
    assert blocked["reason"] == "global_worker_concurrency_limit"

    with pytest.raises(ValueError, match="global worker concurrency limit"):
        dispatch_store.claim_dispatch_attempt(
            database,
            attempt_id=second["attempt_id"],
            worker_id="reviewer-02",
        )


def test_coordinator_runs_one_fixture_attempt_and_then_reports_idle(tmp_path):
    database = tmp_path / "factory.sqlite3"
    attempt = create_attempt(database)
    coordinator = Coordinator(
        database,
        FixtureRuntime({"unit-tests": ExecutionResult(exit_code=0, stdout="261 passed")}),
    )

    result = coordinator.run_next(
        worker_id="implementer-01",
        fixture_id="unit-tests",
    )
    idle = coordinator.run_next(
        worker_id="implementer-01",
        fixture_id="unit-tests",
    )

    assert result["attempt_id"] == attempt["attempt_id"]
    assert result["status"] == "Succeeded"
    assert result["execution"]["stdout"] == "261 passed"
    assert idle["status"] == "Idle"
    assert idle["claimed"] is False


def test_coordinator_refuses_unqualified_runtime_before_claiming(tmp_path):
    database = tmp_path / "factory.sqlite3"
    attempt = create_attempt(database)
    coordinator = Coordinator(database, LocalSandboxRuntime())

    with pytest.raises(RuntimeNotQualified, match="G-A"):
        coordinator.run_next(worker_id="implementer-01")

    stored = dispatch_store.get_dispatch_attempt(database, attempt_id=attempt["attempt_id"])
    assert stored["status"] == "Created"
    assert stored["fencing_token"] == 0


def test_coordinator_status_documents_fixture_only_single_worker_mode():
    status = coordinator_status()
    assert status["coordinator"] == "available"
    assert status["active_attempts_per_worker"] == 1
    assert status["parallel_workers_spawned_automatically"] is False
    assert status["global_worker_concurrency_limit"] == 1
    assert status["global_active_attempts"] == 1
    assert status["real_worker_execution"] == "disabled"


def test_coordinator_cli_runs_next_fixture_from_file(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    attempt = create_attempt(database)
    fixture_file = tmp_path / "fixtures.json"
    fixture_file.write_text(
        json.dumps({
            "unit-tests": {
                "exit_code": 0,
                "stdout": "fixture checks passed",
                "stderr": "",
                "artifacts": [],
            }
        }),
        encoding="utf-8",
    )

    result = main([
        "--db", str(database),
        "coordinator", "run-next",
        "--worker-id", "implementer-01",
        "--fixture-id", "unit-tests",
        "--fixtures-file", str(fixture_file),
    ])
    output = json.loads(capsys.readouterr().out)

    assert result == 0
    assert output["attempt_id"] == attempt["attempt_id"]
    assert output["status"] == "Succeeded"


def test_coordinator_cli_status_reports_one_attempt_per_worker(capsys):
    assert main(["coordinator", "status"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["active_attempts_per_worker"] == 1
    assert output["real_worker_execution"] == "disabled"
