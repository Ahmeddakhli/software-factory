from __future__ import annotations

import json

from software_factory import service
from software_factory.cli import main


def _spec(work_item_id):
    return {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "cli.spec", "project_id": "cli-demo",
        "work_item_id": work_item_id, "title": "CLI specification",
        "problem_statement": "A bounded CLI test.",
        "goals": ["Register a revision."], "non_goals": [],
        "requirements": [{
            "id": "REQ-001", "statement": "Register a revision.",
            "kind": "functional", "priority": "P1",
        }],
        "acceptance_criteria": [{
            "id": "AC-001", "requirement_ids": ["REQ-001"],
            "given": "A valid artifact exists.", "when": "It is registered.",
            "then": "An immutable revision is stored.", "verification_method": "Unit test",
        }],
        "success_criteria": [{
            "id": "SC-001", "metric": "Registration",
            "target": "One revision", "measurement": "Database query",
        }],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    }


def test_sdd_revision_cli_register_list_and_verify(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database, project_id="cli-demo", name="CLI demo", repository="owner/cli-demo"
    )
    item = service.create_work_item(
        database, project_id="cli-demo", title="CLI task",
        description="CLI revision flow.", acceptance_criteria=["Revision is recorded"],
    )
    artifact_file = tmp_path / "artifact.json"
    artifact_file.write_text(json.dumps(_spec(item["work_item_id"])), encoding="utf-8")

    common = ["--db", str(database)]
    assert main(common + [
        "sdd", "register-revision", "--artifact-file", str(artifact_file),
        "--actor-id", "owner", "--actor-role", "product_owner",
    ]) == 0
    registered = json.loads(capsys.readouterr().out)
    assert registered["revision_number"] == 1

    assert main(common + [
        "sdd", "list-revisions", "--work-item-id", item["work_item_id"],
    ]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed["revisions"]) == 1

    assert main(common + [
        "sdd", "verify-revisions", "--work-item-id", item["work_item_id"],
        "--artifact-type", "specification", "--artifact-id", "cli.spec",
    ]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["valid"] is True
