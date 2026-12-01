import hashlib
import io
import tarfile
from pathlib import Path

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.workspace import WorkspaceSnapshotBuilder
from software_factory.workspace_extract import (
    WorkspaceExtractionError,
    safe_extract_workspace_archive,
)


def create_snapshot(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (root / "bin").mkdir()
    (root / "bin" / "run.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (root / "bin" / "run.sh").chmod(0o755)
    store = ArtifactStore(tmp_path / "artifacts", max_artifact_bytes=1024 * 1024)
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=tmp_path).build(root)
    return store.get_bytes(snapshot.artifact_digest), snapshot


def test_safe_extractor_verifies_and_extracts_snapshot_atomically(tmp_path):
    archive_bytes, snapshot = create_snapshot(tmp_path)
    destination = tmp_path / "sandbox-workspace"

    result = safe_extract_workspace_archive(
        archive_bytes,
        destination,
        expected_archive_digest=snapshot.artifact_digest,
        expected_manifest_digest=snapshot.manifest_digest,
    )

    assert result.file_count == 2
    assert result.manifest_digest == snapshot.manifest_digest
    assert (destination / "app.py").read_text(encoding="utf-8") == "print('hello')\n"
    assert (destination / "bin" / "run.sh").stat().st_mode & 0o111
    manifest_path = destination / "__software_factory__" / "manifest.json"
    assert manifest_path.read_bytes()
    assert manifest_path.stat().st_mode & 0o222 == 0


def test_safe_extractor_rejects_archive_or_manifest_digest_mismatch(tmp_path):
    archive_bytes, snapshot = create_snapshot(tmp_path)
    destination = tmp_path / "workspace"

    with pytest.raises(WorkspaceExtractionError, match="archive digest mismatch"):
        safe_extract_workspace_archive(
            archive_bytes + b"tamper",
            destination,
            expected_archive_digest=snapshot.artifact_digest,
            expected_manifest_digest=snapshot.manifest_digest,
        )
    with pytest.raises(WorkspaceExtractionError, match="manifest digest mismatch"):
        safe_extract_workspace_archive(
            archive_bytes,
            destination,
            expected_archive_digest=snapshot.artifact_digest,
            expected_manifest_digest="0" * 64,
        )
    assert not destination.exists()


def test_safe_extractor_rejects_duplicate_and_unsafe_tar_members(tmp_path):
    digest = "0" * 64
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in ("../escape.txt",):
            info = tarfile.TarInfo(name)
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
    raw = buffer.getvalue()

    with pytest.raises(WorkspaceExtractionError):
        safe_extract_workspace_archive(
            raw,
            tmp_path / "workspace",
            expected_archive_digest=hashlib.sha256(raw).hexdigest(),
            expected_manifest_digest=digest,
        )


def test_safe_extractor_rejects_existing_destination_and_parent_symlinks(tmp_path):
    archive_bytes, snapshot = create_snapshot(tmp_path)
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(WorkspaceExtractionError, match="already exists"):
        safe_extract_workspace_archive(
            archive_bytes,
            existing,
            expected_archive_digest=snapshot.artifact_digest,
            expected_manifest_digest=snapshot.manifest_digest,
        )

    parent_link = tmp_path / "parent-link"
    parent_link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(WorkspaceExtractionError, match="without following symlinks"):
        safe_extract_workspace_archive(
            archive_bytes,
            parent_link / "workspace",
            expected_archive_digest=snapshot.artifact_digest,
            expected_manifest_digest=snapshot.manifest_digest,
        )


def test_safe_extractor_enforces_archive_and_manifest_limits(tmp_path):
    archive_bytes, snapshot = create_snapshot(tmp_path)
    with pytest.raises(WorkspaceExtractionError, match="archive exceeds"):
        safe_extract_workspace_archive(
            archive_bytes,
            tmp_path / "workspace",
            expected_archive_digest=snapshot.artifact_digest,
            expected_manifest_digest=snapshot.manifest_digest,
            max_archive_bytes=10,
        )


def test_safe_extractor_rejects_symlink_members_even_with_matching_manifest(tmp_path):
    archive_bytes, snapshot = create_snapshot(tmp_path)
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as original:
        manifest_bytes = original.extractfile("__software_factory__/manifest.json").read()
        run_script = original.extractfile("bin/run.sh").read()

    malicious = io.BytesIO()
    with tarfile.open(fileobj=malicious, mode="w:gz") as archive:
        symlink = tarfile.TarInfo("app.py")
        symlink.type = tarfile.SYMTYPE
        symlink.linkname = "/etc/passwd"
        archive.addfile(symlink)

        regular = tarfile.TarInfo("bin/run.sh")
        regular.size = len(run_script)
        regular.mode = 0o755
        archive.addfile(regular, io.BytesIO(run_script))

        manifest = tarfile.TarInfo("__software_factory__/manifest.json")
        manifest.size = len(manifest_bytes)
        manifest.mode = 0o644
        archive.addfile(manifest, io.BytesIO(manifest_bytes))

    raw = malicious.getvalue()
    with pytest.raises(WorkspaceExtractionError, match="archive member does not match"):
        safe_extract_workspace_archive(
            raw,
            tmp_path / "workspace",
            expected_archive_digest=hashlib.sha256(raw).hexdigest(),
            expected_manifest_digest=snapshot.manifest_digest,
        )


def test_safe_extractor_checks_expected_source_revision(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "app.py").write_text("print('source')", encoding="utf-8")
    store = ArtifactStore(tmp_path / "artifacts")
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=tmp_path).build(
        root, source_revision="f" * 40
    )
    archive = store.get_bytes(snapshot.artifact_digest)

    with pytest.raises(WorkspaceExtractionError, match="source revision"):
        safe_extract_workspace_archive(
            archive,
            tmp_path / "wrong-revision",
            expected_archive_digest=snapshot.artifact_digest,
            expected_manifest_digest=snapshot.manifest_digest,
            expected_source_revision="e" * 40,
        )

def test_safe_extractor_binds_expected_source_repository(tmp_path):
    root = tmp_path / "source-repository"
    root.mkdir()
    (root / "app.py").write_text("print('source')", encoding="utf-8")
    store = ArtifactStore(tmp_path / "repository-artifacts")
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=tmp_path).build(
        root, source_revision="f" * 40, source_repository="Ahmeddakhli/TransitX"
    )
    archive = store.get_bytes(snapshot.artifact_digest)

    with pytest.raises(WorkspaceExtractionError, match="source repository"):
        safe_extract_workspace_archive(
            archive,
            tmp_path / "wrong-repository",
            expected_archive_digest=snapshot.artifact_digest,
            expected_manifest_digest=snapshot.manifest_digest,
            expected_source_revision="f" * 40,
            expected_source_repository="another-owner/other-repo",
        )

    result = safe_extract_workspace_archive(
        archive,
        tmp_path / "correct-repository",
        expected_archive_digest=snapshot.artifact_digest,
        expected_manifest_digest=snapshot.manifest_digest,
        expected_source_revision="f" * 40,
        expected_source_repository="Ahmeddakhli/TransitX",
    )
    assert result.source_repository == "Ahmeddakhli/TransitX"
