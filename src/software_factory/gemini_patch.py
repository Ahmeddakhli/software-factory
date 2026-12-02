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
    _validate_demo_greet_source(replacement)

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



def _validate_demo_greet_source(source: str) -> None:
    """Allow only the intended, side-effect-free greet(name.strip()) demo edit."""
    try:
        module = ast.parse(source)
    except SyntaxError:
        raise GeminiPatchError("replacement is not valid Python syntax") from None

    body = list(module.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body.pop(0)
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef):
        raise GeminiPatchError("replacement must contain only the greet function")
    function = body[0]
    args = function.args
    if (
        function.name != "greet"
        or function.decorator_list
        or function.type_comment is not None
        or args.posonlyargs
        or len(args.args) != 1
        or args.args[0].arg != "name"
        or not isinstance(args.args[0].annotation, ast.Name)
        or args.args[0].annotation.id != "str"
        or args.vararg is not None
        or args.kwonlyargs
        or args.kw_defaults
        or args.kwarg is not None
        or args.defaults
        or not isinstance(function.returns, ast.Name)
        or function.returns.id != "str"
    ):
        raise GeminiPatchError("replacement changes the fixed greet function signature")

    statements = list(function.body)
    if statements and isinstance(statements[0], ast.Expr) and isinstance(statements[0].value, ast.Constant) and isinstance(statements[0].value.value, str):
        statements.pop(0)
    if len(statements) != 1 or not isinstance(statements[0], ast.Return):
        raise GeminiPatchError("greet must contain only its fixed return expression")
    value = statements[0].value
    if not isinstance(value, ast.JoinedStr) or len(value.values) != 3:
        raise GeminiPatchError("greet must return the fixed greeting format")
    prefix, formatted, suffix = value.values
    if (
        not isinstance(prefix, ast.Constant) or prefix.value != "Hello, "
        or not isinstance(formatted, ast.FormattedValue)
        or formatted.conversion != -1
        or formatted.format_spec is not None
        or not isinstance(formatted.value, ast.Call)
        or formatted.value.args
        or formatted.value.keywords
        or not isinstance(formatted.value.func, ast.Attribute)
        or formatted.value.func.attr != "strip"
        or not isinstance(formatted.value.func.value, ast.Name)
        or formatted.value.func.value.id != "name"
        or not isinstance(suffix, ast.Constant) or suffix.value != "!"
    ):
        raise GeminiPatchError("greet must return Hello, name.strip(), with the fixed format")
