import hashlib
import io
import os
import tarfile
from pathlib import Path

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.workspace import WorkspaceSnapshotBuilder, WorkspaceSnapshotError


def builder(tmp_path, **kwargs):
    store = ArtifactStore(tmp_path / "artifacts", max_artifact_bytes=1024 * 1024)
    return WorkspaceSnapshotBuilder(store, allowed_root=tmp_path, **kwargs), store


def test_snapshot_is_deterministic_and_contains_manifest(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "README.md").write_text("hello", encoding="utf-8")
    (root / "run.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    (root / "run.sh").chmod(0o755)

    snapshot_builder, store = builder(tmp_path)
    first = snapshot_builder.build(root)
    os.utime(root / "README.md", (100, 100))
    second = snapshot_builder.build(root)

    assert first.artifact_digest == second.artifact_digest
    assert first.manifest_digest == second.manifest_digest
    assert first.file_count == 2
    assert first.excluded_count == 0

    archive = store.get_bytes(first.artifact_digest)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        assert tar.getnames() == [
            "README.md",
            "run.sh",
            "__software_factory__/manifest.json",
        ]
        manifest = tar.extractfile("__software_factory__/manifest.json").read()
        assert hashlib.sha256(manifest).hexdigest() == first.manifest_digest


def test_snapshot_excludes_git_dependencies_env_and_secret_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_text("print('safe')", encoding="utf-8")
    for directory in (".git", "vendor", "node_modules", ".venv", ".aws", "secrets"):
        (root / directory).mkdir()
        (root / directory / "hidden.txt").write_text("not included", encoding="utf-8")
    (root / ".env").write_text("TOKEN=secret", encoding="utf-8")
    (root / ".env.production").write_text("TOKEN=secret", encoding="utf-8")
    (root / "private.pem").write_text("private key", encoding="utf-8")
    (root / "local.sqlite3").write_bytes(b"database")
    (root / "app.log").write_text("log", encoding="utf-8")

    snapshot_builder, store = builder(tmp_path)
    snapshot = snapshot_builder.build(root)
    archive = store.get_bytes(snapshot.artifact_digest)

    with tarfile.open(fileobj=__import__("io").BytesIO(archive), mode="r:gz") as tar:
        names = tar.getnames()
    assert names == ["app.py", "__software_factory__/manifest.json"]
    assert snapshot.excluded_count >= 10


def test_snapshot_rejects_symlinks_and_hardlinks(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (root / "escape").symlink_to(outside)

    snapshot_builder, _ = builder(tmp_path)
    with pytest.raises(WorkspaceSnapshotError, match="symlink"):
        snapshot_builder.build(root)

    (root / "escape").unlink()
    source = root / "source.txt"
    source.write_text("same inode", encoding="utf-8")
    hardlink = root / "hardlink.txt"
    os.link(source, hardlink)
    with pytest.raises(WorkspaceSnapshotError, match="hardlink"):
        snapshot_builder.build(root)


def test_snapshot_rejects_special_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    fifo = root / "pipe"
    os.mkfifo(fifo)
    snapshot_builder, _ = builder(tmp_path)
    with pytest.raises(WorkspaceSnapshotError, match="non-regular"):
        snapshot_builder.build(root)


def test_snapshot_enforces_file_total_and_archive_limits(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.txt").write_text("12345", encoding="utf-8")
    (root / "b.txt").write_text("67890", encoding="utf-8")

    snapshot_builder, _ = builder(tmp_path, max_total_bytes=8, max_file_bytes=8)
    with pytest.raises(WorkspaceSnapshotError, match="total uncompressed"):
        snapshot_builder.build(root)

    snapshot_builder, _ = builder(tmp_path, max_total_bytes=100, max_file_bytes=8, max_archive_bytes=100)
    with pytest.raises(WorkspaceSnapshotError, match="archive exceeds"):
        snapshot_builder.build(root)


def test_snapshot_rejects_reserved_paths_and_unsafe_excludes(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "__software_factory__").mkdir()
    (root / "__software_factory__" / "manifest.json").write_text("forged", encoding="utf-8")
    snapshot_builder, _ = builder(tmp_path)
    with pytest.raises(WorkspaceSnapshotError, match="reserved"):
        snapshot_builder.build(root)

    with pytest.raises(WorkspaceSnapshotError, match="unsafe additional exclude"):
        WorkspaceSnapshotBuilder(
            ArtifactStore(tmp_path / "other"),
            allowed_root=tmp_path,
            additional_excludes=["../outside"],
        )


def test_snapshot_supports_additional_project_policy_excludes(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "README.md").write_text("docs", encoding="utf-8")
    (root / "customer-data.csv").write_text("private", encoding="utf-8")

    snapshot_builder, store = builder(tmp_path, additional_excludes=["customer-data.csv"])
    snapshot = snapshot_builder.build(root)
    archive = store.get_bytes(snapshot.artifact_digest)
    with tarfile.open(fileobj=__import__("io").BytesIO(archive), mode="r:gz") as tar:
        assert tar.getnames() == ["README.md", "__software_factory__/manifest.json"]
    assert snapshot.excluded_count == 1


def test_snapshot_rejects_root_and_parent_symlink_paths(tmp_path):
    real_root = tmp_path / "real"
    real_root.mkdir()
    (real_root / "app.py").write_text("print('ok')", encoding="utf-8")
    root_link = tmp_path / "root-link"
    root_link.symlink_to(real_root, target_is_directory=True)

    snapshot_builder, _ = builder(tmp_path)
    with pytest.raises(WorkspaceSnapshotError, match="symlinks"):
        snapshot_builder.build(root_link)

    parent_link = tmp_path / "parent-link"
    parent_link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(WorkspaceSnapshotError, match="symlinks"):
        snapshot_builder.build(parent_link / "real")


def test_snapshot_excludes_additional_credential_file_patterns(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "main.py").write_text("print('ok')", encoding="utf-8")
    (root / "prod.env").write_text("TOKEN=secret", encoding="utf-8")
    (root / ".npmrc").write_text("//registry.example/:_authToken=secret", encoding="utf-8")
    (root / "local.settings.json").write_text('{"Values":{"SECRET":"x"}}', encoding="utf-8")

    snapshot_builder, store = builder(tmp_path)
    snapshot = snapshot_builder.build(root)
    archive = store.get_bytes(snapshot.artifact_digest)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        assert tar.getnames() == ["main.py", "__software_factory__/manifest.json"]
    assert snapshot.excluded_count == 3


def test_snapshot_enforces_file_count_and_per_file_limits(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "one.txt").write_text("123", encoding="utf-8")
    (root / "two.txt").write_text("456", encoding="utf-8")

    snapshot_builder, _ = builder(tmp_path, max_files=1)
    with pytest.raises(WorkspaceSnapshotError, match="maximum file count"):
        snapshot_builder.build(root)

    snapshot_builder, _ = builder(tmp_path, max_file_bytes=2, max_total_bytes=20)
    with pytest.raises(WorkspaceSnapshotError, match="per-file limit"):
        snapshot_builder.build(root)


def test_snapshot_rejects_string_instead_of_exclude_path_list(tmp_path):
    with pytest.raises(WorkspaceSnapshotError, match="additional_excludes must be an iterable"):
        WorkspaceSnapshotBuilder(
            ArtifactStore(tmp_path / "other"),
            allowed_root=tmp_path,
            additional_excludes="secrets",
        )


def test_snapshot_rejects_root_outside_allowed_workspace(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "app.py").write_text("print('outside')", encoding="utf-8")

    store = ArtifactStore(tmp_path / "artifacts")
    snapshot_builder = WorkspaceSnapshotBuilder(store, allowed_root=allowed)
    with pytest.raises(WorkspaceSnapshotError, match="outside the configured allowed_root"):
        snapshot_builder.build(outside)


def test_snapshot_rejects_filesystem_root_as_allowed_root(tmp_path):
    with pytest.raises(WorkspaceSnapshotError, match="filesystem root"):
        WorkspaceSnapshotBuilder(
            ArtifactStore(tmp_path / "artifacts"),
            allowed_root="/",
        )


def test_snapshot_excludes_laravel_runtime_storage_and_storage_symlink(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.php").write_text("<?php echo 'ok';", encoding="utf-8")
    (root / "storage").mkdir()
    (root / "storage" / "app").mkdir()
    (root / "storage" / "app" / "private.txt").write_text("user data", encoding="utf-8")
    (root / "bootstrap").mkdir()
    (root / "bootstrap" / "cache").mkdir()
    (root / "bootstrap" / "cache" / "config.php").write_text("cached", encoding="utf-8")
    (root / "public").mkdir()
    (root / "public" / "storage").symlink_to(
        root / "storage" / "app",
        target_is_directory=True,
    )

    snapshot_builder, store = builder(tmp_path)
    snapshot = snapshot_builder.build(root)
    archive = store.get_bytes(snapshot.artifact_digest)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        assert tar.getnames() == ["app.php", "__software_factory__/manifest.json"]
    assert snapshot.excluded_count == 3


def test_snapshot_manifest_and_tar_order_are_globally_canonical(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "a").mkdir()
    (root / "a" / "z.txt").write_text("nested", encoding="utf-8")
    (root / "a.txt").write_text("root", encoding="utf-8")

    snapshot_builder, store = builder(tmp_path)
    snapshot = snapshot_builder.build(root)
    archive = store.get_bytes(snapshot.artifact_digest)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        assert tar.getnames() == [
            "a.txt",
            "a/z.txt",
            "__software_factory__/manifest.json",
        ]


def test_snapshot_exposes_bounded_dispatch_descriptor(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "README.md").write_text("snapshot", encoding="utf-8")
    snapshot_builder, _ = builder(tmp_path)
    snapshot = snapshot_builder.build(root)

    descriptor = snapshot.to_dispatch_descriptor()
    assert descriptor == {
        "artifact_digest": snapshot.artifact_digest,
        "manifest_digest": snapshot.manifest_digest,
        "archive_size_bytes": snapshot.archive_size_bytes,
        "file_count": snapshot.file_count,
        "uncompressed_size_bytes": snapshot.uncompressed_size_bytes,
    }


def test_snapshot_builder_cannot_exceed_dispatch_v1_artifact_limits(tmp_path):
    with pytest.raises(WorkspaceSnapshotError, match="max_files cannot exceed"):
        builder(tmp_path, max_files=20_001)
    with pytest.raises(WorkspaceSnapshotError, match="max_file_bytes cannot exceed"):
        builder(tmp_path, max_file_bytes=10 * 1024 * 1024 + 1)
    with pytest.raises(WorkspaceSnapshotError, match="max_total_bytes cannot exceed"):
        builder(tmp_path, max_total_bytes=100 * 1024 * 1024 + 1)
    large_store = ArtifactStore(tmp_path / "large-artifacts", max_artifact_bytes=64 * 1024 * 1024)
    with pytest.raises(WorkspaceSnapshotError, match="max_archive_bytes cannot exceed"):
        WorkspaceSnapshotBuilder(
            large_store,
            allowed_root=tmp_path,
            max_archive_bytes=25 * 1024 * 1024 + 1,
        )


def test_verify_workspace_artifact_checks_content_and_manifest_reference(tmp_path):
    from software_factory.workspace import verify_workspace_artifact

    root = tmp_path / "project"
    root.mkdir()
    (root / "main.py").write_text("print('verified')", encoding="utf-8")
    snapshot_builder, store = builder(tmp_path)
    snapshot = snapshot_builder.build(root)

    archive = verify_workspace_artifact(store, snapshot.to_dispatch_descriptor())
    assert archive == store.get_bytes(snapshot.artifact_digest)


def test_verify_workspace_artifact_rejects_descriptor_mismatch_and_missing_blob(tmp_path):
    from software_factory.workspace import verify_workspace_artifact

    root = tmp_path / "project"
    root.mkdir()
    (root / "main.py").write_text("print('verified')", encoding="utf-8")
    snapshot_builder, store = builder(tmp_path)
    snapshot = snapshot_builder.build(root)
    descriptor = snapshot.to_dispatch_descriptor()

    with pytest.raises(WorkspaceSnapshotError, match="archive size"):
        verify_workspace_artifact(store, dict(descriptor, archive_size_bytes=descriptor["archive_size_bytes"] + 1))
    with pytest.raises(WorkspaceSnapshotError, match="manifest digest"):
        verify_workspace_artifact(store, dict(descriptor, manifest_digest="0" * 64))

    empty_store = ArtifactStore(tmp_path / "empty")
    with pytest.raises(WorkspaceSnapshotError, match="missing or failed"):
        verify_workspace_artifact(empty_store, descriptor)


def test_snapshot_rejects_drive_prefixed_top_level_paths(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "C:unexpected.txt").write_text("unsafe", encoding="utf-8")
    snapshot_builder, _ = builder(tmp_path)
    with pytest.raises(WorkspaceSnapshotError, match="unsafe path"):
        snapshot_builder.build(root)


def test_snapshot_source_revision_is_bound_to_manifest_dispatch_and_extraction(tmp_path):
    from software_factory.workspace import verify_workspace_artifact
    from software_factory.workspace_extract import safe_extract_workspace_archive

    root = tmp_path / "project"
    root.mkdir()
    (root / "main.py").write_text("print('commit-bound')", encoding="utf-8")
    source_revision = "a" * 40
    snapshot_builder, store = builder(tmp_path)
    snapshot = snapshot_builder.build(root, source_revision=source_revision)
    descriptor = snapshot.to_dispatch_descriptor()

    assert descriptor["source_revision"] == source_revision
    archive = verify_workspace_artifact(store, descriptor)
    destination = tmp_path / "workspace-from-commit"
    result = safe_extract_workspace_archive(
        archive,
        destination,
        expected_archive_digest=snapshot.artifact_digest,
        expected_manifest_digest=snapshot.manifest_digest,
        expected_source_revision=source_revision,
    )
    assert result.source_revision == source_revision

    with pytest.raises(WorkspaceSnapshotError, match="source_revision"):
        snapshot_builder.build(root, source_revision="not-a-commit")


def test_verify_workspace_artifact_rejects_source_revision_mismatch(tmp_path):
    from software_factory.workspace import verify_workspace_artifact

    root = tmp_path / "project"
    root.mkdir()
    (root / "main.py").write_text("print('revision')", encoding="utf-8")
    snapshot_builder, store = builder(tmp_path)
    snapshot = snapshot_builder.build(root, source_revision="b" * 40)
    descriptor = snapshot.to_dispatch_descriptor()

    with pytest.raises(WorkspaceSnapshotError, match="source revision"):
        verify_workspace_artifact(store, dict(descriptor, source_revision="c" * 40))


def test_workspace_builder_rejects_symlinked_allowed_staging_roots(tmp_path):
    real_root = tmp_path / "real-root"
    real_root.mkdir()
    direct_link = tmp_path / "direct-link"
    direct_link.symlink_to(real_root, target_is_directory=True)
    store = ArtifactStore(tmp_path / "artifacts")

    with pytest.raises(WorkspaceSnapshotError, match="allowed_root cannot be opened"):
        WorkspaceSnapshotBuilder(store, allowed_root=direct_link).assert_allowed_root()

    parent_link = tmp_path / "parent-link"
    parent_link.symlink_to(tmp_path, target_is_directory=True)
    linked_child = parent_link / "real-root"
    with pytest.raises(WorkspaceSnapshotError, match="allowed_root cannot be opened"):
        WorkspaceSnapshotBuilder(store, allowed_root=linked_child).assert_allowed_root()
