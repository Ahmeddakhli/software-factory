from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from software_factory import dispatch_store, service


def create_approved_dispatch_attempt(
    database: str | Path,
    item: dict[str, Any],
    *,
    workspace: dict[str, Any] | None = None,
    artifact_store: Any | None = None,
    lease_seconds: int | None = None,
    output_limit: int = 1048576,
    work_item_version: int = 4,
    worker_id: str = "implementer-01",
    allowed_argv: list[list[str]] | None = None,
) -> dict[str, Any]:
    """Create the shared exact-scope approval and dispatch fixture used by lifecycle tests."""
    project_id = item.get("project_id", "transitx")
    dispatch_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    task_digest = "a" * 64
    policy_digest = "b" * 64
    approval_scope = {
        "project_id": project_id,
        "work_item_id": item["work_item_id"],
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "policy_digest": policy_digest,
    }
    if workspace is not None:
        approval_scope.update({
            "workspace_artifact_digest": workspace["artifact_digest"],
            "workspace_manifest_digest": workspace["manifest_digest"],
            "workspace_source_revision": workspace["source_revision"],
            "workspace_source_repository": workspace["source_repository"],
        })
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest=task_digest,
        scope=approval_scope,
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    now = datetime.now(timezone.utc)
    contract = {
        "schema_version": 1,
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "project_id": project_id,
        "work_item_id": item["work_item_id"],
        "work_item_version": work_item_version,
        "worker_id": worker_id,
        "role": "implementer",
        "task_digest": task_digest,
        "policy_digest": policy_digest,
        "approval_ids": [approval["approval_id"]],
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
        "capabilities": {
            "filesystem": {"read_paths": ["src", "tests"], "write_paths": ["src"]},
            "process": {
                "allowed_argv": allowed_argv or [["python", "-m", "pytest"]],
                "max_processes": 1,
            },
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": {
            "wall_seconds": 600,
            "cpu_seconds": 300,
            "memory_mb": 2048,
            "max_output_bytes": output_limit,
        },
    }
    if workspace is not None:
        contract["workspace"] = workspace
    if artifact_store is None:
        attempt = dispatch_store.create_dispatch_attempt(database, contract)
    else:
        attempt = dispatch_store.create_dispatch_attempt(
            database, contract, artifact_store=artifact_store
        )
    lease = None
    if lease_seconds is not None:
        lease = dispatch_store.claim_dispatch_attempt(
            database,
            attempt_id=attempt_id,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
        )
    return {
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "task_digest": task_digest,
        "policy_digest": policy_digest,
        "approval": approval,
        "contract": contract,
        "attempt": attempt,
        "lease": lease,
        "created_at": now,
    }
