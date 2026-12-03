from __future__ import annotations

import json

from software_factory import service
from software_factory.db import connect
from software_factory.cli import main
from software_factory.sdd_revision_registry import get_sdd_revision_review_status
from test_sdd_revision_reviewer_identity import (
    _attested_revision, _identity, _request, _setup,
)


def test_review_status_distinguishes_unreviewed_pending_and_legacy_approval(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = _attested_revision(database, item, tmp_path)

    initial = get_sdd_revision_review_status(
        database, revision_id=revision["revision_id"],
    )
    assert initial["review_state"] == "unreviewed"
    assert initial["trusted_review"] is False
    assert initial["actor_identity_kind"] == "externally_attested"

    approval = _request(database, item, revision)
    pending = get_sdd_revision_review_status(
        database, revision_id=revision["revision_id"],
    )
    assert pending["review_state"] == "pending"
    assert pending["approval_history"][0]["status"] == "Pending"

    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    legacy = get_sdd_revision_review_status(
        database, revision_id=revision["revision_id"],
    )
    assert legacy["review_state"] == "approved_untrusted"
    assert legacy["trusted_review"] is False
    assert legacy["reviewer_identity_kind"] == "caller_asserted"
    assert legacy["author_subject_id"] == "author-1"

    with connect(database) as connection:
        before = (
            connection.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0],
        )
    assert main([
        "--db", str(database), "sdd", "review-status",
        "--revision-id", revision["revision_id"],
    ]) == 0
    rendered = json.loads(capsys.readouterr().out)
    assert rendered["review_state"] == "approved_untrusted"
    assert rendered["read_only"] is True
    assert rendered["execution_performed"] is False
    with connect(database) as connection:
        after = (
            connection.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0],
        )
    assert after == before


def test_review_status_reports_independent_attested_reviewer(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = _attested_revision(database, item, tmp_path)
    approval = _request(database, item, revision)
    reviewer_gate, reviewer_assertion = _identity(
        tmp_path, name="status-reviewer", subject="reviewer-1", role="reviewer",
    )

    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
        reviewer_id="reviewer-1",
        reviewer_attestation=reviewer_assertion,
        reviewer_gate=reviewer_gate,
    )
    status = get_sdd_revision_review_status(
        database, revision_id=revision["revision_id"],
    )
    assert status["review_state"] == "trusted_reviewed"
    assert status["trusted_review"] is True
    assert status["reviewer_identity_kind"] == "externally_attested"
    assert status["reviewer_subject_id"] == "reviewer-1"
    assert status["approval_history"][0]["trusted_review"] is True
    assert status["read_only"] is True



def test_review_status_reports_expired_pending_without_mutating_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = _attested_revision(database, item, tmp_path)
    approval = _request(database, item, revision)

    with connect(database) as connection:
        connection.execute(
            "UPDATE approvals SET expires_at = ? WHERE approval_id = ?",
            ("2000-01-01T00:00:00+00:00", approval["approval_id"]),
        )
        before_events = connection.execute(
            "SELECT COUNT(*) FROM events"
        ).fetchone()[0]

    status = get_sdd_revision_review_status(
        database, revision_id=revision["revision_id"],
    )
    assert status["review_state"] == "expired"
    assert status["approval_history"][0]["status"] == "Pending"
    assert status["approval_history"][0]["effective_status"] == "Expired"

    with connect(database) as connection:
        stored = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
        after_events = connection.execute(
            "SELECT COUNT(*) FROM events"
        ).fetchone()[0]
    assert stored["status"] == "Pending"
    assert after_events == before_events
