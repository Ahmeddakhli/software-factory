"""Persistent, append-only consumption of externally attested principal assertions."""
from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any


class PrincipalAssertionReplayError(ValueError):
    """Raised when a signed principal assertion has already been consumed."""


def consume_principal_assertion(
    connection: sqlite3.Connection,
    verified: Mapping[str, Any],
    *,
    operation_kind: str,
    operation_id: str,
    consumed_at: str,
) -> None:
    """Consume a schema-v2 assertion inside the caller's active transaction.

    The unique assertion ID is the replay key. The caller must invoke this only
    after authenticating the assertion and before committing the protected
    operation, on the same SQLite connection and transaction.
    """
    if not isinstance(verified, Mapping):
        raise PrincipalAssertionReplayError("verified principal must be an object")
    assertion_id = verified.get("assertion_id")
    issuer = verified.get("issuer")
    subject_id = verified.get("subject_id")
    audience = verified.get("audience")
    session_digest = verified.get("session_binding_digest")
    claims_digest = verified.get("claims_digest")
    if not all(isinstance(value, str) and value for value in (
        assertion_id, issuer, subject_id, audience, operation_id, consumed_at
    )):
        raise PrincipalAssertionReplayError("verified principal replay metadata is incomplete")
    for field, value in (("session binding", session_digest), ("claims", claims_digest)):
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise PrincipalAssertionReplayError(f"verified principal {field} digest is invalid")
    if operation_kind not in {"sdd.revision.register", "sdd.approval.decide", "approval.operation.decide"}:
        raise PrincipalAssertionReplayError("unsupported principal assertion operation")
    try:
        connection.execute(
            """INSERT INTO principal_assertion_consumptions(
                assertion_id, issuer, subject_id, audience, session_binding_digest,
                claims_digest, operation_kind, operation_id, consumed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                assertion_id, issuer, subject_id, audience, session_digest,
                claims_digest, operation_kind, operation_id, consumed_at,
            ),
        )
    except sqlite3.IntegrityError as error:
        if "assertion_id" in str(error).lower() or "unique" in str(error).lower() or "primary key" in str(error).lower():
            raise PrincipalAssertionReplayError("principal assertion has already been consumed") from error
        raise
