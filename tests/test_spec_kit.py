import pytest

from software_factory.spec_kit import (
    SPEC_KIT_COMMIT,
    SPEC_KIT_VERSION,
    SpecKitInventoryError,
    inventory_scaffold,
    verify_inventory,
)


def _scaffold(root):
    (root / ".specify" / "memory").mkdir(parents=True)
    (root / ".specify" / "templates").mkdir(parents=True)
    (root / ".specify" / "integrations").mkdir(parents=True)
    (root / ".specify" / "workflows" / "speckit").mkdir(parents=True)
    (root / ".github" / "skills" / "speckit-implement").mkdir(parents=True)
    (root / ".specify" / "memory" / "constitution.md").write_text("# Constitution", encoding="utf-8")
    (root / ".specify" / "templates" / "spec-template.md").write_text("# Spec", encoding="utf-8")
    (root / ".specify" / "integrations" / "copilot.manifest.json").write_text("{}", encoding="utf-8")
    (root / ".specify" / "workflows" / "speckit" / "workflow.yml").write_text("stages: []", encoding="utf-8")
    (root / ".github" / "skills" / "speckit-implement" / "SKILL.md").write_text(
        "Unreviewed instructions; never execute.", encoding="utf-8"
    )


def test_inventory_is_pinned_read_only_and_classifies_generated_content(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    _scaffold(root)

    report = inventory_scaffold(root)

    assert report["source"] == {
        "name": "github/spec-kit",
        "version": SPEC_KIT_VERSION,
        "commit": SPEC_KIT_COMMIT,
        "provenance_verified": False,
    }
    assert report["file_count"] == 5
    classifications = {item["path"]: item["classification"] for item in report["files"]}
    assert classifications[".specify/memory/constitution.md"] == "factory_review_required"
    assert classifications[".specify/templates/spec-template.md"] == "factory_review_required"
    assert classifications[".specify/integrations/copilot.manifest.json"] == "metadata_review_required"
    assert classifications[".github/skills/speckit-implement/SKILL.md"] == "excluded_unreviewed"
    assert all(item["adopted"] is False for item in report["files"])
    assert report["adoption"] == "disabled_review_required"
    assert report["execution_performed"] is False
    assert report["network_requests_performed"] is False
    assert report["files_written"] is False


def test_inventory_rejects_unpinned_source_claims(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()

    with pytest.raises(SpecKitInventoryError, match="does not match the pinned"):
        inventory_scaffold(root, source_version="latest")


def test_inventory_detects_content_and_tree_drift(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    _scaffold(root)
    manifest = inventory_scaffold(root)

    assert verify_inventory(root, manifest)["valid"] is True
    (root / ".specify" / "templates" / "spec-template.md").write_text("# Changed", encoding="utf-8")
    report = verify_inventory(root, manifest)
    assert report["valid"] is False
    assert report["changed_fields"] == ["total_bytes", "files"]


def test_inventory_rejects_symlinked_files_and_directories(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    external = tmp_path / "external.txt"
    external.write_text("outside", encoding="utf-8")
    try:
        (root / "linked.txt").symlink_to(external)
    except OSError:
        pytest.skip("symlinks are not available on this runner")

    with pytest.raises(SpecKitInventoryError, match="symlink file"):
        inventory_scaffold(root)


def test_inventory_rejects_symlink_root(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    link = tmp_path / "linked"
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available on this runner")

    with pytest.raises(SpecKitInventoryError, match="root must not be a symlink"):
        inventory_scaffold(link)


def test_inventory_enforces_file_count_and_byte_limits(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    _scaffold(root)

    with pytest.raises(SpecKitInventoryError, match="max_files"):
        inventory_scaffold(root, max_files=1)
    with pytest.raises(SpecKitInventoryError, match="max_file_bytes"):
        inventory_scaffold(root, max_file_bytes=4)
    with pytest.raises(SpecKitInventoryError, match="max_total_bytes"):
        inventory_scaffold(root, max_total_bytes=10)


def test_inventory_rejects_invalid_limits(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    with pytest.raises(SpecKitInventoryError, match="max_files"):
        inventory_scaffold(root, max_files=True)


def test_inventory_rejects_symlinked_directories(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    try:
        (root / "linked-dir").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available on this runner")

    with pytest.raises(SpecKitInventoryError, match="symlink directory"):
        inventory_scaffold(root)


def test_inventory_verifier_detects_tampered_adoption_policy(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    _scaffold(root)
    manifest = inventory_scaffold(root)
    manifest["adoption"] = "enabled"

    report = verify_inventory(root, manifest)

    assert report["valid"] is False
    assert report["changed_fields"] == ["adoption"]


def test_inventory_verifier_rejects_unknown_manifest_fields(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    manifest = inventory_scaffold(root)
    manifest["trusted"] = True

    report = verify_inventory(root, manifest)

    assert report["valid"] is False
    assert report["changed_fields"] == ["trusted"]
