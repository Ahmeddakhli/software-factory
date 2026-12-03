"""Authenticated, local-first full-instance backups for Factory state.

Backups contain a SQLite online snapshot and the complete immutable artifact store.
They are encrypted before leaving the process and restore only into a new directory.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import stat
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # pragma: no cover - exercised in minimal installations
    AESGCM = None  # type: ignore[assignment,misc]

from software_factory.db import SCHEMA_VERSION

_MAGIC_V1 = b"SFBK\x01"
_MAGIC_V2 = b"SFBK\x02"
_MAGIC = _MAGIC_V2
_KEY_BYTES = 32
_NONCE_BYTES = 12
_MAX_BACKUP_BYTES = 256 * 1024 * 1024
_MAX_DATABASE_BYTES = 64 * 1024 * 1024
_MAX_ARTIFACTS = 20_000
_MAX_ARTIFACT_BYTES = 25 * 1024 * 1024
_MAX_MANIFEST_BYTES = 8 * 1024 * 1024


class BackupError(ValueError):
    """Raised when backup or restore cannot safely complete."""


def backup_status() -> dict[str, Any]:
    """Describe backup capabilities without reading keys, databases, or the filesystem."""
    return {
        "encrypted_backup": "available",
        "format_version": 2,
        "cipher": "AES-256-GCM",
        "key_custody": "owner_managed_external_file",
        "backup_scope": "full_factory_instance",
        "restore_target": "new_directory_only",
        "operational_proof": "not_proven",
        "drill_command_available": True,
        "worker_access_to_key": False,
        "remote_upload": False,
        "reason": (
            "A disposable host-specific restore drill, RPO/RTO measurement, and "
            "separate offline recovery-key verification are still required."
        ),
    }


def _secure_key_parent(path: str | Path, *, create: bool) -> tuple[Path, int | None]:
    """Resolve and validate the key directory before opening its final component."""
    target = Path(path).expanduser()
    if not target.name or target.name in {".", ".."}:
        raise BackupError("backup key path must name a file")
    parent = target.parent
    try:
        if create:
            parent.mkdir(parents=True, exist_ok=True)
        resolved_parent = parent.resolve(strict=True)
        if not resolved_parent.is_dir():
            raise BackupError("backup key parent must be a directory")
        if os.name != "posix":
            return resolved_parent / target.name, None

        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        parent_fd = os.open(resolved_parent, directory_flags)
        metadata = os.fstat(parent_fd)
        if not stat.S_ISDIR(metadata.st_mode):
            os.close(parent_fd)
            raise BackupError("backup key parent must be a regular directory")
        if stat.S_IMODE(metadata.st_mode) & 0o022:
            os.close(parent_fd)
            raise BackupError("backup key parent must not be group/world writable")
        if hasattr(os, "geteuid") and metadata.st_uid != os.geteuid():
            os.close(parent_fd)
            raise BackupError("backup key parent must be owned by the current user")
        return resolved_parent / target.name, parent_fd
    except BackupError:
        raise
    except OSError as error:
        raise BackupError("backup key parent must be an existing, safe directory") from error


def create_backup_key(path: str | Path) -> dict[str, Any]:
    """Create a new 256-bit key in a user-owned, non-shared writable directory."""
    target, parent_fd = _secure_key_parent(path, create=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    key = secrets.token_bytes(_KEY_BYTES)
    descriptor: int | None = None
    try:
        if parent_fd is None:
            descriptor = os.open(target, flags, 0o600)
        else:
            descriptor = os.open(target.name, flags, 0o600, dir_fd=parent_fd)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = None
            stream.write(key)
            stream.flush()
            os.fsync(stream.fileno())
        if parent_fd is not None:
            os.fsync(parent_fd)
    except FileExistsError as error:
        raise BackupError("backup key path already exists") from error
    except OSError as error:
        raise BackupError("backup key could not be created safely") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if parent_fd is not None:
            os.close(parent_fd)
    return {"key_file": str(target), "key_bytes": _KEY_BYTES, "created": True}


def _load_key(path: str | Path) -> bytes:
    target, parent_fd = _secure_key_parent(path, create=False)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        try:
            descriptor = os.open(target, flags) if parent_fd is None else os.open(target.name, flags, dir_fd=parent_fd)
        except OSError as error:
            raise BackupError("backup key must be a regular, non-symlink file") from error
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                raise BackupError("backup key must be a regular, non-symlink file")
            if os.name == "posix":
                if hasattr(os, "geteuid") and metadata.st_uid != os.geteuid():
                    raise BackupError("backup key must be owned by the current user")
                if metadata.st_nlink != 1:
                    raise BackupError("backup key must not have additional hard links")
                if stat.S_IMODE(metadata.st_mode) & 0o077:
                    raise BackupError("backup key permissions must be owner-only (0600)")
            if metadata.st_size != _KEY_BYTES:
                raise BackupError("backup key must contain exactly 32 bytes")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                key = stream.read(_KEY_BYTES + 1)
            if len(key) != _KEY_BYTES:
                raise BackupError("backup key changed while being read")
            return key
        finally:
            os.close(descriptor)
    finally:
        if parent_fd is not None:
            os.close(parent_fd)
def _require_crypto() -> Any:
    if AESGCM is None:
        raise BackupError("encrypted backups require the optional 'security' extra: pip install '.[security]'")
    return AESGCM


def _read_regular_file_no_follow(path: Path, maximum_bytes: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise BackupError("input must be a regular, non-symlink file") from error
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise BackupError("input must be a regular, non-symlink file")
        if metadata.st_size > maximum_bytes:
            raise BackupError("input exceeds its configured size limit")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read(maximum_bytes + 1)
        if len(data) > maximum_bytes or len(data) != metadata.st_size:
            raise BackupError("input changed while being read or exceeds its size limit")
        return data
    finally:
        os.close(descriptor)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sqlite_snapshot(source: Path, destination: Path) -> int:
    if source.is_symlink() or not source.is_file():
        raise BackupError("Factory database must be a regular, non-symlink file")
    source_connection = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=10)
    target_connection = sqlite3.connect(destination)
    try:
        source_connection.backup(target_connection)
        integrity = target_connection.execute("PRAGMA integrity_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise BackupError("SQLite snapshot failed integrity_check")
        violations = target_connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise BackupError("SQLite snapshot contains foreign-key violations")
        row = target_connection.execute(
            "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
        ).fetchone()
        version = int(row[0])
        if version < 1 or version > SCHEMA_VERSION:
            raise BackupError("SQLite snapshot has an unsupported schema version")
        target_connection.commit()
        size = destination.stat().st_size
        if size > _MAX_DATABASE_BYTES:
            raise BackupError("Factory database exceeds the backup size limit")
        return version
    finally:
        target_connection.close()
        source_connection.close()


def _collect_artifacts(root: Path) -> list[tuple[str, bytes]]:
    if root.is_symlink() or not root.is_dir():
        raise BackupError("artifact store root must be a regular directory")
    store = root / "sha256"
    if not store.exists():
        return []
    if store.is_symlink() or not store.is_dir():
        raise BackupError("artifact store sha256 directory is unsafe")
    artifacts: list[tuple[str, bytes]] = []
    total = 0
    for prefix_dir in sorted(store.iterdir()):
        if prefix_dir.is_symlink() or not prefix_dir.is_dir() or len(prefix_dir.name) != 2:
            raise BackupError("artifact store contains an unexpected entry")
        if any(char not in "0123456789abcdef" for char in prefix_dir.name):
            raise BackupError("artifact store contains an invalid digest directory")
        for item in sorted(prefix_dir.iterdir()):
            if item.is_symlink() or not item.is_file() or len(item.name) != 64:
                raise BackupError("artifact store contains a non-regular or invalid artifact")
            digest = item.name
            if any(char not in "0123456789abcdef" for char in digest) or digest[:2] != prefix_dir.name:
                raise BackupError("artifact store contains an invalid digest path")
            if item.stat().st_size > _MAX_ARTIFACT_BYTES:
                raise BackupError("artifact exceeds the configured per-artifact backup limit")
            data = _read_regular_file_no_follow(item, _MAX_ARTIFACT_BYTES)
            if not data or _sha256(data) != digest:
                raise BackupError("artifact content does not match its content-addressed path")
            total += len(data)
            if total > _MAX_BACKUP_BYTES or len(artifacts) >= _MAX_ARTIFACTS:
                raise BackupError("artifact store exceeds the backup size or count limit")
            artifacts.append((f"artifacts/sha256/{prefix_dir.name}/{digest}", data))
    return artifacts


def create_backup(
    database_path: str | Path,
    artifact_root: str | Path,
    destination: str | Path,
    key_path: str | Path,
) -> dict[str, Any]:
    """Create an encrypted full-instance backup without changing live state."""
    crypto = _require_crypto()
    database = Path(database_path).expanduser().absolute()
    artifact_dir = Path(artifact_root).expanduser().absolute()
    output = Path(destination).expanduser().absolute()
    key_file = Path(key_path).expanduser().absolute()
    if output.exists() or output.is_symlink():
        raise BackupError("backup destination must be a new file")
    if output == database or output == key_file or output.is_relative_to(artifact_dir):
        raise BackupError("backup destination overlaps a protected source path")
    if key_file == database or key_file.is_relative_to(artifact_dir):
        raise BackupError("backup key must be separate from the database and artifact store")
    key = _load_key(key_file)
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="sf-backup-") as temporary:
        temporary_dir = Path(temporary)
        snapshot = temporary_dir / "database.sqlite3"
        schema_version = _sqlite_snapshot(database, snapshot)
        database_bytes = snapshot.read_bytes()
        entries: list[dict[str, Any]] = [{
            "path": "database.sqlite3",
            "sha256": _sha256(database_bytes),
            "size_bytes": len(database_bytes),
        }]
        artifacts = _collect_artifacts(artifact_dir)
        for name, data in artifacts:
            entries.append({"path": name, "sha256": _sha256(data), "size_bytes": len(data)})

        manifest = {
            "format": "software-factory-full-backup",
            "manifest_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "database_schema_version": schema_version,
            "entries": entries,
        }
        manifest_bytes = json.dumps(
            manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        if len(manifest_bytes) > _MAX_MANIFEST_BYTES:
            raise BackupError("backup manifest exceeds its size limit")

        if len(database_bytes) + sum(len(data) for _, data in artifacts) + len(manifest_bytes) > _MAX_BACKUP_BYTES:
            raise BackupError("uncompressed backup exceeds the configured size limit")
        archive_buffer = BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w") as archive:
            info = tarfile.TarInfo("database.sqlite3")
            info.size = len(database_bytes)
            info.mode = 0o600
            archive.addfile(info, BytesIO(database_bytes))
            for name, data in artifacts:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o600
                archive.addfile(info, BytesIO(data))
            info = tarfile.TarInfo("manifest.json")
            info.size = len(manifest_bytes)
            info.mode = 0o600
            archive.addfile(info, BytesIO(manifest_bytes))

        plaintext = archive_buffer.getvalue()
        if len(plaintext) > _MAX_BACKUP_BYTES:
            raise BackupError("compressed backup exceeds its size limit")
        nonce = secrets.token_bytes(_NONCE_BYTES)
        encrypted = _MAGIC + nonce + crypto(key).encrypt(nonce, plaintext, _MAGIC)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(output, flags, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            output.unlink(missing_ok=True)
            raise

    return {
        "backup_file": str(output),
        "encrypted": True,
        "format_version": 2,
        "cipher": "AES-256-GCM",
        "database_schema_version": schema_version,
        "artifact_count": len(artifacts),
        "backup_size_bytes": output.stat().st_size,
        "manifest_digest": _sha256(manifest_bytes),
        "database_digest": _sha256(database_bytes),
    }


def restore_backup(
    backup_path: str | Path,
    key_path: str | Path,
    destination: str | Path,
) -> dict[str, Any]:
    """Authenticate and validate a backup, then restore atomically to a new directory."""
    crypto = _require_crypto()
    source = Path(backup_path).expanduser()
    target = Path(destination).expanduser().absolute()
    if source.is_symlink() or not source.is_file():
        raise BackupError("backup input must be a regular, non-symlink file")
    if target.exists() or target.is_symlink() or not target.name:
        raise BackupError("restore destination must be a new directory")
    encrypted = _read_regular_file_no_follow(source, _MAX_BACKUP_BYTES + len(_MAGIC) + _NONCE_BYTES + 16)
    if len(encrypted) > _MAX_BACKUP_BYTES + len(_MAGIC) + _NONCE_BYTES + 16:
        raise BackupError("encrypted backup has an invalid size")
    if encrypted.startswith(_MAGIC_V1):
        format_magic = _MAGIC_V1
        archive_mode = "r:gz"
    elif encrypted.startswith(_MAGIC_V2):
        format_magic = _MAGIC_V2
        archive_mode = "r:"
    else:
        raise BackupError("backup format or version is unsupported")
    if len(encrypted) < len(format_magic) + _NONCE_BYTES + 16:
        raise BackupError("encrypted backup has an invalid size")
    key = _load_key(key_path)
    nonce_start = len(format_magic)
    nonce = encrypted[nonce_start:nonce_start + _NONCE_BYTES]
    try:
        plaintext = crypto(key).decrypt(
            nonce, encrypted[nonce_start + _NONCE_BYTES:], format_magic
        )
    except Exception as error:
        raise BackupError("backup authentication failed (wrong key or modified ciphertext)") from error
    if len(plaintext) > _MAX_BACKUP_BYTES:
        raise BackupError("decrypted backup exceeds its size limit")

    payloads: dict[str, bytes] = {}
    with tarfile.open(fileobj=BytesIO(plaintext), mode=archive_mode) as archive:
        members = archive.getmembers()
        if not members or len(members) > _MAX_ARTIFACTS + 2:
            raise BackupError("backup archive contains an invalid number of entries")
        total = 0
        for member in members:
            path = PurePosixPath(member.name)
            if (
                not member.isfile() or path.is_absolute()
                or path.as_posix() != member.name
                or any(part in {"", ".", ".."} for part in path.parts)
                or member.name in payloads or member.size < 0
            ):
                raise BackupError("backup archive contains an unsafe or duplicate entry")
            if member.name != "database.sqlite3" and member.name != "manifest.json" and not (
                len(path.parts) == 4 and path.parts[0] == "artifacts"
                and path.parts[1] == "sha256" and len(path.parts[2]) == 2
                and len(path.parts[3]) == 64 and path.parts[3].startswith(path.parts[2])
            ):
                raise BackupError("backup archive contains an unexpected path")
            if member.size > _MAX_DATABASE_BYTES and member.name == "database.sqlite3":
                raise BackupError("database entry exceeds its size limit")
            if member.size > _MAX_ARTIFACT_BYTES and member.name.startswith("artifacts/"):
                raise BackupError("artifact entry exceeds its size limit")
            if member.size > _MAX_MANIFEST_BYTES and member.name == "manifest.json":
                raise BackupError("manifest entry exceeds its size limit")
            total += member.size
            if total > _MAX_BACKUP_BYTES:
                raise BackupError("backup archive expands beyond its size limit")
            stream = archive.extractfile(member)
            if stream is None:
                raise BackupError("backup archive entry cannot be read")
            data = stream.read(member.size + 1)
            if len(data) != member.size:
                raise BackupError("backup archive entry is truncated")
            payloads[member.name] = data

    manifest_bytes = payloads.pop("manifest.json", None)
    if manifest_bytes is None or "database.sqlite3" not in payloads:
        raise BackupError("backup archive is missing required entries")
    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise BackupError("backup manifest contains duplicate JSON keys")
            result[key] = value
        return result

    try:
        manifest = json.loads(manifest_bytes, object_pairs_hook=unique_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BackupError("backup manifest is invalid") from error
    if not isinstance(manifest, dict) or set(manifest) != {
        "format", "manifest_version", "created_at", "database_schema_version", "entries"
    } or manifest.get("format") != "software-factory-full-backup" or manifest.get("manifest_version") != 1:
        raise BackupError("backup manifest schema is unsupported")
    entries = manifest.get("entries")
    if not isinstance(entries, list) or len(entries) != len(payloads):
        raise BackupError("backup manifest entry count does not match the archive")
    expected: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256", "size_bytes"}:
            raise BackupError("backup manifest entry is invalid")
        name, digest, size = entry["path"], entry["sha256"], entry["size_bytes"]
        if (
            not isinstance(name, str) or name in expected
            or not isinstance(digest, str) or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
            or type(size) is not int or size < 0
        ):
            raise BackupError("backup manifest entry fields are invalid")
        expected[name] = entry
    if set(expected) != set(payloads):
        raise BackupError("backup manifest paths do not match archive contents")
    for name, data in payloads.items():
        entry = expected[name]
        if len(data) != entry["size_bytes"] or _sha256(data) != entry["sha256"]:
            raise BackupError("backup entry digest or size verification failed")
        if name.startswith("artifacts/"):
            parts = PurePosixPath(name).parts
            if (
                len(parts) != 4
                or parts[0] != "artifacts"
                or parts[1] != "sha256"
                or len(parts[2]) != 2
                or len(parts[3]) != 64
                or any(char not in "0123456789abcdef" for char in parts[2] + parts[3])
                or parts[3][:2] != parts[2]
                or _sha256(data) != parts[3]
            ):
                raise BackupError("artifact content does not match its content-addressed path")

    schema_version = manifest.get("database_schema_version")
    if type(schema_version) is not int or not 1 <= schema_version <= SCHEMA_VERSION:
        raise BackupError("backup database schema version is unsupported")

    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.restore-", dir=target.parent))
    try:
        database_path = staging / "database.sqlite3"
        database_path.write_bytes(payloads["database.sqlite3"])
        connection = sqlite3.connect(database_path)
        try:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            row = connection.execute(
                "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
            ).fetchone()
            if integrity is None or integrity[0] != "ok" or violations or int(row[0]) != schema_version:
                raise BackupError("restored database failed integrity, foreign-key, or schema checks")
        finally:
            connection.close()

        (staging / "artifacts").mkdir(parents=True, exist_ok=True)
        for name, data in payloads.items():
            if name == "database.sqlite3":
                continue
            destination_file = staging / name
            destination_file.parent.mkdir(parents=True, exist_ok=True)
            destination_file.write_bytes(data)

        os.rename(staging, target)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return {
        "restored": True,
        "destination": str(target),
        "database_path": str(target / "database.sqlite3"),
        "artifact_root": str(target / "artifacts"),
        "database_schema_version": schema_version,
        "database_digest": expected["database.sqlite3"]["sha256"],
        "artifact_count": len(payloads) - 1,
        "active_factory_overwritten": False,
    }





def verify_backup(
    backup_path: str | Path,
    key_path: str | Path,
) -> dict[str, Any]:
    """Authenticate and fully validate an existing backup using a supplied recovery key.

    The command restores into a disposable temporary directory, verifies the
    database and every content-addressed artifact, and removes the restore
    before returning. It never changes the active Factory instance.
    """
    started = time.perf_counter()
    source = Path(backup_path).expanduser()
    with tempfile.TemporaryDirectory(prefix="sf-backup-verify-") as temporary:
        destination = Path(temporary) / "verified-restore"
        restored = restore_backup(source, key_path, destination)

        database = Path(restored["database_path"])
        connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if integrity is None or integrity[0] != "ok" or violations:
                raise BackupError("verified backup database failed post-restore integrity checks")
        finally:
            connection.close()

        artifacts = _collect_artifacts(Path(restored["artifact_root"]))
        if len(artifacts) != restored["artifact_count"]:
            raise BackupError("verified backup artifact count changed after restore")
        artifact_bytes = sum(len(data) for _name, data in artifacts)

        return {
            "backup_verified": True,
            "authentication_verified": True,
            "recovery_key_accepted": True,
            "cipher": "AES-256-GCM",
            "database_schema_version": restored["database_schema_version"],
            "database_digest": restored["database_digest"],
            "artifact_count": len(artifacts),
            "artifact_bytes_verified": artifact_bytes,
            "active_factory_overwritten": False,
            "temporary_restore_removed": True,
            "offline_media_attested": False,
            "offline_recovery_key_verified": False,
            "rpo_measured": False,
            "verification_duration_seconds": round(time.perf_counter() - started, 3),
        }

def run_backup_restore_drill(
    database_path: str | Path,
    artifact_root: str | Path,
    key_path: str | Path,
) -> dict[str, Any]:
    """Run an encrypted backup/restore round trip against live local state without overwriting it."""
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="sf-backup-restore-drill-") as temporary:
        temporary_dir = Path(temporary)
        backup_file = temporary_dir / "drill.sfb"
        restored_dir = temporary_dir / "restored"

        backup_started = time.perf_counter()
        backup = create_backup(database_path, artifact_root, backup_file, key_path)
        backup_duration = time.perf_counter() - backup_started

        restore_started = time.perf_counter()
        restored = restore_backup(backup_file, key_path, restored_dir)
        restore_duration = time.perf_counter() - restore_started

        if backup["database_digest"] != restored["database_digest"]:
            raise BackupError("restore drill database digest does not match the encrypted snapshot")
        if backup["database_schema_version"] != restored["database_schema_version"]:
            raise BackupError("restore drill database schema version changed")
        if backup["artifact_count"] != restored["artifact_count"]:
            raise BackupError("restore drill artifact count changed")

        restored_artifacts = _collect_artifacts(Path(restored["artifact_root"]))
        if len(restored_artifacts) != backup["artifact_count"]:
            raise BackupError("restore drill artifact store failed content-addressed verification")

        return {
            "drill_passed": True,
            "restore_verified": True,
            "active_factory_overwritten": False,
            "backup_encrypted": backup["encrypted"],
            "cipher": backup["cipher"],
            "database_schema_version": backup["database_schema_version"],
            "database_digest_match": True,
            "artifact_count": backup["artifact_count"],
            "artifact_bytes_verified": sum(len(data) for _, data in restored_artifacts),
            "backup_size_bytes": backup["backup_size_bytes"],
            "manifest_digest": backup["manifest_digest"],
            "backup_duration_seconds": round(backup_duration, 3),
            "restore_duration_seconds": round(restore_duration, 3),
            "total_duration_seconds": round(time.perf_counter() - started, 3),
            "temporary_backup_and_restore_removed": True,
            "rpo_measured": False,
            "offline_recovery_key_verified": False,
        }
