import json

import pytest

from software_factory.skills import (
    SkillInventoryError,
    scan_skills,
    skill_status,
    verify_inventory,
    write_inventory,
)
from software_factory.cli import main


def test_scan_discovers_only_supported_skill_roots_and_defaults_unreviewed(tmp_path):
    project = tmp_path / "project"
    (project / "skills" / "api-helper").mkdir(parents=True)
    (project / "skills" / "api-helper" / "SKILL.md").write_text(
        "# API helper\nDo not execute this file.", encoding="utf-8"
    )
    (project / "skills" / "api-helper" / "examples.md").write_text(
        "Example content", encoding="utf-8"
    )
    (project / ".claude" / "skills" / "reviewer").mkdir(parents=True)
    (project / ".claude" / "skills" / "reviewer" / "SKILL.md").write_text(
        "# Reviewer", encoding="utf-8"
    )
    (project / "random" / "not-a-skill").mkdir(parents=True)
    (project / "random" / "not-a-skill" / "SKILL.md").write_text(
        "# Not discovered", encoding="utf-8"
    )

    report = scan_skills(project)

    assert report["status"] == "skills_found"
    assert report["skill_count"] == 2
    assert {item["relative_path"] for item in report["skills"]} == {
        "skills/api-helper",
        ".claude/skills/reviewer",
    }
    assert all(item["trust_status"] == "Unreviewed" for item in report["skills"])
    assert all(item["permission_grants"] == [] for item in report["skills"])
    assert all(item["execution_enabled"] is False for item in report["skills"])
    assert report["execution_performed"] is False


def test_inventory_manifest_verifies_then_detects_content_drift(tmp_path):
    project = tmp_path / "project"
    skill = project / "skills" / "sample"
    skill.mkdir(parents=True)
    source = skill / "SKILL.md"
    source.write_text("# Sample skill", encoding="utf-8")
    manifest = tmp_path / "factory" / "skill-inventory.json"

    written = write_inventory(project, manifest)
    assert written["skill_count"] == 1
    assert verify_inventory(project, manifest)["valid"] is True

    source.write_text("# Modified skill", encoding="utf-8")
    report = verify_inventory(project, manifest)
    assert report["valid"] is False
    assert report["changed_fields"] == ["skills"]


def test_empty_project_reports_no_skills_without_inventing_any(tmp_path):
    project = tmp_path / "empty-project"
    project.mkdir()
    report = scan_skills(project)

    assert report["status"] == "no_skills_found"
    assert report["skill_count"] == 0
    assert report["skills"] == []
    assert report["execution_performed"] is False


def test_skill_inventory_rejects_symlinked_skill_files(tmp_path):
    project = tmp_path / "project"
    skill = project / "skills" / "unsafe"
    skill.mkdir(parents=True)
    external = tmp_path / "external.md"
    external.write_text("# External", encoding="utf-8")
    try:
        (skill / "SKILL.md").symlink_to(external)
    except OSError:
        pytest.skip("symlinks are not available on this runner")

    with pytest.raises(SkillInventoryError, match="must not be a symlink"):
        scan_skills(project)


def test_skill_inventory_rejects_symlinked_discovery_root(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    external = tmp_path / "external-skills"
    external.mkdir()
    try:
        (project / "skills").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available on this runner")

    with pytest.raises(SkillInventoryError, match="discovery root must not be a symlink"):
        scan_skills(project)


def test_skill_inventory_enforces_file_and_byte_limits(tmp_path):
    project = tmp_path / "project"
    skill = project / "skills" / "large"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Large", encoding="utf-8")
    (skill / "extra.txt").write_text("x" * 32, encoding="utf-8")

    with pytest.raises(SkillInventoryError, match="max_files"):
        scan_skills(project, max_files=1)
    with pytest.raises(SkillInventoryError, match="max_bytes"):
        scan_skills(project, max_bytes=10)


def test_inventory_output_must_be_outside_project_root(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with pytest.raises(SkillInventoryError, match="outside the scanned project root"):
        write_inventory(project, project / "skill-inventory.json")


def test_skill_cli_scan_verify_and_status(tmp_path, capsys):
    project = tmp_path / "project"
    skill = project / "skills" / "tiny"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Tiny", encoding="utf-8")
    manifest = tmp_path / "skill-inventory.json"

    assert main([
        "skill", "scan", "--root", str(project), "--output", str(manifest)
    ]) == 0
    scanned = json.loads(capsys.readouterr().out)
    assert scanned["skill_count"] == 1

    assert main([
        "skill", "verify", "--root", str(project), "--manifest", str(manifest)
    ]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["valid"] is True

    assert main(["skill", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["default_trust_status"] == "Unreviewed"
    assert status["execution"] == "disabled"
    assert status["skill_permissions"] == "cannot_grant_permissions"


def test_skill_cli_returns_nonzero_on_inventory_drift(tmp_path, capsys):
    project = tmp_path / "project"
    skill = project / "skills" / "tiny"
    skill.mkdir(parents=True)
    source = skill / "SKILL.md"
    source.write_text("# Tiny", encoding="utf-8")
    manifest = tmp_path / "skill-inventory.json"
    write_inventory(project, manifest)
    source.write_text("# Changed", encoding="utf-8")

    assert main([
        "skill", "verify", "--root", str(project), "--manifest", str(manifest)
    ]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is False



def test_inventory_output_rejects_dangling_symlink(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    output = tmp_path / "inventory.json"
    try:
        output.symlink_to(tmp_path / "missing-target.json")
    except OSError:
        pytest.skip("symlinks are not available on this runner")

    with pytest.raises(SkillInventoryError, match="must not be a symlink"):
        write_inventory(project, output)



def test_missing_skill_md_is_reported_as_invalid_directory(tmp_path):
    project = tmp_path / "project"
    (project / "skills" / "folder-without-manifest").mkdir(parents=True)

    report = scan_skills(project)
    assert report["status"] == "invalid_skill_directories"
    assert report["skill_count"] == 0
    assert report["findings"][0]["code"] == "missing_skill_md"


def test_inventory_verification_detects_new_invalid_skill_directory(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    manifest = tmp_path / "inventory.json"
    write_inventory(project, manifest)
    (project / "skills" / "broken").mkdir(parents=True)

    result = verify_inventory(project, manifest)
    assert result["valid"] is False
    assert "status" in result["changed_fields"]
    assert "findings" in result["changed_fields"]


def test_inventory_verifier_rejects_symlink_manifest(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    actual = tmp_path / "actual.json"
    actual.write_text("{}", encoding="utf-8")
    link = tmp_path / "linked.json"
    try:
        link.symlink_to(actual)
    except OSError:
        pytest.skip("symlinks are not available on this runner")

    with pytest.raises(SkillInventoryError, match="manifest must not be a symlink"):
        verify_inventory(project, link)
