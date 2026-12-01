from datetime import datetime, timedelta, timezone
import sqlite3
import uuid

import pytest

from software_factory import dispatch_store, service
from software_factory.db import session
from software_factory.runtime import ExecutionResult, FixtureRuntime, RuntimeSupervisor
from software_factory.cli import main
from software_factory import verification as verification_module
from software_factory.verification import (
    record_fixture_verification,
    list_verifications,
    verification_gate,
    verifier_status,
    TrustedVerificationAdapter,
    VerificationNotQualified,
)


def make_succeeded_attempt(database):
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
        title="Verification engine test",
        description="Exercise evidence recording with fixtures",
        acceptance_criteria=[
            "The route list is displayed",
            "The passenger can select a trip",
        ],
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
    result = RuntimeSupervisor(
        str(database),
        FixtureRuntime({"pass": ExecutionResult(exit_code=0, stdout="fixture only")}),
    ).run_attempt(
        attempt_id=attempt_id,
        worker_id="implementer-01",
        fixture_id="pass",
    )
    assert result["status"] == "Succeeded"
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InProgress",
        expected_version=4,
    )
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="Verifying",
        expected_version=5,
    )
    return item, attempt


def passing_results():
    return [
        {
            "criterion_index": 0,
            "status": "Passed",
            "summary": "Fixture says route list is visible",
        },
        {
            "criterion_index": 1,
            "status": "Passed",
            "summary": "Fixture says trip selection works",
        },
    ]


def test_fixture_verification_records_each_acceptance_criterion_and_digests(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)

    run = record_fixture_verification(
        database,
        attempt_id=attempt["attempt_id"],
        results=passing_results(),
    )

    assert run["work_item_id"] == item["work_item_id"]
    assert run["attempt_id"] == attempt["attempt_id"]
    assert run["contract_digest"] == attempt["contract_digest"]
    assert run["verifier_kind"] == "fixture"
    assert run["trusted"] == 0
    assert run["result_status"] == "Passed"
    assert [check["criterion_text"] for check in run["checks"]] == [
        "The route list is displayed",
        "The passenger can select a trip",
    ]
    assert all(check["evidence_type"] == "fixture" for check in run["checks"])
    assert all(len(check["evidence_digest"]) == 64 for check in run["checks"])


def test_fixture_verification_does_not_open_trusted_delivery_gate(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    record_fixture_verification(
        database,
        attempt_id=attempt["attempt_id"],
        results=passing_results(),
    )

    gate = verification_gate(database, work_item_id=item["work_item_id"])
    assert gate["trusted_passed_for_current_phase"] is False
    assert gate["ready_for_independent_review"] is False
    assert gate["delivery_eligible"] is False
    assert gate["delivery_gate"] == "not_implemented"
    assert gate["fixture_results_count_as_trusted"] is False


def test_verification_requires_succeeded_attempt(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    with session(database) as connection:
        connection.execute(
            "UPDATE dispatch_attempts SET status = 'Failed' WHERE attempt_id = ?",
            (attempt["attempt_id"],),
        )
    with pytest.raises(ValueError, match="Succeeded dispatch attempt"):
        record_fixture_verification(
            database,
            attempt_id=attempt["attempt_id"],
            results=passing_results(),
        )


def test_verification_requires_work_item_in_verifying_state(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InProgress",
        expected_version=6,
    )
    with pytest.raises(ValueError, match="must be Verifying"):
        record_fixture_verification(
            database,
            attempt_id=attempt["attempt_id"],
            results=passing_results(),
        )


@pytest.mark.parametrize(
    "results, message",
    [
        ([], "non-empty list"),
        ([{"criterion_index": 0, "status": "Passed", "summary": "only one"}], "exactly one result"),
        ([
            {"criterion_index": 0, "status": "Passed", "summary": "first"},
            {"criterion_index": 0, "status": "Passed", "summary": "duplicate"},
        ], "duplicate criterion_index"),
        ([
            {"criterion_index": 0, "status": "Passed", "summary": "first"},
            {"criterion_index": 1, "status": "Unknown", "summary": "second"},
        ], "check status"),
        ([
            {"criterion_index": 0, "status": "Passed", "summary": "first", "trusted": True},
            {"criterion_index": 1, "status": "Passed", "summary": "second"},
        ], "only criterion_index"),
    ],
)
def test_invalid_fixture_verification_results_are_rejected(tmp_path, results, message):
    database = tmp_path / "factory.sqlite3"
    _, attempt = make_succeeded_attempt(database)
    with pytest.raises(ValueError, match=message):
        record_fixture_verification(
            database,
            attempt_id=attempt["attempt_id"],
            results=results,
        )
    assert list_verifications(database, work_item_id=attempt["work_item_id"]) == []


def test_failed_and_not_run_checks_produce_non_passing_status(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, attempt = make_succeeded_attempt(database)
    failed = [
        {"criterion_index": 0, "status": "Failed", "summary": "Fixture reports mismatch"},
        {"criterion_index": 1, "status": "Passed", "summary": "Fixture reports success"},
    ]
    incomplete = [
        {"criterion_index": 0, "status": "NotRun", "summary": "No fixture was supplied"},
        {"criterion_index": 1, "status": "Passed", "summary": "Fixture reports success"},
    ]

    first = record_fixture_verification(database, attempt_id=attempt["attempt_id"], results=failed)
    second = record_fixture_verification(database, attempt_id=attempt["attempt_id"], results=incomplete)

    assert first["result_status"] == "Failed"
    assert second["result_status"] == "Incomplete"


def test_verification_runs_and_evidence_are_append_only(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, attempt = make_succeeded_attempt(database)
    run = record_fixture_verification(
        database,
        attempt_id=attempt["attempt_id"],
        results=passing_results(),
    )

    with session(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE verification_runs SET result_status = 'Failed' WHERE verification_id = ?",
                (run["verification_id"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "DELETE FROM verification_checks WHERE verification_id = ?",
                (run["verification_id"],),
            )


def test_trusted_verifier_is_disabled_and_fails_closed():
    adapter = TrustedVerificationAdapter()
    with pytest.raises(VerificationNotQualified, match="protected evidence channel"):
        adapter.verify()
    status = verifier_status()
    assert status["trusted_verifier"] == "disabled"
    assert status["qualification"] == "not_qualified"
    assert status["project_code_executed"] is False



def test_verify_fixture_cli_records_untrusted_evidence(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    _, attempt = make_succeeded_attempt(database)
    results_file = tmp_path / "fixture-results.json"
    import json
    results_file.write_text(json.dumps(passing_results()), encoding="utf-8")

    assert main([
        "--db", str(database), "verify", "fixture",
        "--attempt-id", attempt["attempt_id"],
        "--file", str(results_file),
    ]) == 0

    import json as json_module
    report = json_module.loads(capsys.readouterr().out)
    assert report["result_status"] == "Passed"
    assert report["trusted"] == 0
    assert report["verifier_kind"] == "fixture"


def test_verify_status_cli_exposes_disabled_trusted_verifier(capsys):
    assert main(["verify", "status"]) == 0
    import json
    status = json.loads(capsys.readouterr().out)
    assert status["trusted_verifier"] == "disabled"
    assert status["project_code_executed"] is False



def test_verification_and_evidence_roll_back_when_event_append_fails(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated verification event failure")

    monkeypatch.setattr(verification_module, "_append_event", fail_event)
    with pytest.raises(RuntimeError, match="simulated verification event failure"):
        record_fixture_verification(
            database,
            attempt_id=attempt["attempt_id"],
            results=passing_results(),
        )

    assert list_verifications(database, work_item_id=item["work_item_id"]) == []


def test_trusted_verification_gate_requires_current_version_and_successful_attempt(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)

    with session(database) as connection:
        connection.execute(
            """
            INSERT INTO verification_runs(
                verification_id, work_item_id, attempt_id, work_item_version,
                contract_digest, verifier_kind, trusted, result_status, created_at
            ) VALUES (?, ?, ?, 6, ?, 'trusted', 1, 'Passed', '2026-12-01T00:00:00+00:00')
            """,
            (
                str(uuid.uuid4()), item["work_item_id"], attempt["attempt_id"],
                attempt["contract_digest"],
            ),
        )

    gate = verification_gate(database, work_item_id=item["work_item_id"])
    assert gate["trusted_passed_for_current_phase"] is True
    assert gate["ready_for_independent_review"] is False
    assert gate["delivery_eligible"] is False

    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InReview",
        expected_version=6,
    )
    review_gate = verification_gate(database, work_item_id=item["work_item_id"])
    assert review_gate["trusted_passed_for_current_phase"] is True
    assert review_gate["ready_for_independent_review"] is True

    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InProgress",
        expected_version=7,
    )
    stale_gate = verification_gate(database, work_item_id=item["work_item_id"])
    assert stale_gate["trusted_passed_for_current_phase"] is False
    assert stale_gate["ready_for_independent_review"] is False
    assert stale_gate["delivery_eligible"] is False
