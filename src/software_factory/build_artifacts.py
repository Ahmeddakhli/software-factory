"""Verified materialization of immutable static build artifacts."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from software_factory.artifacts import ArtifactStore
from software_factory.workspace_extract import safe_extract_workspace_archive

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_REVISION = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_BLOCKED_PARTS = {
    ".git", ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".docker",
    ".config", ".terraform", "secrets",
}
_BLOCKED_NAMES = {
    ".ds_store", "id_rsa", "id_ed25519", "credentials", "credentials.json",
    "secrets.json", "service-account.json", ".npmrc", ".pypirc", ".netrc",
    ".git-credentials", ".envrc", "auth.json", "local.settings.json",
}
_BLOCKED_SUFFIXES = {
    ".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".tfstate",
    ".secret", ".env", ".sqlite", ".sqlite3", ".db", ".log",
}
_REQUIRED_KEYS = {
    "schema_version",
    "format",
    "profile",
    "output_directory",
    "archive_digest",
    "manifest_digest",
    "file_count",
    "source_repository",
    "source_revision",
    "entrypoint",
}


class BuildArtifactError(ValueError):
    """Raised when a stored build artifact cannot be safely materialized."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BuildArtifactError("build artifact descriptor contains duplicate JSON keys")
        result[key] = value
    return result


def validate_static_build_tree(root: str | Path) -> dict[str, Any]:
    """Reject secret-bearing or non-regular content before a static artifact is stored or deployed."""
    directory = Path(root)
    if directory.is_symlink() or not directory.is_dir():
        raise BuildArtifactError("static build root must be a regular directory")
    file_count = 0
    total_bytes = 0
    for item in directory.rglob("*"):
        if item.is_symlink():
            raise BuildArtifactError("static build output must not contain symbolic links")
        relative = item.relative_to(directory)
        relative_name = relative.as_posix()
        if relative_name in {"__software_factory__", "__software_factory__/manifest.json"}:
            continue
        parts = tuple(part.lower() for part in relative.parts)
        if "__software_factory__" in parts:
            raise BuildArtifactError("static build output contains unexpected Factory metadata")
        if any(part in _BLOCKED_PARTS for part in parts):
            raise BuildArtifactError("static build output contains a protected directory")
        if item.is_dir():
            continue
        if not item.is_file():
            raise BuildArtifactError("static build output contains a special file")
        name = item.name.lower()
        if (
            name in _BLOCKED_NAMES
            or any(part.startswith(".env") for part in parts)
            or item.suffix.lower() in _BLOCKED_SUFFIXES
        ):
            raise BuildArtifactError("static build output contains a protected file")
        file_count += 1
        total_bytes += item.stat().st_size
        if file_count > 20_000 or total_bytes > 100 * 1024 * 1024:
            raise BuildArtifactError("static build output exceeds the configured file or size limit")
    entrypoint = directory / "index.html"
    if entrypoint.is_symlink() or not entrypoint.is_file():
        raise BuildArtifactError("static build output does not contain a regular root index.html")
    return {"file_count": file_count, "total_bytes": total_bytes}


def _load_descriptor(artifact_store: ArtifactStore, descriptor_digest: str) -> dict[str, Any]:
    try:
        raw = artifact_store.get_bytes(descriptor_digest)
        descriptor = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BuildArtifactError("build artifact descriptor is not valid UTF-8 JSON") from error
    if not isinstance(descriptor, dict) or set(descriptor) != _REQUIRED_KEYS:
        raise BuildArtifactError("build artifact descriptor has an invalid schema")
    if type(descriptor["schema_version"]) is not int or descriptor["schema_version"] != 1:
        raise BuildArtifactError("unsupported build artifact descriptor version")
    if descriptor["format"] != "software-factory-static-build" or descriptor["profile"] != "static_spa":
        raise BuildArtifactError("unsupported build artifact format or profile")
    if descriptor["entrypoint"] != "index.html":
        raise BuildArtifactError("static build entrypoint must be index.html")
    for key in ("archive_digest", "manifest_digest"):
        if not isinstance(descriptor[key], str) or not _DIGEST.fullmatch(descriptor[key]):
            raise BuildArtifactError(f"{key} must be a lowercase SHA-256 digest")
    if type(descriptor["file_count"]) is not int or not 1 <= descriptor["file_count"] <= 20_000:
        raise BuildArtifactError("build artifact file_count is outside the supported range")
    if not isinstance(descriptor["source_repository"], str) or not _REPOSITORY.fullmatch(
        descriptor["source_repository"]
    ):
        raise BuildArtifactError("build artifact source repository is invalid")
    if not isinstance(descriptor["source_revision"], str) or not _REVISION.fullmatch(
        descriptor["source_revision"]
    ):
        raise BuildArtifactError("build artifact source revision is invalid")
    output_directory = descriptor["output_directory"]
    if not isinstance(output_directory, str) or not output_directory or "\\" in output_directory:
        raise BuildArtifactError("build artifact output directory is invalid")
    relative = PurePosixPath(output_directory)
    if (
        relative.is_absolute()
        or not relative.parts
        or len(output_directory) > 256
        or relative.as_posix() != output_directory
        or any(part in {"", ".", ".."} for part in relative.parts)
        or any(part.lower() in _BLOCKED_PARTS or part.lower().startswith(".env") for part in relative.parts)
        or any(ord(char) < 32 for char in output_directory)
    ):
        raise BuildArtifactError("build artifact output directory is invalid")
    return descriptor


def materialize_static_build_artifact(
    artifact_store: ArtifactStore,
    descriptor_digest: str,
    destination: str | Path,
) -> dict[str, Any]:
    """Verify a stored build descriptor and extract its archive into a new directory."""
    if not isinstance(artifact_store, ArtifactStore):
        raise BuildArtifactError("artifact_store must be an ArtifactStore")
    descriptor = _load_descriptor(artifact_store, descriptor_digest)
    archive = artifact_store.get_bytes(descriptor["archive_digest"])
    target = Path(destination).expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise BuildArtifactError("build output destination must be a new directory")

    with tempfile.TemporaryDirectory(prefix="sf-build-materialize-check-") as temporary:
        validation_target = Path(temporary) / "output"
        validation = safe_extract_workspace_archive(
            archive,
            validation_target,
            expected_archive_digest=descriptor["archive_digest"],
            expected_manifest_digest=descriptor["manifest_digest"],
            expected_source_repository=descriptor["source_repository"],
            expected_source_revision=descriptor["source_revision"],
        )
        if validation.file_count != descriptor["file_count"]:
            raise BuildArtifactError("build artifact file count does not match its descriptor")
        entrypoint = validation_target / descriptor["entrypoint"]
        tree = validate_static_build_tree(validation_target)
        if tree["file_count"] != descriptor["file_count"]:
            raise BuildArtifactError("static build output file count does not match its descriptor")

    extraction = safe_extract_workspace_archive(
        archive,
        target,
        expected_archive_digest=descriptor["archive_digest"],
        expected_manifest_digest=descriptor["manifest_digest"],
        expected_source_repository=descriptor["source_repository"],
        expected_source_revision=descriptor["source_revision"],
    )
    if extraction.file_count != descriptor["file_count"]:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        raise BuildArtifactError("materialized build artifact file count changed")
    return {
        "materialized": True,
        "destination": str(target),
        "descriptor_digest": descriptor_digest,
        "archive_digest": descriptor["archive_digest"],
        "manifest_digest": descriptor["manifest_digest"],
        "file_count": extraction.file_count,
        "source_repository": descriptor["source_repository"],
        "source_revision": descriptor["source_revision"],
        "entrypoint": str(target / descriptor["entrypoint"]),
    }
