"""Immutable SHA-256 content-addressed artifact storage."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_MAX_ARTIFACT_BYTES = 25 * 1024 * 1024


class ArtifactError(ValueError):
    """Raised when an artifact is invalid, missing, or fails integrity checks."""


class ArtifactStore:
    def __init__(
        self,
        root: str | Path,
        *,
        max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
    ):
        if type(max_artifact_bytes) is not int or max_artifact_bytes < 1:
            raise ArtifactError("max_artifact_bytes must be a positive integer")
        self.root = Path(root).expanduser().resolve()
        self.max_artifact_bytes = max_artifact_bytes

    def put_bytes(self, content: bytes) -> dict[str, Any]:
        if not isinstance(content, bytes):
            raise ArtifactError("artifact content must be bytes")
        if not content:
            raise ArtifactError("empty artifacts are not accepted")
        if len(content) > self.max_artifact_bytes:
            raise ArtifactError("artifact exceeds configured size limit")

        digest = hashlib.sha256(content).hexdigest()
        target_dir = self.root / "sha256" / digest[:2]
        target_dir.mkdir(parents=True, exist_ok=True)
        if target_dir.is_symlink() or not target_dir.resolve().is_relative_to(self.root):
            raise ArtifactError("artifact directory escapes the configured store root")
        target = target_dir / digest
        if target.is_symlink():
            raise ArtifactError("artifact target must not be a symbolic link")
        if target.exists():
            existing = self._read_verified(target, digest)
            if existing != content:
                raise ArtifactError("content-address collision or corrupt existing artifact")
            return {"digest": digest, "size_bytes": len(content), "created": False}

        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=".artifact-", dir=target_dir, delete=False
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(content)
                temporary.flush()
                os.fsync(temporary.fileno())
            if target.is_symlink():
                raise ArtifactError("artifact target must not be a symbolic link")
            os.replace(temporary_path, target)
            temporary_path = None
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

        self._read_verified(target, digest)
        return {"digest": digest, "size_bytes": len(content), "created": True}

    def put_file(self, source: str | Path) -> dict[str, Any]:
        source_path = Path(source).expanduser()
        if not source_path.is_file():
            raise ArtifactError(f"artifact source is not a regular file: {source_path}")
        if source_path.stat().st_size > self.max_artifact_bytes:
            raise ArtifactError("artifact exceeds configured size limit")
        with source_path.open("rb") as stream:
            content = stream.read(self.max_artifact_bytes + 1)
        return self.put_bytes(content)

    def get_bytes(self, digest: str) -> bytes:
        target = self._path_for(digest)
        if target.is_symlink() or not target.is_file():
            raise ArtifactError("artifact is missing or not a regular file")
        if not target.resolve().is_relative_to(self.root):
            raise ArtifactError("artifact path escapes the configured store root")
        return self._read_verified(target, digest)

    def verify(self, digest: str) -> dict[str, Any]:
        content = self.get_bytes(digest)
        return {"digest": digest, "size_bytes": len(content), "verified": True}

    def _path_for(self, digest: str) -> Path:
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ArtifactError("digest must be a lowercase SHA-256 hex string")
        return self.root / "sha256" / digest[:2] / digest

    def _read_verified(self, path: Path, expected_digest: str) -> bytes:
        if path.is_symlink():
            raise ArtifactError("artifact must not be a symbolic link")
        if path.stat().st_size > self.max_artifact_bytes:
            raise ArtifactError("stored artifact exceeds configured size limit")
        content = path.read_bytes()
        if len(content) > self.max_artifact_bytes:
            raise ArtifactError("stored artifact exceeds configured size limit")
        actual_digest = hashlib.sha256(content).hexdigest()
        if actual_digest != expected_digest:
            raise ArtifactError("artifact SHA-256 integrity check failed")
        return content
