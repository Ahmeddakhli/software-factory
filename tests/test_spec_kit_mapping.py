from __future__ import annotations

import json

import pytest

from software_factory import service
from software_factory.cli import main
from software_factory.spec_kit_mapping import (
    SpecKitMappingError,
    validate_spec_kit_mapping,
)
from software_factory.spec_kit_preview import preview_spec_kit_feature


def scaffold(root):
    feature = root / "specs" / "001-booking-validation"
    feature.mkdir(parents=True)
    (feature / "spec.md").write_text(
        "# Feature Specification\n"
        "## Requirements\n"
        "- FR-001: Reject invalid booking input\n"
        "## Success Criteria\n"
        "- SC-001: Invalid input is rejected\n",
        encoding="utf-8",
    )
    (feature / "plan.md").write_text(
        "# Implementation Plan\n## Technical Context\n",
        encoding="utf-8",
    )
    (feature / "tasks.md").write_text(
        "# Tasks\n- [ ] T001 [US1] Add server-side validation\n",
        encoding="utf-8",
    )
    return feature


def factory_artifacts(work_item_id):
    spec = {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "pilot.booking.spec.v1", "project_id": "pilot",
        "work_item_id": work_item_id, "title": "Booking validation",
        "problem_statement": "Reject invalid booking input.",
        "goals": ["Reject invalid input."], "non_goals": ["Change payment processing."],
        "requirements": [{"id": "REQ-001", "statement": "Reject invalid booking input.", "kind": "functional", "priority": "P1"}],
        "acceptance_criteria": [{
            "id": "AC-001", "requirement_ids": ["REQ-001"], "given": "input is invalid",
            "when": "booking is submitted", "then": "booking is rejected", "verification_method": "unit test",
        }],
        "success_criteria": [{"id": "SC-001", "metric": "invalid booking handling", "target": "invalid input rejected", "measurement": "automated test"}],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    }
    plan = {
        "schema_version": 1, "artifact_type": "technical_plan",
        "artifact_id": "pilot.booking.plan.v1", "project_id": "pilot",
        "work_item_id": work_item_id, "specification_id": spec["artifact_id"],
        "summary": "Add server-side booking validation.",
        "affected_components": [{"id": "COMP-001", "path": "src/booking/validation.py", "change": "Validate booking input."}],
        "data_changes": [], "security_controls": ["Validate untrusted input server-side."],
        "runtime_requirements": {
            "target_environment": "development", "required_isolation": "none",
            "network_access": "none", "secrets_required": False,
        },
        "model_and_egress": {
            "model_required": False, "data_classification": "internal",
            "remote_egress": "not_required", "provider_constraints": [],
            "estimated_cost_microusd": 0,
        },
        "verification_strategy": ["Test invalid booking input."],
        "rollout_and_recovery": {
            "rollout_strategy": "Preview after review.", "health_checks": ["Booking health check passes."],
            "rollback_strategy": "Restore prior revision.", "rollback_trigger": "Validation regression.",
        },
        "alternatives": [{"id": "ALT-001", "option": "Client-only validation.", "rationale_for_rejection": "Server-side validation remains authoritative."}],
        "policy_check": {"status": "ready_for_review", "findings": [], "independent_review_required": False},
    }
    dag = {
        "schema_version": 1, "artifact_type": "task_dag",
        "artifact_id": "pilot.booking.tasks.v1", "work_item_id": work_item_id,
        "specification_id": spec["artifact_id"],
        "tasks": [{
            "id": "TASK-001", "title": "Implement booking validation",
            "outcome": "Invalid booking input is rejected.",
            "requirement_ids": ["REQ-001"], "acceptance_criteria_ids": ["AC-001"],
            "depends_on": [], "executor_role": "implementer", "risk_level": "low",
            "verification_method": "Unit test.", "parallelizable": False,
            "technical_enabler_rationale": None,
        }],
    }
    analysis = {
        "schema_version": 1, "artifact_type": "analysis_report",
        "artifact_id": "pilot.booking.analysis.v1", "project_id": "pilot",
        "work_item_id": work_item_id, "specification_id": spec["artifact_id"],
        "technical_plan_id": plan["artifact_id"], "task_dag_id": dag["artifact_id"],
        "decision_log_id": None, "readiness": "ready",
        "coverage": {"requirement_ids": ["REQ-001"], "acceptance_criteria_ids": ["AC-001"]},
        "unresolved_question_ids": [], "approval_requirements": [],
        "runtime_gate": "not_required", "model_egress_gate": "not_required",
        "findings": [], "checked_at": "2026-12-02T18:00:00+02:00",
        "limitations": ["Analysis does not authorize execution."],
    }
    return spec, plan, dag, analysis


def create_database(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database, project_id="pilot", name="Pilot",
        repository="https://github.com/example/pilot",
    )
    item = service.create_work_item(
        database, project_id="pilot", title="Booking validation",
        description="Reject invalid booking input.",
        acceptance_criteria=["Invalid booking input is rejected"],
    )
    return database, item


def mapping_artifact(root, item):
    preview = preview_spec_kit_feature(root, "specs/001-booking-validation")
    spec, plan, dag, analysis = factory_artifacts(item["work_item_id"])
    return {
        "schema_version": 1, "artifact_type": "spec_kit_mapping",
        "artifact_id": "spec-kit.booking.mapping.v1",
        "source": {
            "version": preview["source"]["version"],
            "commit": preview["source"]["commit"],
            "feature_dir": preview["feature_dir"],
            "files": {
                name: {"path": entry["path"], "sha256": entry["sha256"]}
                for name, entry in preview["source_files"].items()
            },
        },
        "source_mappings": [
            {"source_kind": "requirement", "source_id": "FR-001", "factory_kind": "specification_requirement", "factory_id": "REQ-001"},
            {"source_kind": "success_criterion", "source_id": "SC-001", "factory_kind": "specification_success_criterion", "factory_id": "SC-001"},
            {"source_kind": "task", "source_id": "T001", "factory_kind": "task_dag_task", "factory_id": "TASK-001"},
        ],
        "specification": spec, "technical_plan": plan, "task_dag": dag,
        "analysis_report": analysis, "decision_log": None,
        "verification_evidence": None, "workforce_binding": None,
    }


def test_spec_kit_mapping_validates_source_crosswalk_and_factory_bundle(tmp_path):
    database, item = create_database(tmp_path)
    root = tmp_path / "spec-kit"
    scaffold(root)
    mapping = mapping_artifact(root, item)
    before = database.stat().st_mtime_ns

    result = validate_spec_kit_mapping(
        str(database), str(root), "specs/001-booking-validation", mapping,
    )

    assert result["valid"] is True
    assert result["source_mapping_coverage"]["complete"] is True
    assert result["source_mapping_coverage"]["mapped_counts"] == {
        "requirement": 1, "success_criterion": 1, "task": 1,
    }
    assert result["manual_review_required"] is True
    assert result["adoption"] == "disabled_review_required"
    assert result["persistence_performed"] is False
    assert result["factory_preview"]["work_item"]["work_item_id"] == item["work_item_id"]
    assert database.stat().st_mtime_ns == before


def test_spec_kit_mapping_rejects_missing_source_crosswalk(tmp_path):
    database, item = create_database(tmp_path)
    root = tmp_path / "spec-kit"
    scaffold(root)
    mapping = mapping_artifact(root, item)
    mapping["source_mappings"] = mapping["source_mappings"][:-1]
    with pytest.raises(SpecKitMappingError, match="not mapped"):
        validate_spec_kit_mapping(
            str(database), str(root), "specs/001-booking-validation", mapping,
        )


def test_spec_kit_mapping_rejects_stale_source_digest(tmp_path):
    database, item = create_database(tmp_path)
    root = tmp_path / "spec-kit"
    scaffold(root)
    mapping = mapping_artifact(root, item)
    mapping["source"]["files"]["spec.md"]["sha256"] = "0" * 64
    with pytest.raises(SpecKitMappingError, match="source digest"):
        validate_spec_kit_mapping(
            str(database), str(root), "specs/001-booking-validation", mapping,
        )


def test_spec_kit_mapping_rejects_source_changes_after_mapping(tmp_path):
    database, item = create_database(tmp_path)
    root = tmp_path / "spec-kit"
    feature = scaffold(root)
    mapping = mapping_artifact(root, item)
    (feature / "tasks.md").write_text("# Tasks\n- [ ] T002 Changed task\n", encoding="utf-8")
    with pytest.raises(SpecKitMappingError, match="source digest"):
        validate_spec_kit_mapping(
            str(database), str(root), "specs/001-booking-validation", mapping,
        )


def test_spec_kit_mapping_cli_validates_without_persisting(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    database, item = create_database(tmp_path)
    root = tmp_path / "spec-kit"
    scaffold(root)
    mapping_path = tmp_path / "mapping.json"
    mapping_path.write_text(json.dumps(mapping_artifact(root, item)), encoding="utf-8")

    result = main([
        "--db", str(database), "spec-kit", "validate-mapping",
        "--root", str(root), "--feature-dir", "specs/001-booking-validation",
        "--mapping-file", "mapping.json",
    ])
    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["valid"] is True
    assert output["persistence_performed"] is False


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda value: value.update(schema_version=True), "unsupported Spec Kit mapping schema"),
        (lambda value: value["source_mappings"][0].update(source_kind=[]), "source_kind is unsupported"),
        (lambda value: value.update(unreviewed_execution=True), "unknown fields"),
    ],
)
def test_spec_kit_mapping_rejects_malformed_or_authority_fields(tmp_path, mutate, message):
    database, item = create_database(tmp_path)
    root = tmp_path / "spec-kit"
    scaffold(root)
    mapping = mapping_artifact(root, item)
    mutate(mapping)
    if message == "unknown fields":
        with pytest.raises(SpecKitMappingError, match="unknown fields"):
            validate_spec_kit_mapping(
                str(database), str(root), "specs/001-booking-validation", mapping,
            )
    else:
        with pytest.raises(SpecKitMappingError, match=message):
            validate_spec_kit_mapping(
                str(database), str(root), "specs/001-booking-validation", mapping,
            )
