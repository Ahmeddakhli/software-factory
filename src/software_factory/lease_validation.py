"""Pre-execution validation for lease-bound runtime entrypoints."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from software_factory import dispatch_store
from software_factory.db import session
from software_factory.service import _now


def assert_active_dispatch_lease(
    database_path: str | Path,
    *,
    attempt_id: str,
    worker_id: str,
    lease_token: str,
    fencing_token: int,
) -> None:
    """Reject stale, forged, expired, or mismatched leases before runtime work starts."""
    if not isinstance(attempt_id, str) or not attempt_id.strip():
        raise ValueError("attempt_id must not be empty")
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id must not be empty")

    now = _now()
    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = dispatch_store._select_attempt(connection, attempt_id.strip())
        if row is None:
            raise ValueError(f"Unknown dispatch attempt: {attempt_id}")
        dispatch_store._verify_lease(
            row, worker_id.strip(), lease_token, fencing_token, now
        )
        contract = json.loads(row["contract_json"])
        if datetime.fromisoformat(contract["expires_at"]) <= datetime.fromisoformat(now):
            raise ValueError("dispatch contract has expired")
