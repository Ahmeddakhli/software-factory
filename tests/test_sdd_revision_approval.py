from __future__ import annotations

import json
import io
import sys
import re
import sqlite3

import pytest

from software_factory import service
from software_factory.db import connect
from software_factory.cli import main
from software_factory.sdd_revision_registry import register_sdd_revision


class _TTYInput(io.StringIO):
    def isatty(self):
        return True


def _setup(database):
    service.initialize(database)
    service.register_project(
        database, project_id="review-demo", name="Review demo",
        repository="owner/review-demo",
    )
    item = service.create_work_item(
        database, project_id="review-demo", title="Review target",
        description="An SDD revision approval target.",
        acceptance_criteria=["Approval binds one exact revision"],
    )
    return item


def _spec(work_item_id, *, title="Approval specification"):
    return {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "review.spec", "project_id": "review-demo",
        "work_item_id": work_item_id, "title": title,
        "problem_statement": "A bounded review problem.",
        "goals": ["Review a specific immutable revision."], "non_goals": [],
        "requirements": [{
            "id": "REQ-001", "statement": "A review targets one revision.",
            "kind": "functional", "priority": "P1",
        }],
        "acceptance_criteria": [{
            "id": "AC-001", "requirement_ids": ["REQ-001"],
            "given": "An immutable revision exists.", "when": "It is reviewed.",
            "then": "The decision is bound to its digest.", "verification_method": "Unit test",
        }],
        "success_criteria": [{
            "id": "SC-001", "metric": "Revision binding",
            "target": "Exact digest", "measurement": "Approval record",
        }],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    }


def _request(database, item, revision):
    scope = {
        "project_id": "review-demo",
        "work_item_id": item["work_item_id"],
        "revision_id": revision["revision_id"],
        "artifact_type": revision["artifact_type"],
        "artifact_id": revision["artifact_id"],
        "revision_number": str(revision["revision_number"]),
    }
    return service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="sdd.artifact.approve",
        subject_digest=revision["artifact_digest"],
        scope=scope,
        ttl_seconds=600,
        sdd_revision_id=revision["revision_id"],
    )


def test_sdd_approval_is_bound_to_exact_revision_and_existing_approval_lifecycle(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = register_sdd_revision(
        database, _spec(item["work_item_id"]),
        actor_id="author", actor_role="product_owner",
    )

    approval = _request(database, item, revision)
    assert approval["action"] == "sdd.artifact.approve"
    assert approval["revision_id"] == revision["revision_id"]
    assert approval["subject_digest"] == revision["artifact_digest"]
    assert approval["status"] == "Pending"

    decided = service.decide_approval(
        database, approval_id=approval["approval_id"],
        decision="Approved", expected_version=0,
    )
    assert decided["status"] == "Approved"

    listed = service.list_approvals(database, work_item_id=item["work_item_id"])
    assert listed[0]["revision_id"] == revision["revision_id"]
    assert listed[0]["subject_digest"] == revision["artifact_digest"]

    with connect(database) as connection:
        events = connection.execute(
            """SELECT event_type, payload_json FROM events
               WHERE aggregate_type = 'Approval' AND aggregate_id = ?
               ORDER BY rowid""",
            (approval["approval_id"],),
        ).fetchall()
    requested = json.loads(events[0]["payload_json"])
    approved = json.loads(events[1]["payload_json"])
    assert requested["revision_id"] == revision["revision_id"]
    assert approved["revision_id"] == revision["revision_id"]
    assert approved["subject_digest"] == revision["artifact_digest"]
    with pytest.raises(ValueError, match="not consumable operation capabilities"):
        service.consume_approval(
            database, approval_id=approval["approval_id"],
            action="sdd.artifact.approve",
            subject_digest=revision["artifact_digest"],
            scope={
                "project_id": "review-demo", "work_item_id": item["work_item_id"],
                "revision_id": revision["revision_id"], "artifact_type": "specification",
                "artifact_id": "review.spec", "revision_number": "1",
            },
        )


def test_sdd_approval_rejects_digest_scope_and_work_item_mismatch(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    other = service.create_work_item(
        database, project_id="review-demo", title="Other item",
        description="Must not receive this approval.",
        acceptance_criteria=["Different WorkItem"],
    )
    revision = register_sdd_revision(
        database, _spec(item["work_item_id"]),
        actor_id="author", actor_role="product_owner",
    )
    scope = {
        "project_id": "review-demo", "work_item_id": item["work_item_id"],
        "revision_id": revision["revision_id"], "artifact_type": "specification",
        "artifact_id": "review.spec", "revision_number": "1",
    }

    with pytest.raises(ValueError, match="exact revision digest"):
        service.request_approval(
            database, work_item_id=item["work_item_id"],
            action="sdd.artifact.approve", subject_digest="f" * 64,
            scope=scope, sdd_revision_id=revision["revision_id"],
        )
    wrong_scope = dict(scope, revision_number="2")
    with pytest.raises(ValueError, match="exactly identify"):
        service.request_approval(
            database, work_item_id=item["work_item_id"],
            action="sdd.artifact.approve", subject_digest=revision["artifact_digest"],
            scope=wrong_scope, sdd_revision_id=revision["revision_id"],
        )
    with pytest.raises(ValueError, match="different WorkItem"):
        service.request_approval(
            database, work_item_id=other["work_item_id"],
            action="sdd.artifact.approve", subject_digest=revision["artifact_digest"],
            scope=dict(scope, work_item_id=other["work_item_id"]),
            sdd_revision_id=revision["revision_id"],
        )
    with pytest.raises(ValueError, match="requires an exact"):
        service.request_approval(
            database, work_item_id=item["work_item_id"],
            action="sdd.artifact.approve", subject_digest=revision["artifact_digest"],
            scope=scope,
        )


def test_approval_of_prior_revision_is_not_inherited_by_new_revision(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    first = register_sdd_revision(
        database, _spec(item["work_item_id"]),
        actor_id="author", actor_role="product_owner",
    )
    approval = _request(database, item, first)
    service.decide_approval(
        database, approval_id=approval["approval_id"],
        decision="Approved", expected_version=0,
    )

    second = register_sdd_revision(
        database, _spec(item["work_item_id"], title="Changed specification"),
        actor_id="author", actor_role="product_owner",
    )
    records = service.list_approvals(database, work_item_id=item["work_item_id"])
    assert len(records) == 1
    assert records[0]["revision_id"] == first["revision_id"]
    assert records[0]["subject_digest"] == first["artifact_digest"]
    assert second["revision_id"] != first["revision_id"]
    assert second["artifact_digest"] != first["artifact_digest"]


def test_sdd_approval_binding_rejects_mismatched_direct_database_insert(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = register_sdd_revision(
        database, _spec(item["work_item_id"]),
        actor_id="author", actor_role="product_owner",
    )
    with connect(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="exact revision digest and scope"):
            connection.execute(
                """INSERT INTO sdd_revision_approval_bindings(
                    approval_id, revision_id, artifact_digest, created_at
                ) VALUES (?, ?, ?, ?)""",
                ("missing-approval", revision["revision_id"], "0" * 64, "2026-12-02T00:00:00Z"),
            )


def test_sdd_approval_binding_is_append_only(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = register_sdd_revision(
        database, _spec(item["work_item_id"]),
        actor_id="author", actor_role="product_owner",
    )
    approval = _request(database, item, revision)
    with connect(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE sdd_revision_approval_bindings SET artifact_digest = ? WHERE approval_id = ?",
                ("0" * 64, approval["approval_id"]),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "DELETE FROM sdd_revision_approval_bindings WHERE approval_id = ?",
                (approval["approval_id"],),
            )


def test_sdd_approval_request_and_binding_roll_back_with_event_failure(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = register_sdd_revision(
        database, _spec(item["work_item_id"]),
        actor_id="author", actor_role="product_owner",
    )

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated event failure")

    monkeypatch.setattr(service, "_append_event", fail_event)
    with pytest.raises(RuntimeError, match="simulated event failure"):
        _request(database, item, revision)

    with connect(database) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM approvals WHERE action = 'sdd.artifact.approve'"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM sdd_revision_approval_bindings"
        ).fetchone()[0] == 0


def test_revision_bound_approval_cli_uses_existing_approval_decision_flow(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = register_sdd_revision(
        database, _spec(item["work_item_id"]),
        actor_id="author", actor_role="product_owner",
    )
    scope = {
        "project_id": "review-demo",
        "work_item_id": item["work_item_id"],
        "revision_id": revision["revision_id"],
        "artifact_type": "specification",
        "artifact_id": "review.spec",
        "revision_number": "1",
    }
    args = ["--db", str(database), "approval", "request",
            "--work-item", item["work_item_id"],
            "--action", "sdd.artifact.approve",
            "--digest", revision["artifact_digest"],
            "--sdd-revision", revision["revision_id"]]
    for key, value in scope.items():
        args.extend(["--scope", f"{key}={value}"])
    assert main(args) == 0
    output = capsys.readouterr().out
    approval_id = re.search(r"Approval requested: ([0-9a-f-]{36})", output).group(1)

    monkeypatch.setattr(sys, "stdin", _TTYInput(f"{approval_id}\n"))
    assert main([
        "--db", str(database), "approval", "approve",
        "--id", approval_id, "--expected-version", "0",
        "--allow-caller-asserted-local",
    ]) == 0
    assert "Approved" in capsys.readouterr().out
    listed = service.list_approvals(database, work_item_id=item["work_item_id"])
    assert listed[0]["revision_id"] == revision["revision_id"]
    assert listed[0]["status"] == "Approved"
