from __future__ import annotations

import json
import os
import stat
import sqlite3

from software_factory.artifacts import ArtifactStore
from software_factory.cli import main
from software_factory import service


def test_backup_cli_keygen_create_and_restore_round_trip(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="backup-cli-project",
        name="Backup CLI fixture",
        repository="owner/backup-cli-fixture",
    )
    artifact_root = tmp_path / "artifacts"
    artifact = ArtifactStore(artifact_root).put_bytes(b"backup CLI artifact")

    key_file = tmp_path / "offline-key.bin"
    backup_file = tmp_path / "factory-backup.sfb"
    restore_dir = tmp_path / "restored"

    assert main(["backup", "keygen", "--key-file", str(key_file)]) == 0
    key_result = json.loads(capsys.readouterr().out)
    assert key_result["created"] is True
    assert key_file.stat().st_size == 32
    if os.name == "posix":
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600

    assert main([
        "--db", str(database),
        "backup", "create",
        "--artifact-store", str(artifact_root),
        "--key-file", str(key_file),
        "--output", str(backup_file),
    ]) == 0
    backup_result = json.loads(capsys.readouterr().out)
    assert backup_result["encrypted"] is True
    assert backup_result["format_version"] == 2
    assert backup_file.exists()

    assert main([
        "backup", "restore",
        "--input", str(backup_file),
        "--key-file", str(key_file),
        "--destination", str(restore_dir),
    ]) == 0
    restore_result = json.loads(capsys.readouterr().out)
    assert restore_result["restored"] is True
    assert restore_result["active_factory_overwritten"] is False

    restored_db = sqlite3.connect(restore_result["database_path"])
    try:
        assert restored_db.execute(
            "SELECT name FROM projects WHERE project_id = 'backup-cli-project'"
        ).fetchone() == ("Backup CLI fixture",)
    finally:
        restored_db.close()

    restored_store = ArtifactStore(restore_dir / "artifacts")
    assert restored_store.get_bytes(artifact["digest"]) == b"backup CLI artifact"


def test_backup_cli_drill_verifies_real_local_round_trip_without_overwriting_factory(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="backup-drill-project",
        name="Backup drill fixture",
        repository="owner/backup-drill-fixture",
    )
    artifact_root = tmp_path / "artifacts"
    artifact = ArtifactStore(artifact_root).put_bytes(b"backup drill artifact")
    key_file = tmp_path / "offline-key.bin"

    assert main(["backup", "keygen", "--key-file", str(key_file)]) == 0
    capsys.readouterr()

    assert main([
        "--db", str(database),
        "backup", "drill",
        "--artifact-store", str(artifact_root),
        "--key-file", str(key_file),
    ]) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["drill_passed"] is True
    assert result["restore_verified"] is True
    assert result["active_factory_overwritten"] is False
    assert result["database_digest_match"] is True
    assert result["artifact_count"] == 1
    assert result["artifact_bytes_verified"] == len(b"backup drill artifact")
    assert result["temporary_backup_and_restore_removed"] is True
    assert result["rpo_measured"] is False
    assert result["offline_recovery_key_verified"] is False
    assert ArtifactStore(artifact_root).get_bytes(artifact["digest"]) == b"backup drill artifact"

    connection = sqlite3.connect(database)
    try:
        assert connection.execute(
            "SELECT name FROM projects WHERE project_id = 'backup-drill-project'"
        ).fetchone() == ("Backup drill fixture",)
    finally:
        connection.close()


def test_backup_cli_drill_supports_empty_artifact_store(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    artifact_root = tmp_path / "empty-artifacts"
    artifact_root.mkdir()
    key_file = tmp_path / "offline-key.bin"

    assert main(["backup", "keygen", "--key-file", str(key_file)]) == 0
    capsys.readouterr()

    assert main([
        "--db", str(database),
        "backup", "drill",
        "--artifact-store", str(artifact_root),
        "--key-file", str(key_file),
    ]) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["drill_passed"] is True
    assert result["artifact_count"] == 0
    assert result["artifact_bytes_verified"] == 0


def test_backup_cli_verify_uses_recovery_key_and_removes_temporary_restore(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="backup-verify-project",
        name="Backup verification fixture",
        repository="owner/backup-verify-fixture",
    )
    artifact_root = tmp_path / "artifacts"
    payload = b"backup verification artifact"
    artifact = ArtifactStore(artifact_root).put_bytes(payload)
    key_file = tmp_path / "recovery-key.bin"
    backup_file = tmp_path / "factory-backup.sfb"

    assert main(["backup", "keygen", "--key-file", str(key_file)]) == 0
    capsys.readouterr()
    assert main([
        "--db", str(database),
        "backup", "create",
        "--artifact-store", str(artifact_root),
        "--key-file", str(key_file),
        "--output", str(backup_file),
    ]) == 0
    capsys.readouterr()

    assert main([
        "backup", "verify",
        "--input", str(backup_file),
        "--key-file", str(key_file),
    ]) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["backup_verified"] is True
    assert result["authentication_verified"] is True
    assert result["recovery_key_accepted"] is True
    assert result["cipher"] == "AES-256-GCM"
    assert result["artifact_count"] == 1
    assert result["artifact_bytes_verified"] == len(payload)
    assert result["active_factory_overwritten"] is False
    assert result["temporary_restore_removed"] is True
    assert result["offline_media_attested"] is False
    assert result["offline_recovery_key_verified"] is False
    assert ArtifactStore(artifact_root).get_bytes(artifact["digest"]) == payload
    connection = sqlite3.connect(database)
    try:
        assert connection.execute(
            "SELECT name FROM projects WHERE project_id = 'backup-verify-project'"
        ).fetchone() == ("Backup verification fixture",)
    finally:
        connection.close()


def test_backup_cli_verify_rejects_wrong_recovery_key(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    correct_key = tmp_path / "correct-key.bin"
    wrong_key = tmp_path / "wrong-key.bin"
    backup_file = tmp_path / "factory-backup.sfb"

    assert main(["backup", "keygen", "--key-file", str(correct_key)]) == 0
    capsys.readouterr()
    assert main(["backup", "keygen", "--key-file", str(wrong_key)]) == 0
    capsys.readouterr()
    assert main([
        "--db", str(database),
        "backup", "create",
        "--artifact-store", str(artifact_root),
        "--key-file", str(correct_key),
        "--output", str(backup_file),
    ]) == 0
    capsys.readouterr()

    assert main([
        "backup", "verify",
        "--input", str(backup_file),
        "--key-file", str(wrong_key),
    ]) == 2
    assert "authentication failed" in capsys.readouterr().err
