"""Deterministic, secret-filtered project workspace snapshots.

Snapshots are immutable content-addressed tar archives. This module never
executes project files and rejects symlinks, hardlinks, special files, path
traversal, and files that change while being read.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import tarfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable

from software_factory.artifacts import ArtifactError, ArtifactStore

_DEFAULT_EXCLUDED_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", ".idea", ".vscode",
        ".venv", "venv", "node_modules", "vendor",
        "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        ".tox", ".nox", ".next", ".turbo", ".terraform",
        "dist", "build", "coverage", "target",
        ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".docker",
        "secrets",
    }
)
_EXCLUDED_FILE_NAMES = frozenset(
    {
        ".ds_store", "id_rsa", "id_ed25519", "credentials",
        "credentials.json", "secrets.json", "service-account.json",
        ".npmrc", ".pypirc", ".netrc", ".git-credentials",
        "auth.json", "local.settings.json",
    }
)
_EXCLUDED_SUFFIXES = frozenset(
    {".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".sqlite", ".sqlite3", ".db", ".log", ".tfstate", ".secret", ".env"}
)
_RESERVED_PREFIX = "__software_factory__/"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class WorkspaceSnapshotError(ValueError):
    """Raised when a project tree cannot be safely snapshotted."""


@dataclass(frozen=True)
class WorkspaceSnapshot:
    artifact_digest: str
    manifest_digest: str
    archive_size_bytes: int
    uncompressed_size_bytes: int
    file_count: int
    excluded_count: int


class WorkspaceSnapshotBuilder:
    """Build a deterministic source archive and store it in ArtifactStore."""

    def __init__(
        self,
        artifact_store: ArtifactStore,
        *,
        max_files: int = 20_000,
        max_file_bytes: int = 10 * 1024 * 1024,
        max_total_bytes: int = 100 * 1024 * 1024,
        max_archive_bytes: int | None = None,
        additional_excludes: Iterable[str] = (),
    ):
        for name, value in (
            ("max_files", max_files),
            ("max_file_bytes", max_file_bytes),
            ("max_total_bytes", max_total_bytes),
        ):
            if type(value) is not int or value < 1:
                raise WorkspaceSnapshotError(f"{name} must be a positive integer")
        if max_file_bytes > max_total_bytes:
            raise WorkspaceSnapshotError("max_file_bytes cannot exceed max_total_bytes")
        if not isinstance(artifact_store, ArtifactStore):
            raise WorkspaceSnapshotError("artifact_store must be an ArtifactStore")
        archive_limit = (
            artifact_store.max_artifact_bytes
            if max_archive_bytes is None
            else max_archive_bytes
        )
        if type(archive_limit) is not int or archive_limit < 1:
            raise WorkspaceSnapshotError("max_archive_bytes must be a positive integer")
        if archive_limit > artifact_store.max_artifact_bytes:
            raise WorkspaceSnapshotError(
                "max_archive_bytes cannot exceed ArtifactStore.max_artifact_bytes"
            )

        self.artifact_store = artifact_store
        self.max_files = max_files
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.max_archive_bytes = archive_limit
        self.additional_excludes = self._normalize_excludes(additional_excludes)

    @staticmethod
    def _normalize_excludes(values: Iterable[str]) -> tuple[str, ...]:
        normalized: set[str] = set()
        for value in values:
            if not isinstance(value, str) or not value:
                raise WorkspaceSnapshotError("additional exclude paths must be non-empty strings")
            path = PurePosixPath(value)
            if path.is_absolute() or ".." in path.parts or "\\" in value or _CONTROL_CHARS.search(value):
                raise WorkspaceSnapshotError(f"unsafe additional exclude path: {value!r}")
            normalized.add(path.as_posix().rstrip("/"))
        return tuple(sorted(normalized))

    def _exclude_reason(self, relative: str, *, is_directory: bool) -> str | None:
        parts = PurePosixPath(relative).parts
        lower_parts = tuple(part.lower() for part in parts)
        if any(part in _DEFAULT_EXCLUDED_DIRS for part in lower_parts):
            return "generated_or_credential_directory"
        if any(part.startswith(".env") or part.endswith(".env") for part in lower_parts):
            return "environment_file"
        name = lower_parts[-1]
        if name in _EXCLUDED_FILE_NAMES or name.startswith("credentials.") or name.startswith("secret."):
            return "credential_or_secret_file"
        if not is_directory and Path(name).suffix.lower() in _EXCLUDED_SUFFIXES:
            return "sensitive_or_generated_file"
        for excluded in self.additional_excludes:
            if relative == excluded or relative.startswith(excluded + "/"):
                return "project_policy_exclusion"
        return None

    @staticmethod
    def _read_regular_file(path: Path, expected: os.stat_result, max_bytes: int) -> bytes:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as error:
            raise WorkspaceSnapshotError(f"cannot safely open workspace file: {path.name}") from error
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise WorkspaceSnapshotError("workspace entries must be regular files")
            if before.st_nlink != 1:
                raise WorkspaceSnapshotError("hard-linked workspace files are not accepted")
            if (before.st_dev, before.st_ino) != (expected.st_dev, expected.st_ino):
                raise WorkspaceSnapshotError("workspace file changed during snapshot discovery")
            if before.st_size > max_bytes:
                raise WorkspaceSnapshotError("workspace file exceeds the per-file size limit")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                content = stream.read(max_bytes + 1)
            after = os.fstat(descriptor)
            if (
                len(content) != before.st_size
                or len(content) > max_bytes
                or (before.st_size, before.st_mtime_ns, before.st_ino)
                != (after.st_size, after.st_mtime_ns, after.st_ino)
            ):
                raise WorkspaceSnapshotError("workspace file changed while being read")
            return content
        finally:
            os.close(descriptor)

    def build(self, root: str | Path) -> WorkspaceSnapshot:
        root_path = Path(root).expanduser()
        try:
            root_stat = root_path.lstat()
        except OSError as error:
            raise WorkspaceSnapshotError("workspace root is missing or inaccessible") from error
        if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
            raise WorkspaceSnapshotError("workspace root must be a real directory, not a symlink")

        root_path = root_path.resolve(strict=True)
        entries: list[tuple[str, Path, os.stat_result]] = []
        excluded_reasons: Counter[str] = Counter()
        total_bytes = 0

        def walk(directory: Path, prefix: str = "") -> None:
            nonlocal total_bytes
            try:
                with os.scandir(directory) as scan:
                    children = sorted(list(scan), key=lambda item: item.name)
            except OSError as error:
                raise WorkspaceSnapshotError("workspace directory cannot be read") from error
            for child in children:
                relative = f"{prefix}/{child.name}" if prefix else child.name
                if _CONTROL_CHARS.search(relative) or "\\" in relative:
                    raise WorkspaceSnapshotError("workspace contains an unsafe path")
                if relative.startswith(_RESERVED_PREFIX) or relative == "__software_factory__":
                    raise WorkspaceSnapshotError("workspace uses the reserved __software_factory__ path")
                if child.is_symlink():
                    raise WorkspaceSnapshotError(f"workspace symlink is not accepted: {relative}")
                metadata = child.stat(follow_symlinks=False)
                if stat.S_ISDIR(metadata.st_mode):
                    reason = self._exclude_reason(relative, is_directory=True)
                    if reason:
                        excluded_reasons[reason] += 1
                        continue
                    walk(Path(child.path), relative)
                    continue
                if not stat.S_ISREG(metadata.st_mode):
                    raise WorkspaceSnapshotError(f"workspace contains a non-regular file: {relative}")
                reason = self._exclude_reason(relative, is_directory=False)
                if reason:
                    excluded_reasons[reason] += 1
                    continue
                if metadata.st_nlink != 1:
                    raise WorkspaceSnapshotError(f"workspace hardlink is not accepted: {relative}")
                if metadata.st_size > self.max_file_bytes:
                    raise WorkspaceSnapshotError(f"workspace file exceeds per-file limit: {relative}")
                total_bytes += metadata.st_size
                if total_bytes > self.max_total_bytes:
                    raise WorkspaceSnapshotError("workspace exceeds total uncompressed size limit")
                entries.append((relative, Path(child.path), metadata))
                if len(entries) > self.max_files:
                    raise WorkspaceSnapshotError("workspace exceeds maximum file count")

        walk(root_path)
        if not entries and not excluded_reasons:
            raise WorkspaceSnapshotError("workspace is empty")

        manifest_files = []
        file_contents: list[tuple[str, bytes, int]] = []
        for relative, path, metadata in entries:
            content = self._read_regular_file(path, metadata, self.max_file_bytes)
            digest = hashlib.sha256(content).hexdigest()
            mode = 0o755 if metadata.st_mode & 0o111 else 0o644
            manifest_files.append(
                {"path": relative, "sha256": digest, "size_bytes": len(content), "mode": mode}
            )
            file_contents.append((relative, content, mode))

        manifest = {
            "schema_version": 1,
            "format": "software-factory-workspace",
            "files": manifest_files,
            "file_count": len(manifest_files),
            "uncompressed_size_bytes": total_bytes,
            "excluded_count": sum(excluded_reasons.values()),
            "excluded_reason_counts": dict(sorted(excluded_reasons.items())),
        }
        manifest_bytes = json.dumps(
            manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()

        buffer = io.BytesIO()
        try:
            with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
                for relative, content, mode in file_contents:
                    info = tarfile.TarInfo(relative)
                    info.size = len(content)
                    info.mode = mode
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    archive.addfile(info, io.BytesIO(content))
                info = tarfile.TarInfo("__software_factory__/manifest.json")
                info.size = len(manifest_bytes)
                info.mode = 0o644
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                archive.addfile(info, io.BytesIO(manifest_bytes))
        except (OSError, tarfile.TarError) as error:
            raise WorkspaceSnapshotError("failed to create workspace archive") from error

        archive_bytes = buffer.getvalue()
        if len(archive_bytes) > self.max_archive_bytes:
            raise WorkspaceSnapshotError("workspace archive exceeds configured artifact size limit")
        try:
            stored = self.artifact_store.put_bytes(archive_bytes)
        except ArtifactError as error:
            raise WorkspaceSnapshotError(f"workspace archive could not be stored: {error}") from error

        return WorkspaceSnapshot(
            artifact_digest=stored["digest"],
            manifest_digest=manifest_digest,
            archive_size_bytes=stored["size_bytes"],
            uncompressed_size_bytes=total_bytes,
            file_count=len(manifest_files),
            excluded_count=sum(excluded_reasons.values()),
        )
