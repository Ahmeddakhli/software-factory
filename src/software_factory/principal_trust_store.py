"""Versioned, fail-closed trust store for principal signing keys.

Schema v2 makes key lifecycle explicit. Revocation is immediate; key validity
windows are evaluated at verification time. This module never manages private keys.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from software_factory.sandbox import (
    SandboxProofError,
    TrustedEd25519AttestationVerifier,
    _unique_object_pairs,
)

_ID = re.compile(r"^[A-Za-z0-9._:@/-]{1,256}$")


def _timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise SandboxProofError(f"principal trust key {field} must be an ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise SandboxProofError(f"principal trust key {field} is invalid") from error
    if parsed.tzinfo is None:
        raise SandboxProofError(f"principal trust key {field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def load_principal_trust_store(
    path: str | Path, *, now: datetime | None = None
) -> TrustedEd25519AttestationVerifier:
    """Load schema-v2 active keys; reject revoked, inactive, malformed, or unsafe stores."""
    trust_path = Path(path).expanduser()
    if trust_path.is_symlink() or not trust_path.is_file() or trust_path.stat().st_size > 64 * 1024:
        raise SandboxProofError("principal trust store must be a regular file no larger than 64 KiB")
    try:
        file_stat = trust_path.stat()
        parent_stat = trust_path.parent.stat()
        if stat.S_IMODE(file_stat.st_mode) & 0o022 or stat.S_IMODE(parent_stat.st_mode) & 0o022:
            raise SandboxProofError("principal trust store and parent directory must not be group/world writable")
        if hasattr(os, "geteuid") and file_stat.st_uid != os.geteuid():
            raise SandboxProofError("principal trust store must be owned by the current user")
        store = json.loads(
            trust_path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object_pairs,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        if isinstance(error, SandboxProofError):
            raise
        raise SandboxProofError("principal trust store is unreadable or invalid JSON") from error
    if (
        not isinstance(store, dict)
        or set(store) != {"schema_version", "trusted_signers"}
        or type(store.get("schema_version")) is not int
        or store.get("schema_version") != 2
        or not isinstance(store.get("trusted_signers"), dict)
        or not store["trusted_signers"]
    ):
        raise SandboxProofError("principal trust store schema v2 is required")
    current_value = now or datetime.now(timezone.utc)
    if current_value.tzinfo is None:
        raise SandboxProofError("principal trust verification time must include a timezone")
    current = current_value.astimezone(timezone.utc)
    keys: dict[str, bytes] = {}
    for signer_id, item in store["trusted_signers"].items():
        if not isinstance(signer_id, str) or not _ID.fullmatch(signer_id):
            raise SandboxProofError("principal trust store contains an invalid signer ID")
        if not isinstance(item, dict) or set(item) != {
            "algorithm", "public_key", "status", "not_before", "not_after"
        }:
            raise SandboxProofError(f"principal trust key {signer_id!r} has invalid fields")
        if item.get("algorithm") != "Ed25519" or item.get("status") not in {"active", "revoked"}:
            raise SandboxProofError(f"principal trust key {signer_id!r} has invalid algorithm or status")
        starts = _timestamp(item.get("not_before"), "not_before")
        ends = _timestamp(item.get("not_after"), "not_after")
        if ends <= starts:
            raise SandboxProofError(f"principal trust key {signer_id!r} has an invalid validity window")
        encoded = item.get("public_key")
        if not isinstance(encoded, str):
            raise SandboxProofError(f"principal trust key {signer_id!r} has no public key")
        try:
            public_key = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise SandboxProofError(f"principal trust key {signer_id!r} has invalid base64") from error
        if len(public_key) != 32:
            raise SandboxProofError(f"principal trust key {signer_id!r} must contain a 32-byte public key")
        if item["status"] == "revoked" or current < starts or current >= ends:
            continue
        keys[signer_id] = public_key
    if not keys:
        raise SandboxProofError("principal trust store has no currently active signing keys")
    try:
        return TrustedEd25519AttestationVerifier(keys)
    except ValueError as error:
        raise SandboxProofError("principal trust store contains an invalid signer") from error
