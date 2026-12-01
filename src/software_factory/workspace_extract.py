"""Strict extraction of digest-verified, bounded gzip-compressed Software Factory workspace archives.

This function is intended to run inside the isolated Worker sandbox. It
validates the complete archive and manifest before writing any project file.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import tarfile
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from software_factory.workspace_archive import WorkspaceArchiveError, open_workspace_tar

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_SOURCE_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_MANIFEST_PATH = "__software_factory__/manifest.json"
_MAX_ARCHIVE_BYTES = 25 * 1024 * 1024
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
_MAX_FILES = 20_000
_MAX_FILE_BYTES = 10 * 1024 * 1024
_MAX_TOTAL_BYTES = 100 * 1024 * 1024
_MAX_TAR_UNCOMPRESSED_BYTES = 200 * 1024 * 1024


class WorkspaceExtractionError(ValueError):
    """Raised when a workspace archive fails integrity or safety validation."""


@dataclass(frozen=True)
class WorkspaceExtractionResult:
    manifest_digest: str
    file_count: int
    uncompressed_size_bytes: int
    destination: str
    source_revision: str | None = None
    source_repository: str | None = None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _safe_member_path(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise WorkspaceExtractionError("archive member path must be a non-empty string")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or "\\" in value
        or _CONTROL_CHARS.search(value)
        or ":" in path.parts[0]
    ):
        raise WorkspaceExtractionError(f"unsafe archive member path: {value!r}")
    if value == _MANIFEST_PATH:
        return value
    if value == "__software_factory__":
        raise WorkspaceExtractionError("archive uses a reserved metadata path")
    if value.startswith("__software_factory__/"):
        raise WorkspaceExtractionError("archive uses a reserved metadata path")
    return value


def _validate_manifest(
    manifest: Any,
    *,
    expected_manifest_digest: str,
    manifest_bytes: bytes,
    max_files: int,
    max_file_bytes: int,
    max_total_bytes: int,
) -> tuple[list[dict[str, Any]], int, str | None, str | None]:
    if hashlib.sha256(manifest_bytes).hexdigest() != expected_manifest_digest:
        raise WorkspaceExtractionError("workspace manifest digest mismatch")
    required_manifest_keys = {
        "schema_version",
        "format",
        "files",
        "file_count",
        "uncompressed_size_bytes",
        "excluded_count",
        "excluded_reason_counts",
    }
    allowed_manifest_keys = required_manifest_keys | {"source_revision", "source_repository"}
    if not isinstance(manifest, dict) or frozenset(manifest) not in {
        frozenset(required_manifest_keys),
        frozenset(required_manifest_keys | {"source_revision"}),
        frozenset(required_manifest_keys | {"source_repository"}),
        frozenset(allowed_manifest_keys),
    }:
        raise WorkspaceExtractionError("workspace manifest has an invalid schema")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        raise WorkspaceExtractionError("unsupported workspace manifest schema")
    if manifest["format"] != "software-factory-workspace":
        raise WorkspaceExtractionError("unexpected workspace manifest format")

    files = manifest["files"]
    if not isinstance(files, list) or len(files) > max_files:
        raise WorkspaceExtractionError("workspace manifest file list exceeds its limit")
    if type(manifest["file_count"]) is not int or manifest["file_count"] != len(files):
        raise WorkspaceExtractionError("workspace manifest file_count mismatch")
    declared_total = manifest["uncompressed_size_bytes"]
    if type(declared_total) is not int or not 0 <= declared_total <= max_total_bytes:
        raise WorkspaceExtractionError("workspace manifest total size is invalid")
    excluded_count = manifest["excluded_count"]
    if type(excluded_count) is not int or excluded_count < 0:
        raise WorkspaceExtractionError("workspace manifest excluded_count is invalid")
    reasons = manifest["excluded_reason_counts"]
    if not isinstance(reasons, dict) or any(
        not isinstance(key, str) or type(value) is not int or value < 0
        for key, value in reasons.items()
    ):
        raise WorkspaceExtractionError("workspace manifest exclusion counts are invalid")
    if sum(reasons.values()) != excluded_count:
        raise WorkspaceExtractionError("workspace manifest exclusion counts do not reconcile")

    source_revision = manifest.get("source_revision")
    if "source_revision" in manifest and (
        not isinstance(source_revision, str)
        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source_revision)
    ):
        raise WorkspaceExtractionError("workspace manifest source_revision is invalid")
    source_repository = manifest.get("source_repository")
    if "source_repository" in manifest and (
        not isinstance(source_repository, str)
        or not _SOURCE_REPOSITORY.fullmatch(source_repository)
        or any(part in {".", ".."} for part in source_repository.split("/"))
    ):
        raise WorkspaceExtractionError("workspace manifest source_repository is invalid")

    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    total = 0
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "size_bytes", "mode"}:
            raise WorkspaceExtractionError("workspace manifest file entry has an invalid schema")
        path = _safe_member_path(item["path"])
        digest = item["sha256"]
        size = item["size_bytes"]
        mode = item["mode"]
        if path in seen:
            raise WorkspaceExtractionError("workspace manifest contains duplicate file paths")
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise WorkspaceExtractionError("workspace manifest contains an invalid file digest")
        if type(size) is not int or not 0 <= size <= max_file_bytes:
            raise WorkspaceExtractionError("workspace manifest contains an invalid file size")
        if type(mode) is not int or mode not in {0o644, 0o755}:
            raise WorkspaceExtractionError("workspace manifest contains an invalid file mode")
        seen.add(path)
        total += size
        if total > max_total_bytes:
            raise WorkspaceExtractionError("workspace manifest exceeds total size limit")
        normalized.append({"path": path, "sha256": digest, "size_bytes": size, "mode": mode})

    paths = [item["path"] for item in normalized]
    if paths != sorted(paths):
        raise WorkspaceExtractionError("workspace manifest paths are not in canonical order")
    if total != declared_total:
        raise WorkspaceExtractionError("workspace manifest uncompressed size mismatch")
    return normalized, total, source_revision, source_repository


def _open_absolute_directory(path: Path) -> int:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        raise WorkspaceExtractionError("safe extraction requires POSIX dir_fd and O_NOFOLLOW support")
    if not path.is_absolute() or path == Path("/"):
        raise WorkspaceExtractionError("destination parent must be an absolute non-root directory")
    descriptor = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            if component in {"", ".", ".."}:
                raise WorkspaceExtractionError("destination parent has an unsafe path component")
            next_descriptor = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _write_member(root_fd: int, path: str, content: bytes, mode: int) -> None:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    parts = PurePosixPath(path).parts
    current_fd = os.dup(root_fd)
    try:
        for component in parts[:-1]:
            try:
                os.mkdir(component, mode=0o755, dir_fd=current_fd)
            except FileExistsError:
                pass
            next_fd = os.open(component, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd

        file_flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        descriptor = os.open(parts[-1], file_flags, mode, dir_fd=current_fd)
        try:
            os.fchmod(descriptor, mode)
            with os.fdopen(descriptor, "wb", closefd=False) as stream:
                stream.write(content)
                stream.flush()
                os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        os.close(current_fd)


def safe_extract_workspace_archive(
    archive_bytes: bytes,
    destination: str | Path,
    *,
    expected_archive_digest: str,
    expected_manifest_digest: str,
    expected_source_revision: str | None = None,
    expected_source_repository: str | None = None,
    max_archive_bytes: int = _MAX_ARCHIVE_BYTES,
    max_manifest_bytes: int = _MAX_MANIFEST_BYTES,
    max_tar_uncompressed_bytes: int = _MAX_TAR_UNCOMPRESSED_BYTES,
    max_files: int = _MAX_FILES,
    max_file_bytes: int = _MAX_FILE_BYTES,
    max_total_bytes: int = _MAX_TOTAL_BYTES,
) -> WorkspaceExtractionResult:
    """Verify the full archive, then atomically extract regular files to a new directory."""
    if not isinstance(archive_bytes, bytes) or not archive_bytes:
        raise WorkspaceExtractionError("workspace archive must be non-empty bytes")
    if type(max_archive_bytes) is not int or max_archive_bytes < 1:
        raise WorkspaceExtractionError("max_archive_bytes must be a positive integer")
    if len(archive_bytes) > max_archive_bytes:
        raise WorkspaceExtractionError("workspace archive exceeds configured size limit")
    if not isinstance(expected_archive_digest, str) or not _DIGEST.fullmatch(expected_archive_digest):
        raise WorkspaceExtractionError("expected_archive_digest must be a lowercase SHA-256 digest")
    if not isinstance(expected_manifest_digest, str) or not _DIGEST.fullmatch(expected_manifest_digest):
        raise WorkspaceExtractionError("expected_manifest_digest must be a lowercase SHA-256 digest")
    if expected_source_revision is not None and (
        not isinstance(expected_source_revision, str)
        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", expected_source_revision)
    ):
        raise WorkspaceExtractionError("expected_source_revision must be a lowercase Git commit SHA")
    if expected_source_repository is not None and (
        not isinstance(expected_source_repository, str)
        or not _SOURCE_REPOSITORY.fullmatch(expected_source_repository)
        or any(part in {".", ".."} for part in expected_source_repository.split("/"))
    ):
        raise WorkspaceExtractionError("expected_source_repository must be an owner/repository identifier")
    if hashlib.sha256(archive_bytes).hexdigest() != expected_archive_digest:
        raise WorkspaceExtractionError("workspace archive digest mismatch")

    if any(type(value) is not int or value < 1 for value in (max_manifest_bytes, max_tar_uncompressed_bytes, max_files, max_file_bytes, max_total_bytes)):
        raise WorkspaceExtractionError("extraction limits must be positive integers")

    try:
        with open_workspace_tar(
            archive_bytes,
            max_archive_bytes=max_archive_bytes,
            max_tar_uncompressed_bytes=max_tar_uncompressed_bytes,
        ) as (tar_stream, _tar_size):
            with tarfile.open(fileobj=tar_stream, mode="r:") as archive:
                members = []
                for member in archive:
                    members.append(member)
                    if len(members) > max_files + 1:
                        raise WorkspaceExtractionError("workspace archive contains too many members")
                if not members or members[-1].name != _MANIFEST_PATH:
                    raise WorkspaceExtractionError("workspace manifest must be the final archive member")
                if sum(1 for member in members if member.name == _MANIFEST_PATH) != 1:
                    raise WorkspaceExtractionError("workspace archive must contain exactly one manifest")

                manifest_member = members[-1]
                if not manifest_member.isfile() or manifest_member.size > max_manifest_bytes or manifest_member.mode != 0o644:
                    raise WorkspaceExtractionError("workspace manifest member is invalid")
                if manifest_member.pax_headers.keys() - {"path"}:
                    raise WorkspaceExtractionError("workspace manifest contains unsupported tar metadata")
                manifest_stream = archive.extractfile(manifest_member)
                if manifest_stream is None:
                    raise WorkspaceExtractionError("workspace manifest cannot be read")
                with manifest_stream:
                    manifest_bytes = manifest_stream.read(max_manifest_bytes + 1)
                if len(manifest_bytes) != manifest_member.size or len(manifest_bytes) > max_manifest_bytes:
                    raise WorkspaceExtractionError("workspace manifest exceeds its size limit")
                try:
                    manifest = json.loads(manifest_bytes.decode("utf-8"), object_pairs_hook=_unique_object)
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
                    raise WorkspaceExtractionError("workspace manifest is invalid JSON") from error

                entries, total, source_revision, source_repository = _validate_manifest(
                    manifest,
                    expected_manifest_digest=expected_manifest_digest,
                    manifest_bytes=manifest_bytes,
                    max_files=max_files,
                    max_file_bytes=max_file_bytes,
                    max_total_bytes=max_total_bytes,
                )
                if source_revision != expected_source_revision:
                    raise WorkspaceExtractionError("workspace source revision does not match the dispatch contract")
                if source_repository != expected_source_repository:
                    raise WorkspaceExtractionError("workspace source repository does not match the dispatch contract")
                if len(members) != len(entries) + 1:
                    raise WorkspaceExtractionError("archive member count does not match the manifest")

                extracted: list[tuple[str, bytes, int]] = []
                for member, entry in zip(members[:-1], entries, strict=True):
                    path = _safe_member_path(member.name)
                    if (
                        not member.isfile()
                        or getattr(member, "sparse", None) is not None
                        or member.linkname
                        or member.pax_headers.keys() - {"path"}
                        or path != entry["path"]
                        or member.size != entry["size_bytes"]
                        or member.mode != entry["mode"]
                    ):
                        raise WorkspaceExtractionError("archive member does not match the workspace manifest")
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise WorkspaceExtractionError("workspace file member cannot be read")
                    with stream:
                        content = stream.read(entry["size_bytes"] + 1)
                    if len(content) != entry["size_bytes"]:
                        raise WorkspaceExtractionError("workspace file size mismatch")
                    if hashlib.sha256(content).hexdigest() != entry["sha256"]:
                        raise WorkspaceExtractionError("workspace file digest mismatch")
                    extracted.append((path, content, entry["mode"]))
    except WorkspaceExtractionError:
        raise
    except (OSError, tarfile.TarError, EOFError, WorkspaceArchiveError) as error:
        raise WorkspaceExtractionError("workspace archive is malformed or exceeds its decompression limit") from error

    target = Path(os.path.abspath(Path(destination).expanduser()))
    if not target.name or target.name in {".", ".."} or "\\" in target.name or _CONTROL_CHARS.search(target.name):
        raise WorkspaceExtractionError("destination must be a safe named directory")
    parent = Path(os.path.abspath(target.parent))
    try:
        parent_fd = _open_absolute_directory(parent)
    except OSError as error:
        raise WorkspaceExtractionError("destination parent cannot be opened without following symlinks") from error
    try:
        try:
            os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise WorkspaceExtractionError("destination already exists")
    except Exception:
        os.close(parent_fd)
        raise
    temporary_name = f".{target.name}.tmp-{uuid.uuid4().hex}"
    temporary_fd: int | None = None
    temporary_created = False
    try:
        os.mkdir(temporary_name, mode=0o700, dir_fd=parent_fd)
        temporary_created = True
        directory_flags = (
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        temporary_fd = os.open(temporary_name, directory_flags, dir_fd=parent_fd)
        for path, content, mode in extracted:
            _write_member(temporary_fd, path, content, mode)
        _write_member(
            temporary_fd,
            _MANIFEST_PATH,
            manifest_bytes,
            0o444,
        )
        os.rename(
            temporary_name,
            target.name,
            src_dir_fd=parent_fd,
            dst_dir_fd=parent_fd,
        )
    except Exception as error:
        if temporary_fd is not None:
            os.close(temporary_fd)
            temporary_fd = None
        if temporary_created:
            try:
                shutil.rmtree(parent / temporary_name)
            except FileNotFoundError:
                pass
        if isinstance(error, WorkspaceExtractionError):
            raise
        raise WorkspaceExtractionError("workspace extraction failed") from error
    finally:
        if temporary_fd is not None:
            os.close(temporary_fd)
        os.close(parent_fd)

    return WorkspaceExtractionResult(
        manifest_digest=expected_manifest_digest,
        file_count=len(extracted),
        uncompressed_size_bytes=total,
        destination=str(target),
        source_revision=source_revision,
        source_repository=source_repository,
    )