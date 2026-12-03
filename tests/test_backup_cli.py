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
    ArtifactStore(artifact_root).put_bytes(b"backup CLI artifact")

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
    assert restored_store.get_bytes(
        ArtifactStore(artifact_root).put_bytes(b"backup CLI artifact")["digest"]
    ) == b"backup CLI artifact"
