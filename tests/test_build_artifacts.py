from __future__ import annotations

import json

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.build_artifacts import (
    BuildArtifactError,
    materialize_static_build_artifact,
    validate_static_build_tree,
)
from software_factory.cli import main
from software_factory.workspace import WorkspaceSnapshotBuilder


SOURCE_REPOSITORY = "Ahmeddakhli/TransitX"
SOURCE_REVISION = "b" * 40


def _fixture(tmp_path, *, include_index=True, output_directory="dist"):
    output = tmp_path / "build-output"
    output.mkdir()
    if include_index:
        (output / "index.html").write_text("<html>built</html>", encoding="utf-8")
    (output / "assets").mkdir()
    (output / "assets" / "app.js").write_text("console.log('built');", encoding="utf-8")

    archive_source_store = ArtifactStore(tmp_path / "archive-source")
    snapshot = WorkspaceSnapshotBuilder(
        archive_source_store, allowed_root=tmp_path
    ).build(
        output,
        source_revision=SOURCE_REVISION,
        source_repository=SOURCE_REPOSITORY,
    )
    archive = archive_source_store.get_bytes(snapshot.artifact_digest)

    store = ArtifactStore(tmp_path / "factory-artifacts")
    archive_record = store.put_bytes(archive)
    descriptor = {
        "schema_version": 1,
        "format": "software-factory-static-build",
        "profile": "static_spa",
        "output_directory": output_directory,
        "archive_digest": archive_record["digest"],
        "manifest_digest": snapshot.manifest_digest,
        "file_count": snapshot.file_count,
        "source_repository": SOURCE_REPOSITORY,
        "source_revision": SOURCE_REVISION,
        "entrypoint": "index.html",
    }
    descriptor_record = store.put_bytes(
        json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    return store, descriptor_record["digest"], descriptor


def test_materialize_static_build_artifact_verifies_and_extracts_content(tmp_path):
    store, descriptor_digest, descriptor = _fixture(tmp_path)
    destination = tmp_path / "materialized"

    result = materialize_static_build_artifact(store, descriptor_digest, destination)

    assert result["materialized"] is True
    assert result["descriptor_digest"] == descriptor_digest
    assert result["archive_digest"] == descriptor["archive_digest"]
    assert (destination / "index.html").read_text(encoding="utf-8") == "<html>built</html>"
    assert (destination / "assets" / "app.js").is_file()


def test_materialize_static_build_artifact_rejects_missing_root_index_without_creating_target(tmp_path):
    store, descriptor_digest, _ = _fixture(tmp_path, include_index=False)
    destination = tmp_path / "materialized"

    with pytest.raises(BuildArtifactError, match="regular root index.html"):
        materialize_static_build_artifact(store, descriptor_digest, destination)

    assert not destination.exists()


@pytest.mark.parametrize("output_directory", ["../secrets", "secrets", ".env/build"])
def test_materialize_static_build_artifact_rejects_protected_descriptor_path(tmp_path, output_directory):
    store, _, descriptor = _fixture(tmp_path, output_directory="dist")
    invalid = dict(descriptor)
    invalid["output_directory"] = output_directory
    descriptor_digest = store.put_bytes(
        json.dumps(invalid, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )["digest"]

    with pytest.raises(BuildArtifactError, match="output directory"):
        materialize_static_build_artifact(store, descriptor_digest, tmp_path / "materialized")


def test_materialize_static_build_artifact_rejects_source_provenance_mismatch(tmp_path):
    store, _, descriptor = _fixture(tmp_path)
    invalid = dict(descriptor)
    invalid["source_revision"] = "c" * 40
    descriptor_digest = store.put_bytes(
        json.dumps(invalid, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )["digest"]

    with pytest.raises(ValueError, match="source revision"):
        materialize_static_build_artifact(store, descriptor_digest, tmp_path / "materialized")


def test_materialize_static_build_artifact_never_overwrites_existing_directory(tmp_path):
    store, descriptor_digest, _ = _fixture(tmp_path)
    destination = tmp_path / "existing"
    destination.mkdir()
    (destination / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(BuildArtifactError, match="new directory"):
        materialize_static_build_artifact(store, descriptor_digest, destination)

    assert (destination / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("sensitive_path", [".env", ".env.production", "secrets/token.json", ".aws/credentials", "private.key", "logs/app.log"])
def test_static_build_tree_rejects_sensitive_files(tmp_path, sensitive_path):
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text("<html>safe</html>", encoding="utf-8")
    target = root / sensitive_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("must not leave the sandbox", encoding="utf-8")

    with pytest.raises(BuildArtifactError, match="protected"):
        validate_static_build_tree(root)


def test_artifact_materialize_build_cli_command(tmp_path, monkeypatch, capsys):
    store, descriptor_digest, _ = _fixture(tmp_path)
    monkeypatch.chdir(tmp_path)

    assert main([
        "artifact",
        "materialize-build",
        "--root", str(tmp_path / "factory-artifacts"),
        "--descriptor-digest", descriptor_digest,
        "--destination", "cli-output",
    ]) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["materialized"] is True
    assert (tmp_path / "cli-output" / "index.html").is_file()
