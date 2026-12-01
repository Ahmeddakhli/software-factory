"""Deterministic, secret-filtered project workspace snapshots.

Snapshots are immutable content-addressed tar archives. This module never
executes project files and rejects symlinks, hardlinks, special files, path
traversal, and files that change while being read.
"""
from __future__ import annotations

import gzip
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
from software_factory.workspace_archive import BoundedGzipWriter, WorkspaceArchiveError, open_workspace_tar

_MAX_DISPATCH_FILES = 20_000
_MAX_DISPATCH_FILE_BYTES = 10 * 1024 * 1024
_MAX_DISPATCH_TOTAL_BYTES = 100 * 1024 * 1024
_MAX_DISPATCH_ARCHIVE_BYTES = 25 * 1024 * 1024
_MAX_WORKSPACE_MANIFEST_BYTES = 4 * 1024 * 1024
_SOURCE_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

_DEFAULT_EXCLUDED_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", ".idea", ".vscode",
        ".venv", "venv", "node_modules", "vendor",
        "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        ".tox", ".nox", ".next", ".turbo", ".terraform",
        "dist", "build", "coverage", "target",
        ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".docker", ".config",
        "secrets",
    }
)
_EXCLUDED_FILE_NAMES = frozenset(
    {
        ".ds_store", "id_rsa", "id_ed25519", "credentials",
        "credentials.json", "secrets.json", "service-account.json",
        ".npmrc", ".pypirc", ".netrc", ".git-credentials", ".envrc",
        "auth.json", "local.settings.json",
    }
)
_EXCLUDED_SUFFIXES = frozenset(
    {".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".sqlite", ".sqlite3", ".db", ".log", ".tfstate", ".secret", ".env"}
)
_DEFAULT_EXCLUDED_PATHS = ("storage", "public/storage", "bootstrap/cache")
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
    source_revision: str | None = None
    source_repository: str | None = None

    def to_dispatch_descriptor(self) -> dict[str, int | str]:
        """Return the bounded immutable snapshot reference for a dispatch contract."""
        descriptor = {
            "artifact_digest": self.artifact_digest,
            "manifest_digest": self.manifest_digest,
            "archive_size_bytes": self.archive_size_bytes,
            "file_count": self.file_count,
            "uncompressed_size_bytes": self.uncompressed_size_bytes,
        }
        if self.source_revision is not None:
            descriptor["source_revision"] = self.source_revision
        if self.source_repository is not None:
            descriptor["source_repository"] = self.source_repository
        return descriptor


class WorkspaceSnapshotBuilder:
    """Build a deterministic source archive and store it in ArtifactStore."""

    def __init__(
        self,
        artifact_store: ArtifactStore,
        *,
        allowed_root: str | Path,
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
        if max_files > _MAX_DISPATCH_FILES:
            raise WorkspaceSnapshotError(f"max_files cannot exceed {_MAX_DISPATCH_FILES}")
        if max_file_bytes > _MAX_DISPATCH_FILE_BYTES:
            raise WorkspaceSnapshotError(f"max_file_bytes cannot exceed {_MAX_DISPATCH_FILE_BYTES}")
        if max_total_bytes > _MAX_DISPATCH_TOTAL_BYTES:
            raise WorkspaceSnapshotError(f"max_total_bytes cannot exceed {_MAX_DISPATCH_TOTAL_BYTES}")
        if max_file_bytes > max_total_bytes:
            raise WorkspaceSnapshotError("max_file_bytes cannot exceed max_total_bytes")
        if not isinstance(artifact_store, ArtifactStore):
            raise WorkspaceSnapshotError("artifact_store must be an ArtifactStore")
        archive_limit = (
            min(artifact_store.max_artifact_bytes, _MAX_DISPATCH_ARCHIVE_BYTES)
            if max_archive_bytes is None
            else max_archive_bytes
        )
        if type(archive_limit) is not int or archive_limit < 1:
            raise WorkspaceSnapshotError("max_archive_bytes must be a positive integer")
        if archive_limit > artifact_store.max_artifact_bytes:
            raise WorkspaceSnapshotError(
                "max_archive_bytes cannot exceed ArtifactStore.max_artifact_bytes"
            )
        if archive_limit > _MAX_DISPATCH_ARCHIVE_BYTES:
            raise WorkspaceSnapshotError(
                f"max_archive_bytes cannot exceed {_MAX_DISPATCH_ARCHIVE_BYTES}"
            )

        self.artifact_store = artifact_store
        self.allowed_root = Path(os.path.abspath(Path(allowed_root).expanduser()))
        if self.allowed_root == Path("/"):
            raise WorkspaceSnapshotError("allowed_root must not be the filesystem root")
        self.max_files = max_files
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.max_archive_bytes = archive_limit
        self.additional_excludes = self._normalize_excludes(additional_excludes)

    @staticmethod
    def _normalize_excludes(values: Iterable[str]) -> tuple[str, ...]:
        if isinstance(values, (str, bytes)):
            raise WorkspaceSnapshotError(
                "additional_excludes must be an iterable of relative paths"
            )
        try:
            iterator = iter(values)
        except TypeError as error:
            raise WorkspaceSnapshotError(
                "additional_excludes must be an iterable of relative paths"
            ) from error
        normalized: set[str] = set()
        for value in iterator:
            if not isinstance(value, str) or not value:
                raise WorkspaceSnapshotError(
                    "additional exclude paths must be non-empty strings"
                )
            path = PurePosixPath(value)
            if (
                path.is_absolute()
                or value in {".", ".."}
                or ".." in path.parts
                or "\\" in value
                or _CONTROL_CHARS.search(value)
            ):
                raise WorkspaceSnapshotError(f"unsafe additional exclude path: {value!r}")
            normalized.add(path.as_posix().rstrip("/"))
        return tuple(sorted(normalized))

    def _exclude_reason(self, relative: str, *, is_directory: bool) -> str | None:
        parts = PurePosixPath(relative).parts
        lower_parts = tuple(part.lower() for part in parts)
        if any(part in _DEFAULT_EXCLUDED_DIRS for part in lower_parts):
            return "generated_or_credential_directory"
        if any(relative == path or relative.startswith(path + "/") for path in _DEFAULT_EXCLUDED_PATHS):
            return "runtime_data_directory"
        if any(part.startswith(".env") or part.endswith(".env") for part in lower_parts):
            return "environment_file"
        name = lower_parts[-1]
        if (
            name in _EXCLUDED_FILE_NAMES
            or name.startswith("credentials.")
            or name.startswith("secret.")
            or name.startswith("service-account")
            or name.endswith(".tfstate.backup")
        ):
            return "credential_or_secret_file"
        if not is_directory and Path(name).suffix.lower() in _EXCLUDED_SUFFIXES:
            return "sensitive_or_generated_file"
        for excluded in self.additional_excludes:
            if relative == excluded or relative.startswith(excluded + "/"):
                return "project_policy_exclusion"
        return None

    @staticmethod
    def _read_regular_file_at(
        directory_fd: int,
        name: str,
        expected: os.stat_result,
        max_bytes: int,
    ) -> bytes:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(name, flags, dir_fd=directory_fd)
        except OSError as error:
            raise WorkspaceSnapshotError("cannot safely open workspace file") from error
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
                or (before.st_size, before.st_mtime_ns, before.st_ctime_ns, before.st_ino)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_ino)
            ):
                raise WorkspaceSnapshotError("workspace file changed while being read")
            return content
        finally:
            os.close(descriptor)

    @staticmethod
    def _open_absolute_directory(path: Path, flags: int) -> int:
        if not path.is_absolute():
            raise WorkspaceSnapshotError("allowed workspace root must be absolute")
        descriptor = os.open(path.anchor, flags)
        try:
            for component in path.parts[1:]:
                if component in {"", ".", ".."}:
                    raise WorkspaceSnapshotError("allowed workspace root has an unsafe path component")
                next_descriptor = os.open(component, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = next_descriptor
            return descriptor
        except Exception:
            os.close(descriptor)
            raise

    def _open_workspace_root(self, root: Path, flags: int) -> int:
        try:
            relative = root.relative_to(self.allowed_root)
        except ValueError as error:
            raise WorkspaceSnapshotError("workspace root is outside the configured allowed_root") from error

        allowed_fd = self._open_absolute_directory(self.allowed_root, flags)
        try:
            current_fd = os.dup(allowed_fd)
            for component in relative.parts:
                if component in {"", ".", ".."}:
                    raise WorkspaceSnapshotError("workspace root has an unsafe path component")
                next_fd = os.open(component, flags, dir_fd=current_fd)
                os.close(current_fd)
                current_fd = next_fd
            return current_fd
        except Exception:
            if "current_fd" in locals():
                os.close(current_fd)
            raise
        finally:
            os.close(allowed_fd)

    def assert_allowed_root(self) -> None:
        """Verify the configured staging root by opening every path component without following symlinks."""
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
            raise WorkspaceSnapshotError("safe workspace staging requires POSIX dir_fd and O_NOFOLLOW support")
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = self._open_absolute_directory(self.allowed_root, flags)
        except OSError as error:
            raise WorkspaceSnapshotError("workspace allowed_root cannot be opened without following symlinks") from error
        try:
            if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise WorkspaceSnapshotError("workspace allowed_root is not a directory")
        finally:
            os.close(descriptor)

    def exclusion_reason(self, relative_path: str, *, is_directory: bool) -> str | None:
        """Expose the immutable default/project exclusion policy to source importers."""
        return self._exclude_reason(relative_path, is_directory=is_directory)

    def build(
        self,
        root: str | Path,
        *,
        source_revision: str | None = None,
        source_repository: str | None = None,
        pre_excluded_counts: dict[str, int] | None = None,
    ) -> WorkspaceSnapshot:
        if source_repository is not None and (
            not isinstance(source_repository, str)
            or not _SOURCE_REPOSITORY.fullmatch(source_repository)
            or any(part in {".", ".."} for part in source_repository.split("/"))
        ):
            raise WorkspaceSnapshotError("source_repository must be an owner/repository slug")
        if source_revision is not None and (
            not isinstance(source_revision, str)
            or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source_revision)
        ):
            raise WorkspaceSnapshotError("source_revision must be a lowercase Git commit SHA")
        if (
            os.name != "posix"
            or not hasattr(os, "O_NOFOLLOW")
            or os.open not in os.supports_dir_fd
            or os.scandir not in os.supports_fd
        ):
            raise WorkspaceSnapshotError("secure workspace snapshots require POSIX dir_fd and O_NOFOLLOW support")
        raw_root = Path(root).expanduser()
        absolute_root = Path(os.path.abspath(raw_root))
        directory_flags = (
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0)
        )
        try:
            root_fd = self._open_workspace_root(absolute_root, directory_flags)
        except OSError as error:
            raise WorkspaceSnapshotError(
                "workspace root cannot be opened within allowed_root without following symlinks"
            ) from error

        entries: list[tuple[str, bytes, int]] = []
        if pre_excluded_counts is not None and (
            not isinstance(pre_excluded_counts, dict)
            or any(not isinstance(key, str) or type(value) is not int or value < 0 for key, value in pre_excluded_counts.items())
        ):
            raise WorkspaceSnapshotError("pre_excluded_counts must contain non-negative integer counts")
        excluded_reasons: Counter[str] = Counter(pre_excluded_counts or {})
        total_bytes = 0

        def walk(directory_fd: int, prefix: str = "") -> None:
            nonlocal total_bytes
            try:
                with os.scandir(directory_fd) as scan:
                    children = sorted(list(scan), key=lambda item: item.name)
            except OSError as error:
                raise WorkspaceSnapshotError("workspace directory cannot be read safely") from error

            for child in children:
                relative = f"{prefix}/{child.name}" if prefix else child.name
                path_parts = PurePosixPath(relative).parts
                if (
                    _CONTROL_CHARS.search(relative)
                    or "\\" in relative
                    or not path_parts
                    or ":" in path_parts[0]
                ):
                    raise WorkspaceSnapshotError("workspace contains an unsafe path")
                if relative.startswith(_RESERVED_PREFIX) or relative == "__software_factory__":
                    raise WorkspaceSnapshotError("workspace uses the reserved __software_factory__ path")
                pre_excluded = self._exclude_reason(relative, is_directory=True)
                try:
                    if child.is_symlink():
                        if pre_excluded:
                            excluded_reasons[pre_excluded] += 1
                            continue
                        raise WorkspaceSnapshotError(f"workspace symlink is not accepted: {relative}")
                    metadata = child.stat(follow_symlinks=False)
                except OSError as error:
                    raise WorkspaceSnapshotError("workspace entry changed during discovery") from error

                if stat.S_ISDIR(metadata.st_mode):
                    reason = pre_excluded or self._exclude_reason(relative, is_directory=True)
                    if reason:
                        excluded_reasons[reason] += 1
                        continue
                    try:
                        child_fd = os.open(child.name, directory_flags, dir_fd=directory_fd)
                    except OSError as error:
                        raise WorkspaceSnapshotError(f"workspace directory changed or became a symlink: {relative}") from error
                    try:
                        opened = os.fstat(child_fd)
                        if not stat.S_ISDIR(opened.st_mode) or (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino):
                            raise WorkspaceSnapshotError("workspace directory changed during snapshot discovery")
                        walk(child_fd, relative)
                    finally:
                        os.close(child_fd)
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
                if total_bytes + metadata.st_size > self.max_total_bytes:
                    raise WorkspaceSnapshotError("workspace exceeds total uncompressed size limit")
                content = self._read_regular_file_at(
                    directory_fd, child.name, metadata, self.max_file_bytes
                )
                total_bytes += len(content)
                mode = 0o755 if metadata.st_mode & 0o111 else 0o644
                entries.append((relative, content, mode))
                if len(entries) > self.max_files:
                    raise WorkspaceSnapshotError("workspace exceeds maximum file count")

        try:
            opened_root = os.fstat(root_fd)
            if not stat.S_ISDIR(opened_root.st_mode):
                raise WorkspaceSnapshotError("workspace root is not a directory")
            walk(root_fd)
        finally:
            os.close(root_fd)

        if not entries and not excluded_reasons:
            raise WorkspaceSnapshotError("workspace is empty")
        entries.sort(key=lambda entry: entry[0])

        manifest_files = []
        for relative, content, mode in entries:
            manifest_files.append(
                {
                    "path": relative,
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "size_bytes": len(content),
                    "mode": mode,
                }
            )

        manifest = {
            "schema_version": 1,
            "format": "software-factory-workspace",
            "files": manifest_files,
            "file_count": len(manifest_files),
            "uncompressed_size_bytes": total_bytes,
            "excluded_count": sum(excluded_reasons.values()),
            "excluded_reason_counts": dict(sorted(excluded_reasons.items())),
        }
        if source_revision is not None:
            manifest["source_revision"] = source_revision
        if source_repository is not None:
            manifest["source_repository"] = source_repository
        manifest_bytes = json.dumps(
            manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        if len(manifest_bytes) > _MAX_WORKSPACE_MANIFEST_BYTES:
            raise WorkspaceSnapshotError("workspace manifest exceeds configured size limit")
        manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()

        buffer = io.BytesIO()
        try:
            with gzip.GzipFile(
                fileobj=buffer, mode="wb", compresslevel=6, mtime=0
            ) as compressed:
                bounded_tar = BoundedGzipWriter(compressed)
                with tarfile.open(
                    fileobj=bounded_tar, mode="w", format=tarfile.PAX_FORMAT
                ) as archive:
                    for relative, content, mode in entries:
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
        except (OSError, tarfile.TarError, WorkspaceArchiveError) as error:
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
            source_revision=source_revision,
            source_repository=source_repository,
        )


def verify_workspace_artifact(
    artifact_store: ArtifactStore,
    descriptor: dict[str, object],
) -> bytes:
    """Load a snapshot only when its stored bytes and embedded manifest match the dispatch descriptor."""
    expected_keys = {
        "artifact_digest",
        "manifest_digest",
        "archive_size_bytes",
        "file_count",
        "uncompressed_size_bytes",
    }
    if not isinstance(artifact_store, ArtifactStore):
        raise WorkspaceSnapshotError("artifact_store must be an ArtifactStore")
    allowed_descriptor_keys = {
        frozenset(expected_keys),
        frozenset(expected_keys | {"source_revision"}),
        frozenset(expected_keys | {"source_repository"}),
        frozenset(expected_keys | {"source_revision", "source_repository"}),
    }
    if not isinstance(descriptor, dict) or frozenset(descriptor) not in allowed_descriptor_keys:
        raise WorkspaceSnapshotError("workspace artifact descriptor has an invalid schema")

    artifact_digest = descriptor["artifact_digest"]
    manifest_digest = descriptor["manifest_digest"]
    archive_size = descriptor["archive_size_bytes"]
    file_count = descriptor["file_count"]
    uncompressed_size = descriptor["uncompressed_size_bytes"]
    source_revision = descriptor.get("source_revision")
    source_repository = descriptor.get("source_repository")
    if "source_repository" in descriptor and source_repository is None:
        raise WorkspaceSnapshotError("workspace source repository must not be null")
    if "source_revision" in descriptor and source_revision is None:
        raise WorkspaceSnapshotError("workspace source revision must not be null")
    if not isinstance(artifact_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", artifact_digest):
        raise WorkspaceSnapshotError("workspace artifact digest is invalid")
    if not isinstance(manifest_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", manifest_digest):
        raise WorkspaceSnapshotError("workspace manifest digest is invalid")
    if type(archive_size) is not int or not 1 <= archive_size <= _MAX_DISPATCH_ARCHIVE_BYTES:
        raise WorkspaceSnapshotError("workspace archive size is invalid")
    if type(file_count) is not int or not 0 <= file_count <= _MAX_DISPATCH_FILES:
        raise WorkspaceSnapshotError("workspace file count is invalid")
    if type(uncompressed_size) is not int or not 0 <= uncompressed_size <= _MAX_DISPATCH_TOTAL_BYTES:
        raise WorkspaceSnapshotError("workspace uncompressed size is invalid")
    if source_revision is not None and (
        not isinstance(source_revision, str)
        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source_revision)
    ):
        raise WorkspaceSnapshotError("workspace source revision is invalid")
    if source_repository is not None and (
        not isinstance(source_repository, str)
        or not _SOURCE_REPOSITORY.fullmatch(source_repository)
        or any(part in {".", ".."} for part in source_repository.split("/"))
    ):
        raise WorkspaceSnapshotError("workspace source repository is invalid")

    try:
        archive_bytes = artifact_store.get_bytes(artifact_digest)
    except ArtifactError as error:
        raise WorkspaceSnapshotError("workspace archive is missing or failed its content digest") from error
    if len(archive_bytes) != archive_size:
        raise WorkspaceSnapshotError("workspace archive size does not match the dispatch descriptor")

    try:
        with open_workspace_tar(archive_bytes) as (tar_stream, _tar_size):
            with tarfile.open(fileobj=tar_stream, mode="r:") as archive:
                members = list(archive)
                if (
                    not members
                    or members[-1].name != "__software_factory__/manifest.json"
                    or sum(member.name == "__software_factory__/manifest.json" for member in members) != 1
                    or len(members) != file_count + 1
                ):
                    raise WorkspaceSnapshotError("workspace archive member list does not match its descriptor")
                manifest_member = members[-1]
                if not manifest_member.isfile() or manifest_member.mode != 0o644 or manifest_member.size > _MAX_WORKSPACE_MANIFEST_BYTES:
                    raise WorkspaceSnapshotError("workspace archive manifest member is invalid")
                stream = archive.extractfile(manifest_member)
                if stream is None:
                    raise WorkspaceSnapshotError("workspace archive manifest cannot be read")
                with stream:
                    manifest_bytes = stream.read(4 * 1024 * 1024 + 1)
                if len(manifest_bytes) != manifest_member.size or len(manifest_bytes) > _MAX_WORKSPACE_MANIFEST_BYTES:
                    raise WorkspaceSnapshotError("workspace archive manifest exceeds its size limit")
    except WorkspaceSnapshotError:
        raise
    except (OSError, tarfile.TarError, EOFError, WorkspaceArchiveError) as error:
        raise WorkspaceSnapshotError("workspace archive is malformed or exceeds its decompression limit") from error

    if hashlib.sha256(manifest_bytes).hexdigest() != manifest_digest:
        raise WorkspaceSnapshotError("workspace manifest digest does not match the dispatch descriptor")
    try:
        manifest = json.loads(
            manifest_bytes.decode("utf-8"),
            object_pairs_hook=lambda pairs: _unique_workspace_json_pairs(pairs),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise WorkspaceSnapshotError("workspace archive manifest is invalid JSON") from error
    if (
        not isinstance(manifest, dict)
        or set(manifest) != ({"schema_version", "format", "files", "file_count", "uncompressed_size_bytes", "excluded_count", "excluded_reason_counts"} | ({"source_revision"} if source_revision is not None else set()) | ({"source_repository"} if source_repository is not None else set()))
        or type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
        or manifest.get("format") != "software-factory-workspace"
        or not isinstance(manifest.get("files"), list)
        or len(manifest["files"]) != file_count
        or type(manifest.get("file_count")) is not int
        or manifest["file_count"] != file_count
        or type(manifest.get("uncompressed_size_bytes")) is not int
        or manifest["uncompressed_size_bytes"] != uncompressed_size
        or type(manifest.get("excluded_count")) is not int
        or manifest["excluded_count"] < 0
        or not isinstance(manifest.get("excluded_reason_counts"), dict)
        or any(not isinstance(key, str) or type(value) is not int or value < 0 for key, value in manifest["excluded_reason_counts"].items())
        or sum(manifest["excluded_reason_counts"].values()) != manifest["excluded_count"]
    ):
        raise WorkspaceSnapshotError("workspace manifest metadata does not match the dispatch descriptor")
    if source_revision is not None and manifest.get("source_revision") != source_revision:
        raise WorkspaceSnapshotError("workspace source revision does not match the dispatch descriptor")
    if source_repository is not None and manifest.get("source_repository") != source_repository:
        raise WorkspaceSnapshotError("workspace source repository does not match the dispatch descriptor")
    return archive_bytes


def _unique_workspace_json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate workspace manifest key: {key}")
        result[key] = value
    return result