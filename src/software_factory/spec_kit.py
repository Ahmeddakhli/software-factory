"""Read-only, pinned Spec Kit scaffold inventory.

This module never invokes Spec Kit, imports generated skills, writes files, or
authorizes project execution. It records provenance claims and file digests so
a later Factory-owned review can decide what (if anything) to adopt.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
SPEC_KIT_VERSION = "1.4.5"
SPEC_KIT_COMMIT = "6ba8beefff8d6408cadd62038e92d459093e33a8"
DEFAULT_MAX_FILES = 500
DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 10 * 1024 * 1024


class SpecKitInventoryError(ValueError):
    """Raised when a Spec Kit scaffold cannot be safely inventoried."""


def inventory_scaffold(
    scaffold_root: str | Path,
    *,
    source_version: str = SPEC_KIT_VERSION,
    source_commit: str = SPEC_KIT_COMMIT,
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, Any]:
    """Hash a bounded scaffold tree without executing or adopting its contents.

    The source version and commit are caller-supplied provenance claims. This
    function validates that they match the Factory's pin; it cannot prove how
    the scaffold was generated.
    """
    _validate_limits(max_files, max_file_bytes, max_total_bytes)
    if source_version != SPEC_KIT_VERSION or source_commit != SPEC_KIT_COMMIT:
        raise SpecKitInventoryError("scaffold source does not match the pinned Spec Kit release")

    supplied_root = Path(scaffold_root).expanduser()
    if supplied_root.is_symlink():
        raise SpecKitInventoryError("scaffold root must not be a symlink")
    root = supplied_root.resolve()
    if not root.is_dir():
        raise SpecKitInventoryError("scaffold root must be an existing directory")

    entries: list[dict[str, Any]] = []
    total_bytes = 0
    def _walk_error(error: OSError) -> None:
        raise SpecKitInventoryError("cannot traverse scaffold directory") from error

    for current_root, directory_names, file_names in os.walk(
        root, topdown=True, onerror=_walk_error, followlinks=False
    ):
        current = Path(current_root)
        kept_directories: list[str] = []
        for name in sorted(directory_names):
            directory = current / name
            if directory.is_symlink():
                raise SpecKitInventoryError(
                    f"scaffold contains a symlink directory: {directory.relative_to(root).as_posix()}"
                )
            if not directory.is_dir():
                raise SpecKitInventoryError(
                    f"scaffold contains a non-directory entry: {directory.relative_to(root).as_posix()}"
                )
            kept_directories.append(name)
        directory_names[:] = kept_directories

        for name in sorted(file_names):
            candidate = current / name
            relative = candidate.relative_to(root).as_posix()
            if candidate.is_symlink():
                raise SpecKitInventoryError(f"scaffold contains a symlink file: {relative}")
            if len(entries) + 1 > max_files:
                raise SpecKitInventoryError("scaffold exceeds max_files")

            digest = hashlib.sha256()
            size = 0
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            try:
                descriptor = os.open(candidate, flags)
                with os.fdopen(descriptor, "rb") as stream:
                    metadata = os.fstat(stream.fileno())
                    if not stat.S_ISREG(metadata.st_mode):
                        raise SpecKitInventoryError(f"scaffold contains a non-regular file: {relative}")
                    if metadata.st_size > max_file_bytes:
                        raise SpecKitInventoryError(f"scaffold file exceeds max_file_bytes: {relative}")
                    while chunk := stream.read(64 * 1024):
                        size += len(chunk)
                        if size > max_file_bytes:
                            raise SpecKitInventoryError(f"scaffold file exceeds max_file_bytes: {relative}")
                        if total_bytes + size > max_total_bytes:
                            raise SpecKitInventoryError("scaffold exceeds max_total_bytes")
                        digest.update(chunk)
            except OSError as error:
                raise SpecKitInventoryError(f"cannot safely read scaffold file: {relative}") from error
            if size != metadata.st_size:
                raise SpecKitInventoryError(f"scaffold file changed while being inventoried: {relative}")
            total_bytes += size
            if total_bytes > max_total_bytes:
                raise SpecKitInventoryError("scaffold exceeds max_total_bytes")

            entries.append({
                "path": relative,
                "size_bytes": size,
                "sha256": digest.hexdigest(),
                "classification": _classify(relative),
                "adopted": False,
            })

    entries.sort(key=lambda item: item["path"])
    return {
        "schema_version": SCHEMA_VERSION,
        "source": {
            "name": "github/spec-kit",
            "version": SPEC_KIT_VERSION,
            "commit": SPEC_KIT_COMMIT,
            "provenance_verified": False,
        },
        "scaffold_root_name": root.name,
        "file_count": len(entries),
        "total_bytes": total_bytes,
        "files": entries,
        "adoption": "disabled_review_required",
        "execution_performed": False,
        "network_requests_performed": False,
        "files_written": False,
    }


def verify_inventory(
    scaffold_root: str | Path,
    manifest: dict[str, Any],
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, Any]:
    """Recompute the inventory and report drift; never trust stored digests alone."""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise SpecKitInventoryError("unsupported Spec Kit inventory manifest")
    source = manifest.get("source")
    if not isinstance(source, dict):
        raise SpecKitInventoryError("inventory source metadata is missing")
    current = inventory_scaffold(
        scaffold_root,
        source_version=source.get("version"),
        source_commit=source.get("commit"),
        max_files=max_files,
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )
    fields = ("source", "scaffold_root_name", "file_count", "total_bytes", "files")
    changed = [field for field in fields if manifest.get(field) != current.get(field)]
    return {
        "valid": not changed,
        "changed_fields": changed,
        "current_file_count": current["file_count"],
        "execution_performed": False,
        "reason": "Scaffold inventory matches." if not changed else "Scaffold inventory drift detected.",
    }


def _classify(relative_path: str) -> str:
    parts = relative_path.split("/")
    if relative_path == ".specify/memory/constitution.md":
        return "factory_review_required"
    if (
        len(parts) == 3
        and parts[0:2] == [".specify", "templates"]
        and parts[2].endswith(".md")
    ):
        return "factory_review_required"
    if relative_path in {
        ".specify/integration.json",
        ".specify/workflows/speckit/workflow.yml",
    } or (
        len(parts) == 3
        and parts[0:2] == [".specify", "integrations"]
        and parts[2].endswith(".manifest.json")
    ):
        return "metadata_review_required"
    return "excluded_unreviewed"


def _validate_limits(max_files: int, max_file_bytes: int, max_total_bytes: int) -> None:
    for name, value in (
        ("max_files", max_files),
        ("max_file_bytes", max_file_bytes),
        ("max_total_bytes", max_total_bytes),
    ):
        if type(value) is not int or value < 1:
            raise SpecKitInventoryError(f"{name} must be a positive integer")
