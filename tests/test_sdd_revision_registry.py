from __future__ import annotations

import json
import sqlite3

import pytest

from software_factory import service
from software_factory.db import connect
from software_factory.sdd_revision_registry import (
    SDDRevisionError,
    get_sdd_revision,
    list_sdd_revisions,
    register_sdd_revision,
    verify_sdd_revision_chain,
)


def _setup(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database, project_id="demo", name="Demo", repository="owner/demo"
    )
    item = service.create_work_item(
        database, project_id="demo", title="Build feature",
        description="A bounded feature.", acceptance_criteria=["Input is validated"],
    )
    return database, item["work_item_id"]


def _specification(work_item_id, *, title="Demo specification"):
    return {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "demo.spec", "project_id": "demo",
        "work_item_id": work_item_id, "title": title,
        "problem_statement": "A bounded problem statement.",
        "goals": ["Validate the input."], "non_goals": [],
        "requirements": [{
            "id": "REQ-001", "statement": "Input is validated.",
            "kind": "functional", "priority": "P1",
        }],
        "acceptance_criteria": [{
            "id": "AC-001", "requirement_ids": ["REQ-001"],
            "given": "Input is supplied.", "when": "Validation runs.",
            "then": "The input is checked.", "verification_method": "Unit test",
        }],
        "success_criteria": [{
            "id": "SC-001", "metric": "Validation",
            "target": "Valid input accepted", "measurement": "Unit test",
        }],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    }


def test_registers_validated_revision_and_metadata_only_event(tmp_path):
    database, work_item_id = _setup(tmp_path)
    result = register_sdd_revision(
        database, _specification(work_item_id),
        actor_id="owner", actor_role="product_owner",
        provenance={"source_kind": "local_file", "source_ref": "specs/demo/spec.json"},
    )

    assert result["revision_number"] == 1
    assert result["previous_revision_digest"] is None
    assert result["approval_performed"] is False
    assert result["dispatch_performed"] is False
    assert result["execution_performed"] is False

    stored = get_sdd_revision(database, revision_id=result["revision_id"])
    assert stored["artifact"]["title"] == "Demo specification"
    assert stored["work_item_version"] == 0
    assert stored["actor_identity_kind"] == "caller_asserted"

    with connect(database) as connection:
        event = connection.execute(
            "SELECT payload_json FROM events WHERE event_type = 'SDDArtifactRevisionRegistered'"
        ).fetchone()
    payload = json.loads(event["payload_json"])
    assert payload["artifact_digest"] == result["artifact_digest"]
    assert "problem_statement" not in payload
    assert "content_json" not in payload


def test_revision_is_idempotent_for_same_artifact_digest(tmp_path):
    database, work_item_id = _setup(tmp_path)
    artifact = _specification(work_item_id)
    first = register_sdd_revision(database, artifact, actor_id="owner", actor_role="owner")
    replay = register_sdd_revision(database, artifact, actor_id="owner", actor_role="owner")

    assert replay["revision_id"] == first["revision_id"]
    assert replay["revision_number"] == 1
    assert replay["idempotent_replay"] is True
    assert len(list_sdd_revisions(database, work_item_id=work_item_id)) == 1


def test_revision_chain_is_append_only_and_verifiable(tmp_path):
    database, work_item_id = _setup(tmp_path)
    first = register_sdd_revision(
        database, _specification(work_item_id),
        actor_id="owner", actor_role="owner",
    )
    second = register_sdd_revision(
        database, _specification(work_item_id, title="Revised specification"),
        actor_id="owner", actor_role="owner",
    )

    assert second["revision_number"] == 2
    assert second["previous_revision_digest"] == first["artifact_digest"]
    assert verify_sdd_revision_chain(
        database, work_item_id=work_item_id,
        artifact_type="specification", artifact_id="demo.spec",
    )["valid"] is True

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with connect(database) as connection:
            connection.execute(
                "UPDATE sdd_artifact_revisions SET actor_role = 'admin' WHERE revision_id = ?",
                (first["revision_id"],),
            )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with connect(database) as connection:
            connection.execute(
                "DELETE FROM sdd_artifact_revisions WHERE revision_id = ?",
                (first["revision_id"],),
            )


def test_registration_rejects_unknown_or_wrong_work_item_scope(tmp_path):
    database, work_item_id = _setup(tmp_path)
    unknown = _specification("not-registered")
    with pytest.raises(SDDRevisionError, match="not registered"):
        register_sdd_revision(database, unknown, actor_id="owner", actor_role="owner")

    wrong_project = _specification(work_item_id)
    wrong_project["project_id"] = "other"
    with pytest.raises(SDDRevisionError, match="project_id"):
        register_sdd_revision(database, wrong_project, actor_id="owner", actor_role="owner")


def test_registration_requires_valid_contract_and_bounded_provenance(tmp_path):
    database, work_item_id = _setup(tmp_path)
    invalid = _specification(work_item_id)
    invalid["requirements"][0]["priority"] = "urgent"
    with pytest.raises(SDDRevisionError, match="validation failed"):
        register_sdd_revision(database, invalid, actor_id="owner", actor_role="owner")

    with pytest.raises(SDDRevisionError, match="unsupported fields"):
        register_sdd_revision(
            database, _specification(work_item_id),
            actor_id="owner", actor_role="owner",
            provenance={"raw_document": "must not be stored in metadata"},
        )


def test_work_item_version_is_snapshotted_not_rewritten(tmp_path):
    database, work_item_id = _setup(tmp_path)
    first = register_sdd_revision(
        database, _specification(work_item_id),
        actor_id="owner", actor_role="owner",
    )
    service.transition_work_item(
        database, work_item_id=work_item_id,
        target_status="Clarifying", expected_version=0,
    )
    second = register_sdd_revision(
        database, _specification(work_item_id, title="Clarified specification"),
        actor_id="owner", actor_role="owner",
    )
    assert first["work_item_version"] == 0
    assert second["work_item_version"] == 1


def test_chain_verifier_detects_content_tampering(tmp_path):
    database, work_item_id = _setup(tmp_path)
    result = register_sdd_revision(
        database, _specification(work_item_id),
        actor_id="owner", actor_role="owner",
    )
    with connect(database) as connection:
        connection.execute(
            "DROP TRIGGER sdd_artifact_revisions_no_update"
        )
        connection.execute(
            "UPDATE sdd_artifact_revisions SET content_json = ? WHERE revision_id = ?",
            ('{"tampered":true}', result["revision_id"]),
        )

    verified = verify_sdd_revision_chain(
        database, work_item_id=work_item_id,
        artifact_type="specification", artifact_id="demo.spec",
    )
    assert verified["valid"] is False
    assert any("digest mismatch" in error for error in verified["errors"])
