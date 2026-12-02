from __future__ import annotations

import json

import pytest

from software_factory.cli import main
from software_factory import spec_kit_preview
from software_factory.spec_kit_preview import (
    SpecKitPreviewError,
    preview_spec_kit_feature,
)


def scaffold(root):
    feature = root / "specs" / "001-booking-validation"
    feature.mkdir(parents=True)
    (root / ".specify" / "memory").mkdir(parents=True)
    (root / ".specify" / "memory" / "constitution.md").write_text(
        "# Placeholder constitution\n", encoding="utf-8"
    )
    (feature / "spec.md").write_text(
        "# Feature Specification\n"
        "## User Scenarios & Testing\n"
        "### User Story 1 - Reject invalid input\n"
        "Given invalid booking input\n"
        "When the user submits the form\n"
        "Then the request is rejected\n"
        "## Requirements\n"
        "- FR-001: Reject invalid booking input\n"
        "## Success Criteria\n"
        "- SC-001: Invalid input is rejected\n",
        encoding="utf-8",
    )
    (feature / "plan.md").write_text(
        "# Implementation Plan\n"
        "## Summary\n"
        "## Technical Context\n"
        "## Constitution Check\n"
        "## Project Structure\n",
        encoding="utf-8",
    )
    (feature / "tasks.md").write_text(
        "# Tasks\n"
        "## Dependencies\n"
        "## Phase 1: Setup\n"
        "- [ ] T001 [P] [US1] Add validation tests in tests/test_booking.py\n"
        "- [ ] T002 [US1] Implement validator in src/booking/validation.py\n",
        encoding="utf-8",
    )
    return feature


def test_spec_kit_preview_summarizes_feature_files_without_adoption(tmp_path):
    feature = scaffold(tmp_path)
    before = sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))
    result = preview_spec_kit_feature(tmp_path, "specs/001-booking-validation")

    assert result["source"]["version"] == "1.4.5"
    assert result["source"]["provenance_verified"] is False
    assert result["observed_structure"]["specification"]["requirement_ids"] == ["FR-001"]
    assert result["observed_structure"]["specification"]["success_criteria_ids"] == ["SC-001"]
    assert result["observed_structure"]["specification"]["given_scenario_count"] == 1
    assert result["observed_structure"]["task_dag"]["task_ids"] == ["T001", "T002"]
    assert result["observed_structure"]["task_dag"]["story_references"] == ["US1"]
    assert result["factory_mapping"]["specification"] == "manual_mapping_required"
    assert result["adoption"] == "disabled_review_required"
    assert result["artifacts_written"] is False
    assert result["execution_performed"] is False
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == before


def test_spec_kit_preview_reports_missing_upstream_files(tmp_path):
    feature = tmp_path / "specs" / "minimal"
    feature.mkdir(parents=True)
    result = preview_spec_kit_feature(tmp_path, "specs/minimal")
    assert result["factory_mapping"]["missing_source_files"] == ["spec.md", "plan.md", "tasks.md"]


@pytest.mark.parametrize(
    "feature_dir, message",
    [
        ("../outside", "safe relative path"),
        ("specs/./feature", "safe relative path"),
        ("specs//feature", "safe relative path"),
        ("specs\\feature", "safe relative path"),
    ],
)
def test_spec_kit_preview_rejects_unsafe_feature_paths(tmp_path, feature_dir, message):
    scaffold(tmp_path)
    with pytest.raises(SpecKitPreviewError, match=message):
        preview_spec_kit_feature(tmp_path, feature_dir)


def test_spec_kit_preview_rejects_symlinked_feature_source(tmp_path):
    feature = scaffold(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("# External\n", encoding="utf-8")
    (feature / "plan.md").unlink()
    (feature / "plan.md").symlink_to(outside)
    with pytest.raises(SpecKitPreviewError, match="symlink"):
        preview_spec_kit_feature(tmp_path, "specs/001-booking-validation")


def test_spec_kit_preview_rejects_wrong_pin_and_oversized_file(tmp_path):
    feature = scaffold(tmp_path)
    with pytest.raises(SpecKitPreviewError, match="pinned Spec Kit release"):
        preview_spec_kit_feature(tmp_path, "specs/001-booking-validation", source_version="latest")

    (feature / "spec.md").write_text("x" * 100, encoding="utf-8")
    with pytest.raises(SpecKitPreviewError, match="exceeds max_file_bytes"):
        preview_spec_kit_feature(
            tmp_path, "specs/001-booking-validation", max_file_bytes=50
        )


def test_spec_kit_preview_cli_outputs_read_only_mapping_summary(tmp_path, capsys):
    scaffold(tmp_path)
    result = main([
        "spec-kit", "preview", "--root", str(tmp_path),
        "--feature-dir", "specs/001-booking-validation",
    ])
    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["factory_mapping"]["task_dag"] == "manual_mapping_required"
    assert output["dispatch_performed"] is False


def test_spec_kit_preview_detects_source_drift_between_inventory_and_read(tmp_path, monkeypatch):
    feature = scaffold(tmp_path)
    original = spec_kit_preview._read_markdown

    def mutate_before_read(path, **kwargs):
        if path.name == "spec.md":
            path.write_text("# Changed after inventory\\n", encoding="utf-8")
        return original(path, **kwargs)

    monkeypatch.setattr(spec_kit_preview, "_read_markdown", mutate_before_read)
    with pytest.raises(SpecKitPreviewError, match="changed after inventory"):
        preview_spec_kit_feature(tmp_path, "specs/001-booking-validation")
