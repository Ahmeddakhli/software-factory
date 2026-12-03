from datetime import datetime, timedelta, timezone
import sqlite3
import uuid

import pytest

from software_factory import dispatch_store, service
from software_factory.db import session
from software_factory.runtime import ExecutionResult, FixtureRuntime, RuntimeSupervisor
from software_factory.cli import main
from software_factory import verification as verification_module
from software_factory import review as review_module
from software_factory.review import (
    record_fixture_review,
    list_reviews,
    review_gate,
    reviewer_status,
    TrustedReadOnlyReviewAdapter,
)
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



def add_trusted_verification_and_enter_review(database, item, attempt):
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
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InReview",
        expected_version=6,
    )


def test_fixture_review_requires_trusted_verification_and_distinct_reviewer(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)

    review = record_fixture_review(
        database,
        attempt_id=attempt["attempt_id"],
        reviewer_id="reviewer-01",
        patch_digest="c" * 64,
        summary="Fixture-only independent review",
        findings=[],
    )

    assert review["work_item_id"] == item["work_item_id"]
    assert review["worker_id"] == "implementer-01"
    assert review["reviewer_id"] == "reviewer-01"
    assert review["reviewer_kind"] == "fixture"
    assert review["trusted"] == 0
    assert review["result_status"] == "Accepted"
    assert review["findings"] == []
    assert review_gate(database, work_item_id=item["work_item_id"])["delivery_eligible"] is False


def test_fixture_review_derives_outcome_from_findings(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)

    review = record_fixture_review(
        database,
        attempt_id=attempt["attempt_id"],
        reviewer_id="reviewer-02",
        patch_digest="d" * 64,
        summary="Potential regression found",
        findings=[{
            "severity": "warning",
            "category": "correctness",
            "path": "src/routes.py",
            "line_start": 10,
            "line_end": 12,
            "title": "Missing empty-state handling",
            "description": "Fixture review reports the empty route list case.",
        }],
    )
    assert review["result_status"] == "ChangesRequested"
    assert review["findings"][0]["path"] == "src/routes.py"


def test_blocker_finding_makes_fixture_review_blocked(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)

    review = record_fixture_review(
        database,
        attempt_id=attempt["attempt_id"],
        reviewer_id="reviewer-03",
        patch_digest="e" * 64,
        summary="Blocking issue",
        findings=[{
            "severity": "blocker",
            "category": "security",
            "path": "src/auth.py",
            "line_start": 1,
            "line_end": 2,
            "title": "Authorization bypass",
            "description": "Fixture-only blocker.",
        }],
    )
    assert review["result_status"] == "Blocked"


def test_fixture_review_rejects_worker_as_reviewer(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)

    with pytest.raises(ValueError, match="independent from the Worker"):
        record_fixture_review(
            database,
            attempt_id=attempt["attempt_id"],
            reviewer_id="implementer-01",
            patch_digest="f" * 64,
            summary="Self review",
            findings=[],
        )


def test_fixture_review_requires_trusted_verification(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InReview",
        expected_version=6,
    )

    with pytest.raises(ValueError, match="trusted passing verification"):
        record_fixture_review(
            database,
            attempt_id=attempt["attempt_id"],
            reviewer_id="reviewer-04",
            patch_digest="a" * 64,
            summary="No trusted verification exists",
            findings=[],
        )


@pytest.mark.parametrize("path", ["/etc/passwd", "../secrets.env", "src/../auth.py", "src//auth.py", "src\\auth.py"])
def test_fixture_review_rejects_unsafe_finding_paths(tmp_path, path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)

    with pytest.raises(ValueError, match="safe relative POSIX path|absolute or traverse"):
        record_fixture_review(
            database,
            attempt_id=attempt["attempt_id"],
            reviewer_id="reviewer-05",
            patch_digest="b" * 64,
            summary="Unsafe path fixture",
            findings=[{
                "severity": "warning",
                "category": "correctness",
                "path": path,
                "line_start": None,
                "line_end": None,
                "title": "Unsafe path",
                "description": "Must be rejected.",
            }],
        )


def test_fixture_review_requires_inreview_state_and_current_verification(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InProgress",
        expected_version=7,
    )

    with pytest.raises(ValueError, match="must be InReview"):
        record_fixture_review(
            database,
            attempt_id=attempt["attempt_id"],
            reviewer_id="reviewer-06",
            patch_digest="c" * 64,
            summary="Stale review",
            findings=[],
        )


def test_review_records_are_append_only(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)
    review = record_fixture_review(
        database,
        attempt_id=attempt["attempt_id"],
        reviewer_id="reviewer-07",
        patch_digest="d" * 64,
        summary="Append-only test",
        findings=[{
            "severity": "info",
            "category": "style",
            "path": "src/example.py",
            "line_start": 1,
            "line_end": 1,
            "title": "Informational note",
            "description": "Fixture evidence for append-only deletion test.",
        }],
    )

    with session(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE review_runs SET result_status = 'Blocked' WHERE review_id = ?",
                (review["review_id"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "DELETE FROM review_findings WHERE review_id = ?",
                (review["review_id"],),
            )


def test_trusted_readonly_reviewer_is_disabled_and_fails_closed():
    adapter = TrustedReadOnlyReviewAdapter()
    with pytest.raises(VerificationNotQualified, match="read-only project access"):
        adapter.review()
    status = reviewer_status()
    assert status["trusted_readonly_reviewer"] == "disabled"
    assert status["project_files_modified"] is False



def test_review_fixture_cli_records_untrusted_review(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)
    review_file = tmp_path / "review.json"
    import json
    review_file.write_text(
        json.dumps({"summary": "Fixture-only review", "findings": []}),
        encoding="utf-8",
    )

    assert main([
        "--db", str(database), "review", "fixture",
        "--attempt-id", attempt["attempt_id"],
        "--reviewer-id", "reviewer-cli",
        "--patch-digest", "e" * 64,
        "--file", str(review_file),
    ]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["reviewer_kind"] == "fixture"
    assert report["trusted"] == 0
    assert report["result_status"] == "Accepted"


def test_review_fixture_cli_rejects_extra_payload_fields(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    review_file = tmp_path / "review.json"
    review_file.write_text(
        '{"summary":"bad","findings":[],"trusted":true}',
        encoding="utf-8",
    )
    assert main([
        "--db", str(database), "review", "fixture",
        "--attempt-id", "attempt",
        "--reviewer-id", "reviewer",
        "--patch-digest", "a" * 64,
        "--file", str(review_file),
    ]) == 2
    assert "only summary and findings" in capsys.readouterr().err


def test_review_record_and_findings_roll_back_when_event_append_fails(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated review event failure")

    monkeypatch.setattr(review_module, "_append_event", fail_event)
    with pytest.raises(RuntimeError, match="simulated review event failure"):
        record_fixture_review(
            database,
            attempt_id=attempt["attempt_id"],
            reviewer_id="reviewer-rollback",
            patch_digest="f" * 64,
            summary="Rollback review",
            findings=[{
                "severity": "warning",
                "category": "quality",
                "path": "src/app.py",
                "line_start": 2,
                "line_end": 2,
                "title": "Fixture warning",
                "description": "Must roll back with event.",
            }],
        )
    assert list_reviews(database, work_item_id=item["work_item_id"]) == []


def test_review_gate_requires_trusted_review_and_successful_underlying_attempt(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)
    add_trusted_verification_and_enter_review(database, item, attempt)

    with session(database) as connection:
        connection.execute(
            """
            INSERT INTO review_runs(
                review_id, work_item_id, attempt_id, verification_id,
                work_item_version, contract_digest, patch_digest,
                worker_id, reviewer_id, reviewer_kind, trusted,
                result_status, summary, created_at
            )
            SELECT ?, ?, ?, verification_id, 7, ?, ?, 'implementer-01',
                   'trusted-reviewer', 'trusted', 1, 'Accepted',
                   'Trusted review fixture', '2026-12-01T00:00:01+00:00'
            FROM verification_runs WHERE work_item_id = ? AND trusted = 1
            """,
            (
                str(uuid.uuid4()), item["work_item_id"], attempt["attempt_id"],
                attempt["contract_digest"], "9" * 64, item["work_item_id"],
            ),
        )

    gate = review_gate(database, work_item_id=item["work_item_id"])
    assert gate["trusted_review_passed_for_current_version"] is True
    assert gate["delivery_eligible"] is False

    with session(database) as connection:
        connection.execute(
            "UPDATE dispatch_attempts SET status = 'Failed' WHERE attempt_id = ?",
            (attempt["attempt_id"],),
        )
    blocked = review_gate(database, work_item_id=item["work_item_id"])
    assert blocked["trusted_review_passed_for_current_version"] is False


def test_end_to_end_fixture_pipeline_cannot_cross_trusted_review_or_delivery_boundary(tmp_path):
    """A green fixture run must stop before trusted review and delivery."""
    database = tmp_path / "factory.sqlite3"
    item, attempt = make_succeeded_attempt(database)

    verification = record_fixture_verification(
        database,
        attempt_id=attempt["attempt_id"],
        results=passing_results(),
    )
    assert verification["result_status"] == "Passed"
    assert verification["trusted"] == 0
    assert verification_gate(
        database, work_item_id=item["work_item_id"]
    )["delivery_eligible"] is False

    # Move the lifecycle forward deliberately: state alone must not elevate fixture evidence.
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InReview",
        expected_version=6,
    )
    with pytest.raises(ValueError, match="trusted passing verification"):
        record_fixture_review(
            database,
            attempt_id=attempt["attempt_id"],
            reviewer_id="fixture-reviewer",
            patch_digest="c" * 64,
            summary="Attempt to review fixture-only evidence",
            findings=[],
        )

    assert list_reviews(database, work_item_id=item["work_item_id"]) == []
    assert review_gate(
        database, work_item_id=item["work_item_id"]
    )["delivery_eligible"] is False
    with session(database) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM delivery_packages WHERE work_item_id = ?",
            (item["work_item_id"],),
        ).fetchone()[0] == 0
    assert reviewer_status()["trusted_readonly_reviewer"] == "disabled"
