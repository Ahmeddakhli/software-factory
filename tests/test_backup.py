from __future__ import annotations

import os
import hashlib
import json
import secrets
import tarfile
from io import BytesIO
import sqlite3

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.backup import (
    BackupError,
    create_backup,
    create_backup_key,
    restore_backup,
    run_backup_restore_drill,
)
from software_factory.db import SCHEMA_VERSION, connect


def _factory_fixture(tmp_path):
    database = tmp_path / "factory.sqlite3"
    connection = connect(database)
    connection.execute(
        "INSERT INTO projects(project_id, name, repository, created_at) VALUES (?, ?, ?, ?)",
        ("project-1", "Fixture project", "example/project", "2026-12-03T00:00:00Z"),
    )
    connection.commit()
    connection.close()

    artifact_root = tmp_path / "artifacts"
    store = ArtifactStore(artifact_root)
    artifact = store.put_bytes(b"verified immutable artifact")
    return database, artifact_root, artifact["digest"]


def _backup(tmp_path, database, artifact_root):
    key_path = tmp_path / "backup-key.bin"
    backup_path = tmp_path / "factory.sfb"
    create_backup_key(key_path)
    result = create_backup(database, artifact_root, backup_path, key_path)
    return key_path, backup_path, result


def test_encrypted_backup_restores_database_and_artifacts_to_fresh_directory(tmp_path):
    database, artifact_root, digest = _factory_fixture(tmp_path)
    key, backup, result = _backup(tmp_path, database, artifact_root)

    assert result["encrypted"] is True
    assert result["cipher"] == "AES-256-GCM"
    assert backup.read_bytes().startswith(b"SFBK\x02")

    restored = restore_backup(backup, key, tmp_path / "restored")
    restored_db = sqlite3.connect(restored["database_path"])
    try:
        assert restored_db.execute(
            "SELECT name FROM projects WHERE project_id = 'project-1'"
        ).fetchone() == ("Fixture project",)
        assert restored_db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert restored_db.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        restored_db.close()

    restored_store = ArtifactStore(tmp_path / "restored" / "artifacts")
    assert restored_store.get_bytes(digest) == b"verified immutable artifact"
    assert restored["active_factory_overwritten"] is False


def test_wrong_key_is_rejected_without_creating_restore_destination(tmp_path):
    database, artifact_root, _ = _factory_fixture(tmp_path)
    key, backup, _ = _backup(tmp_path, database, artifact_root)
    wrong_key = tmp_path / "wrong-key.bin"
    create_backup_key(wrong_key)

    with pytest.raises(BackupError, match="authentication failed"):
        restore_backup(backup, wrong_key, tmp_path / "wrong-restore")
    assert not (tmp_path / "wrong-restore").exists()


def test_modified_ciphertext_is_rejected(tmp_path):
    database, artifact_root, _ = _factory_fixture(tmp_path)
    key, backup, _ = _backup(tmp_path, database, artifact_root)
    modified = bytearray(backup.read_bytes())
    modified[-1] ^= 0x01
    tampered = tmp_path / "tampered.sfb"
    tampered.write_bytes(modified)

    with pytest.raises(BackupError, match="authentication failed"):
        restore_backup(tampered, key, tmp_path / "tampered-restore")


def test_backup_refuses_to_overwrite_existing_output(tmp_path):
    database, artifact_root, _ = _factory_fixture(tmp_path)
    key, backup, _ = _backup(tmp_path, database, artifact_root)
    with pytest.raises(BackupError, match="new file"):
        create_backup(database, artifact_root, backup, key)


def test_restore_refuses_to_overwrite_existing_directory(tmp_path):
    database, artifact_root, _ = _factory_fixture(tmp_path)
    key, backup, _ = _backup(tmp_path, database, artifact_root)
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(BackupError, match="new directory"):
        restore_backup(backup, key, existing)


def test_backup_key_is_not_overwritten(tmp_path):
    key = tmp_path / "backup-key.bin"
    create_backup_key(key)
    original = key.read_bytes()
    with pytest.raises(BackupError, match="already exists"):
        create_backup_key(key)
    assert key.read_bytes() == original


@pytest.mark.skipif(os.name != "posix", reason="POSIX file mode check")
def test_backup_rejects_group_or_world_readable_key(tmp_path):
    database, artifact_root, _ = _factory_fixture(tmp_path)
    key = tmp_path / "backup-key.bin"
    create_backup_key(key)
    key.chmod(0o644)
    with pytest.raises(BackupError, match="owner-only"):
        create_backup(database, artifact_root, tmp_path / "backup.sfb", key)


def test_backup_rejects_corrupted_content_addressed_artifact(tmp_path):
    database, artifact_root, digest = _factory_fixture(tmp_path)
    artifact = artifact_root / "sha256" / digest[:2] / digest
    artifact.write_bytes(b"tampered")
    key = tmp_path / "backup-key.bin"
    create_backup_key(key)

    with pytest.raises(BackupError, match="does not match"):
        create_backup(database, artifact_root, tmp_path / "backup.sfb", key)


def test_restore_rejects_missing_key_file(tmp_path):
    database, artifact_root, _ = _factory_fixture(tmp_path)
    key, backup, _ = _backup(tmp_path, database, artifact_root)
    key.unlink()
    with pytest.raises(BackupError, match="regular"):
        restore_backup(backup, key, tmp_path / "restore")



def test_restore_remains_compatible_with_legacy_v1_gzip_backups(tmp_path):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    database, artifact_root, digest = _factory_fixture(tmp_path)
    key_path = tmp_path / "legacy-key.bin"
    create_backup_key(key_path)
    database_bytes = database.read_bytes()
    artifact_path = artifact_root / "sha256" / digest[:2] / digest
    artifact_bytes = artifact_path.read_bytes()
    manifest = {
        "format": "software-factory-full-backup",
        "manifest_version": 1,
        "created_at": "2026-12-03T00:00:00+00:00",
        "database_schema_version": SCHEMA_VERSION,
        "entries": [
            {
                "path": "database.sqlite3",
                "sha256": hashlib.sha256(database_bytes).hexdigest(),
                "size_bytes": len(database_bytes),
            },
            {
                "path": f"artifacts/sha256/{digest[:2]}/{digest}",
                "sha256": hashlib.sha256(artifact_bytes).hexdigest(),
                "size_bytes": len(artifact_bytes),
            },
        ],
    }
    archive_buffer = BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
        for name, data in [
            ("database.sqlite3", database_bytes),
            (f"artifacts/sha256/{digest[:2]}/{digest}", artifact_bytes),
            ("manifest.json", json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o600
            archive.addfile(info, BytesIO(data))
    magic = b"SFBK\x01"
    nonce = secrets.token_bytes(12)
    legacy_file = tmp_path / "legacy-v1.sfb"
    legacy_file.write_bytes(
        magic + nonce + AESGCM(key_path.read_bytes()).encrypt(
            nonce, archive_buffer.getvalue(), magic
        )
    )

    restored = restore_backup(legacy_file, key_path, tmp_path / "legacy-restored")
    restored_store = ArtifactStore(tmp_path / "legacy-restored" / "artifacts")
    assert restored["restored"] is True
    assert restored_store.get_bytes(digest) == b"verified immutable artifact"



def test_backup_rejects_symlinked_artifact_entries(tmp_path):
    database, artifact_root, digest = _factory_fixture(tmp_path)
    artifact = artifact_root / "sha256" / digest[:2] / digest
    outside = tmp_path / "outside.bin"
    outside.write_bytes(artifact.read_bytes())
    artifact.unlink()
    artifact.symlink_to(outside)
    key = tmp_path / "backup-key.bin"
    create_backup_key(key)

    with pytest.raises(BackupError, match="non-regular or invalid artifact"):
        create_backup(database, artifact_root, tmp_path / "backup.sfb", key)


def test_restore_rejects_symlinked_backup_input(tmp_path):
    database, artifact_root, _ = _factory_fixture(tmp_path)
    key, backup, _ = _backup(tmp_path, database, artifact_root)
    outside = tmp_path / "outside-backup.sfb"
    outside.write_bytes(backup.read_bytes())
    linked = tmp_path / "linked-backup.sfb"
    linked.symlink_to(outside)

    with pytest.raises(BackupError, match="regular, non-symlink"):
        restore_backup(linked, key, tmp_path / "restore")


def test_restore_rejects_authenticated_artifact_with_mismatched_content_address(tmp_path):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    database, artifact_root, digest = _factory_fixture(tmp_path)
    key_path, backup_path, _ = _backup(tmp_path, database, artifact_root)
    encrypted = backup_path.read_bytes()
    magic = b"SFBK\x02"
    nonce = encrypted[len(magic):len(magic) + 12]
    plaintext = AESGCM(key_path.read_bytes()).decrypt(
        nonce, encrypted[len(magic) + 12:], magic
    )

    members = {}
    with tarfile.open(fileobj=BytesIO(plaintext), mode="r:") as archive:
        for member in archive.getmembers():
            stream = archive.extractfile(member)
            assert stream is not None
            members[member.name] = stream.read()

    artifact_name = f"artifacts/sha256/{digest[:2]}/{digest}"
    modified_artifact = b"authenticated bytes at the wrong content address"
    members[artifact_name] = modified_artifact
    manifest = json.loads(members["manifest.json"])
    artifact_entry = next(
        entry for entry in manifest["entries"] if entry["path"] == artifact_name
    )
    artifact_entry["sha256"] = hashlib.sha256(modified_artifact).hexdigest()
    artifact_entry["size_bytes"] = len(modified_artifact)
    members["manifest.json"] = json.dumps(
        manifest, sort_keys=True, separators=(",", ":")
    ).encode()

    archive_buffer = BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o600
            archive.addfile(info, BytesIO(data))
    tampered_plaintext = archive_buffer.getvalue()
    tampered = tmp_path / "authenticated-invalid-artifact.sfb"
    tampered.write_bytes(
        magic + nonce + AESGCM(key_path.read_bytes()).encrypt(
            nonce, tampered_plaintext, magic
        )
    )

    with pytest.raises(BackupError, match="content-addressed path"):
        restore_backup(tampered, key_path, tmp_path / "invalid-artifact-restore")
    assert not (tmp_path / "invalid-artifact-restore").exists()



def test_backup_restore_drill_round_trips_live_state_without_overwriting_it(tmp_path):
    database, artifact_root, digest = _factory_fixture(tmp_path)
    key_path = tmp_path / "backup-key.bin"
    create_backup_key(key_path)

    with connect(database) as connection:
        before_projects = connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    original_artifact = ArtifactStore(artifact_root).get_bytes(digest)

    result = run_backup_restore_drill(database, artifact_root, key_path)

    assert result["drill_passed"] is True
    assert result["restore_verified"] is True
    assert result["active_factory_overwritten"] is False
    assert result["backup_encrypted"] is True
    assert result["database_digest_match"] is True
    assert result["artifact_count"] == 1
    assert result["artifact_bytes_verified"] == len(original_artifact)
    assert result["backup_duration_seconds"] >= 0
    assert result["restore_duration_seconds"] >= 0
    assert result["temporary_backup_and_restore_removed"] is True
    assert result["rpo_measured"] is False
    assert result["offline_recovery_key_verified"] is False
    assert not (tmp_path / "drill.sfb").exists()
    with connect(database) as connection:
        after_projects = connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    assert after_projects == before_projects
    assert ArtifactStore(artifact_root).get_bytes(digest) == original_artifact


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership and mode checks")
def test_backup_key_creation_rejects_group_or_world_writable_parent(tmp_path):
    unsafe_parent = tmp_path / "shared"
    unsafe_parent.mkdir()
    unsafe_parent.chmod(0o770)

    with pytest.raises(BackupError, match="group/world writable"):
        create_backup_key(unsafe_parent / "backup-key.bin")
    assert not (unsafe_parent / "backup-key.bin").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership and mode checks")
def test_backup_key_loading_rejects_parent_that_becomes_group_or_world_writable(tmp_path):
    from software_factory.backup import _load_key

    key_parent = tmp_path / "private"
    key_parent.mkdir()
    key_path = key_parent / "backup-key.bin"
    create_backup_key(key_path)
    key_parent.chmod(0o770)

    with pytest.raises(BackupError, match="group/world writable"):
        _load_key(key_path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX file mode checks")
def test_backup_key_remains_readable_in_current_user_private_directory(tmp_path):
    from software_factory.backup import _load_key

    key_parent = tmp_path / "private-owner"
    key_parent.mkdir()
    key_path = key_parent / "backup-key.bin"
    create_backup_key(key_path)
    key_parent.chmod(0o700)

    # Keep this test deterministic without changing ownership: it proves the
    # key remains readable in an owner-only directory after creation.
    assert len(_load_key(key_path)) == 32


@pytest.mark.skipif(os.name != "posix", reason="POSIX hard-link ownership checks")
def test_backup_rejects_hardlinked_recovery_key(tmp_path):
    from software_factory.backup import _load_key

    key = tmp_path / "backup-key.bin"
    create_backup_key(key)
    second_link = tmp_path / "linked-key.bin"
    os.link(key, second_link)

    with pytest.raises(BackupError, match="additional hard links"):
        _load_key(key)
