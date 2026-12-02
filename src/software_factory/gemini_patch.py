"""Digest-bound staging for the single Gemini demo patch target."""

from __future__ import annotations

import ast
import hashlib
import json
from typing import Any

from software_factory.artifacts import ArtifactStore, ArtifactError
from software_factory.gemini_demo_runtime import (
    MAX_PATCH_BYTES,
    TARGET_RELATIVE,
)


class GeminiPatchError(ValueError):
    """Raised when generated content cannot be staged as the demo patch."""


def stage_demo_patch(
    artifact_store: ArtifactStore,
    *,
    original: bytes,
    replacement: str,
) -> dict[str, Any]:
    """Store a validated complete-file replacement as an immutable artifact."""
    if not isinstance(artifact_store, ArtifactStore):
        raise GeminiPatchError("artifact_store must be an ArtifactStore")
    if not isinstance(original, bytes) or not original or len(original) > 32 * 1024:
        raise GeminiPatchError("original demo source must contain 1-32768 bytes")
    if not isinstance(replacement, str) or not replacement.strip():
        raise GeminiPatchError("replacement must be non-empty UTF-8 text")
    replacement_bytes = replacement.encode("utf-8")
    if len(replacement_bytes) > MAX_PATCH_BYTES:
        raise GeminiPatchError("replacement exceeds the demo patch size limit")
    if original == replacement_bytes:
        raise GeminiPatchError("replacement does not change the demo source")
    try:
        ast.parse(replacement)
    except SyntaxError:
        raise GeminiPatchError("replacement is not valid Python syntax") from None

    patch = {
        "schema_version": 1,
        "target": TARGET_RELATIVE,
        "original_sha256": hashlib.sha256(original).hexdigest(),
        "replacement_sha256": hashlib.sha256(replacement_bytes).hexdigest(),
        "replacement_utf8": replacement,
    }
    encoded = json.dumps(
        patch, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    try:
        stored = artifact_store.put_bytes(encoded)
    except ArtifactError as error:
        raise GeminiPatchError("patch artifact could not be stored") from error
    return {
        "artifact_digest": stored["digest"],
        "artifact_size_bytes": stored["size_bytes"],
        "target": TARGET_RELATIVE,
        "original_sha256": patch["original_sha256"],
        "replacement_sha256": patch["replacement_sha256"],
    }
