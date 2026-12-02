from __future__ import annotations

import json

import pytest

from software_factory import service
from software_factory.sdd_preview import preview_sdd_bundle
from software_factory.cli import main


def make_bundle(work_item_id: str):
    specification = {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "demo.spec.v1", "project_id": "demo", "work_item_id": work_item_id,
        "title": "Demo", "problem_statement": "A bounded feature.",
        "goals": ["Deliver a bounded feature."], "non_goals": [],
        "requirements": [{"id": "REQ-001", "statement": "Return matching data.", "kind": "functional", "priority": "P1"}],
        "acceptance_criteria": [{
            "id": "AC-001", "requirement_ids": ["REQ-001"], "given": "data exists",
            "when": "requested", "then": "matching data is returned", "verification_method": "unit test",
        }],
        "success_criteria": [{"id": "SC-001", "metric": "correctness", "target": "matches", "measurement": "test"}],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    }
    plan = {
        "schema_version": 1, "artifact_type": "technical_plan",
        "artifact_id": "demo.plan.v1", "project_id": "demo", "work_item_id": work_item_id,
        "specification_id": "demo.spec.v1", "summary": "Implement bounded lookup.",
        "affected_components": [{"id": "COMP-001", "path": "src/lookup.py", "change": "Add lookup service."}],
        "data_changes": [], "security_controls": ["Validate request parameters."],
        "runtime_requirements": {
            "target_environment": "development", "required_isolation": "none",
            "network_access": "none", "secrets_required": False,
        },
        "model_and_egress": {
            "model_required": False, "data_classification": "internal",
            "remote_egress": "not_required", "provider_constraints": [],
            "estimated_cost_microusd": 0,
        },
        "verification_strategy": ["Run unit tests."],
        "rollout_and_recovery": {
            "rollout_strategy": "Preview after review.", "health_checks": ["Health check passes."],
            "rollback_strategy": "Restore prior revision.", "rollback_trigger": "Health check fails.",
        },
        "alternatives": [{"id": "ALT-001", "option": "Client-side lookup.", "rationale_for_rejection": "Would expose internal data."}],
        "policy_check": {"status": "ready_for_review", "findings": [], "independent_review_required": False},
    }
    dag = {
        "schema_version": 1, "artifact_type": "task_dag",
        "artifact_id": "demo.tasks.v1", "work_item_id": work_item_id,
        "specification_id": "demo.spec.v1",
        "tasks": [{
            "id": "TASK-001", "title": "Implement lookup", "outcome": "Lookup returns matching data.",
            "requirement_ids": ["REQ-001"], "acceptance_criteria_ids": ["AC-001"],
            "depends_on": [], "executor_role": "implementer", "risk_level": "low",
            "verification_method": "Unit test.", "parallelizable": False,
            "technical_enabler_rationale": None,
        }],
    }
    analysis = {
        "schema_version": 1, "artifact_type": "analysis_report",
        "artifact_id": "demo.analysis.v1", "project_id": "demo", "work_item_id": work_item_id,
        "specification_id": "demo.spec.v1", "technical_plan_id": "demo.plan.v1",
        "task_dag_id": "demo.tasks.v1", "decision_log_id": None,
        "readiness": "ready",
        "coverage": {"requirement_ids": ["REQ-001"], "acceptance_criteria_ids": ["AC-001"]},
        "unresolved_question_ids": [], "approval_requirements": [],
        "runtime_gate": "not_required", "model_egress_gate": "not_required",
        "findings": [], "checked_at": "2026-12-02T18:00:00+02:00",
        "limitations": ["Readiness report is not execution authorization."],
    }
    return {
        "specification": specification,
        "technical_plan": plan,
        "task_dag": dag,
        "analysis_report": analysis,
    }


def test_sdd_preview_binds_bundle_to_existing_work_item_read_only(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database, project_id="demo", name="Demo Project",
        repository="https://github.com/example/demo",
    )
    item = service.create_work_item(
        database, project_id="demo", title="Demo WorkItem",
        description="A preview test.", acceptance_criteria=["Return matching data."],
    )
    bundle = make_bundle(item["work_item_id"])
    before = database.stat().st_mtime_ns

    result = preview_sdd_bundle(database, **bundle)

    assert result["valid"] is True
    assert result["preview_only"] is True
    assert result["persistence_performed"] is False
    assert result["work_item"]["work_item_id"] == item["work_item_id"]
    assert result["work_item"]["status"] == "Created"
    assert result["readiness"] == "ready"
    assert database.stat().st_mtime_ns == before


def test_sdd_preview_rejects_unknown_work_item(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database, project_id="demo", name="Demo Project",
        repository="https://github.com/example/demo",
    )
    item = service.create_work_item(
        database, project_id="demo", title="Demo WorkItem",
        description="A preview test.", acceptance_criteria=["Return matching data."],
    )
    bundle = make_bundle(item["work_item_id"])
    bundle["specification"]["work_item_id"] = "missing-work-item"
    bundle["technical_plan"]["work_item_id"] = "missing-work-item"
    bundle["task_dag"]["work_item_id"] = "missing-work-item"
    bundle["analysis_report"]["work_item_id"] = "missing-work-item"
    with pytest.raises(ValueError, match="WorkItem not found"):
        preview_sdd_bundle(database, **bundle)


def test_sdd_preview_refuses_missing_or_symlink_database(tmp_path):
    missing = tmp_path / "missing.sqlite3"
    bundle = make_bundle("wi-1")
    with pytest.raises(ValueError, match="does not exist"):
        preview_sdd_bundle(missing, **bundle)
    assert not missing.exists()

    database = tmp_path / "real.sqlite3"
    service.initialize(database)
    link = tmp_path / "linked.sqlite3"
    link.symlink_to(database)
    with pytest.raises(ValueError, match="symbolic link"):
        preview_sdd_bundle(link, **bundle)


def test_sdd_preview_refuses_wal_sidecar_without_opening_database(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    wal = tmp_path / "factory.sqlite3-wal"
    wal.write_bytes(b"fixture")
    bundle = make_bundle("wi-1")
    before = database.stat().st_mtime_ns
    with pytest.raises(ValueError, match="WAL sidecar"):
        preview_sdd_bundle(database, **bundle)
    assert database.stat().st_mtime_ns == before


def test_sdd_preview_cli_is_read_only_and_reports_artifact_links(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database, project_id="demo", name="Demo Project",
        repository="https://github.com/example/demo",
    )
    item = service.create_work_item(
        database, project_id="demo", title="Demo WorkItem",
        description="A preview test.", acceptance_criteria=["Return matching data."],
    )
    bundle = make_bundle(item["work_item_id"])
    files = {}
    for name, artifact in bundle.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(artifact), encoding="utf-8")
        files[name] = path
    before = database.stat().st_mtime_ns

    result = main([
        "--db", str(database), "sdd", "preview",
        "--specification-file", str(files["specification"]),
        "--technical-plan-file", str(files["technical_plan"]),
        "--task-dag-file", str(files["task_dag"]),
        "--analysis-report-file", str(files["analysis_report"]),
    ])

    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["preview_only"] is True
    assert output["dispatch_performed"] is False
    assert output["work_item"]["work_item_id"] == item["work_item_id"]
    assert output["artifacts"]["analysis_report"] == "demo.analysis.v1"
    assert database.stat().st_mtime_ns == before


def test_sdd_preview_rejects_symlinked_database_parent(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    database = real_dir / "factory.sqlite3"
    service.initialize(database)
    linked_dir = tmp_path / "linked"
    linked_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="traverse symbolic links"):
        preview_sdd_bundle(linked_dir / "factory.sqlite3", **make_bundle("wi-1"))
