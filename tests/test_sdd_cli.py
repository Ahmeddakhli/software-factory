from __future__ import annotations

import json

from software_factory.cli import main


def _specification():
    return {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "demo.spec.v1", "project_id": "demo", "work_item_id": "wi-1",
        "title": "Demo", "problem_statement": "A bounded demo specification.",
        "goals": ["Demonstrate validation."], "non_goals": [],
        "requirements": [{"id": "REQ-001", "statement": "Validate input.", "kind": "functional", "priority": "P1"}],
        "acceptance_criteria": [{
            "id": "AC-001", "requirement_ids": ["REQ-001"], "given": "input exists",
            "when": "validation runs", "then": "input is checked", "verification_method": "unit test",
        }],
        "success_criteria": [{"id": "SC-001", "metric": "Validation", "target": "valid input accepted", "measurement": "unit test"}],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    }


def test_sdd_cli_validates_specification_without_execution(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    artifact = tmp_path / "specification.json"
    artifact.write_text(json.dumps(_specification()), encoding="utf-8")

    assert main(["sdd", "validate", "--artifact-file", "specification.json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "valid": True, "artifact_type": "specification",
        "artifact_id": "demo.spec.v1", "schema_version": 1,
        "dispatch_performed": False, "execution_performed": False,
    }


def test_sdd_cli_requires_specification_for_task_dag(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    artifact = tmp_path / "task-dag.json"
    artifact.write_text(json.dumps({
        "schema_version": 1, "artifact_type": "task_dag",
        "artifact_id": "demo.tasks.v1", "work_item_id": "wi-1",
        "specification_id": "demo.spec.v1", "tasks": [],
    }), encoding="utf-8")

    assert main(["sdd", "validate", "--artifact-file", "task-dag.json"]) == 2
    assert "requires its specification" in capsys.readouterr().err



def test_sdd_cli_requires_all_linked_inputs_for_analysis_report(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    specification = tmp_path / "specification.json"
    specification.write_text(json.dumps(_specification()), encoding="utf-8")
    artifact = tmp_path / "analysis.json"
    artifact.write_text(json.dumps({
        "schema_version": 1,
        "artifact_type": "analysis_report",
        "artifact_id": "demo.analysis.v1",
    }), encoding="utf-8")

    assert main([
        "sdd", "validate", "--artifact-file", "analysis.json",
        "--specification-file", "specification.json",
    ]) == 2
    assert "requires its specification, technical plan, and task DAG" in capsys.readouterr().err
