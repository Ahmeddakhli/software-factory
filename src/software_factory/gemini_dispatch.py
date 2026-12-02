"""Factory dispatch handoff for a staged Gemini demo patch.

The model request has already completed in the orchestrator phase. The Worker
dispatch receives only a patch artifact digest and retains dispatch-v1
network/model/Git/deployment denial.
"""

from __future__ import annotations

import hashlib
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from software_factory import dispatch_store, service
from software_factory.db import session
from software_factory.artifacts import ArtifactStore
from software_factory.coordinator import Coordinator
from software_factory.gemini_demo_runtime import (
    DEMO_PROJECT_ID,
    DEMO_WORKER_ID,
    TARGET_RELATIVE,
    TESTS_RELATIVE,
    ExperimentalGeminiDemoRuntime,
)

DEMO_POLICY_DIGEST = hashlib.sha256(
    b"software-factory:gemini-demo-worker:network-deny:model-none:git-none:deploy-none:v1"
).hexdigest()


class GeminiDispatchError(RuntimeError):
    """Raised when the staged patch cannot be safely handed to the demo Worker."""


def request_demo_worker_approval(
    database_path: str | Path,
    *,
    work_item: dict[str, Any],
    patch_artifact_digest: str,
    artifact_store: ArtifactStore,
    worker_id: str = DEMO_WORKER_ID,
) -> dict[str, Any]:
    """Create a pending worker.execute approval and its exact dispatch contract."""
    if not isinstance(work_item, dict) or work_item.get("project_id") != DEMO_PROJECT_ID:
        raise GeminiDispatchError("dispatch accepts only a gemini-demo WorkItem")
    if work_item.get("status") != "Ready":
        raise GeminiDispatchError("WorkItem must be Ready before demo dispatch")
    if type(work_item.get("version")) is not int or work_item["version"] < 0:
        raise GeminiDispatchError("WorkItem version is invalid")
    if not isinstance(patch_artifact_digest, str) or len(patch_artifact_digest) != 64:
        raise GeminiDispatchError("patch artifact digest must be SHA-256")
    if any(char not in "0123456789abcdef" for char in patch_artifact_digest):
        raise GeminiDispatchError("patch artifact digest must be lowercase SHA-256")
    if worker_id != DEMO_WORKER_ID:
        raise GeminiDispatchError("only the fixed gemini-demo-worker is allowed")
    if not isinstance(artifact_store, ArtifactStore):
        raise GeminiDispatchError("an ArtifactStore is required to verify the staged patch")
    try:
        artifact_store.verify(patch_artifact_digest)
    except Exception as error:
        raise GeminiDispatchError("staged patch artifact is missing or invalid") from error

    dispatch_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    scope = {
        "project_id": DEMO_PROJECT_ID,
        "work_item_id": work_item["work_item_id"],
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "policy_digest": DEMO_POLICY_DIGEST,
    }
    approval = service.request_approval(
        database_path,
        work_item_id=work_item["work_item_id"],
        action="worker.execute",
        subject_digest=patch_artifact_digest,
        scope=scope,
        ttl_seconds=3600,
    )

    now = datetime.now(timezone.utc)
    contract = {
        "schema_version": 1,
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "project_id": DEMO_PROJECT_ID,
        "work_item_id": work_item["work_item_id"],
        "work_item_version": work_item["version"],
        "worker_id": worker_id,
        "role": "implementer",
        "task_digest": patch_artifact_digest,
        "policy_digest": DEMO_POLICY_DIGEST,
        "approval_ids": [approval["approval_id"]],
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=15)).isoformat(),
        "capabilities": {
            "filesystem": {
                "read_paths": [TARGET_RELATIVE, TESTS_RELATIVE],
                "write_paths": [TARGET_RELATIVE],
            },
            "process": {
                "allowed_argv": [[sys.executable, "-m", "pytest", "-q", TESTS_RELATIVE]],
                "max_processes": 1,
            },
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": {
            "wall_seconds": 120,
            "cpu_seconds": 90,
            "memory_mb": 512,
            "max_output_bytes": 131072,
        },
    }
    return {
        "approval": approval,
        "dispatch_contract": contract,
        "worker_id": worker_id,
        "runtime": "experimental_unisolated",
        "requires_human_approval": True,
    }


def enqueue_approved_demo_dispatch(
    database_path: str | Path,
    *,
    dispatch_contract: dict[str, Any],
) -> dict[str, Any]:
    """Persist the dispatch; dispatch_store atomically consumes worker.execute approval."""
    if not isinstance(dispatch_contract, dict):
        raise GeminiDispatchError("dispatch_contract must be an object")
    if dispatch_contract.get("project_id") != DEMO_PROJECT_ID:
        raise GeminiDispatchError("dispatch accepts only the fixed gemini-demo project")
    try:
        attempt = dispatch_store.create_dispatch_attempt(database_path, dispatch_contract)
        return attempt
    except (ValueError, KeyError) as error:
        raise GeminiDispatchError(f"demo dispatch was not enqueued: {error}") from error


def run_approved_demo_dispatch(
    database_path: str | Path,
    *,
    artifact_store: ArtifactStore,
    worker_id: str = DEMO_WORKER_ID,
    work_item_id: str,
    demo_mode_enabled: bool = False,
    demo_root: str | Path | None = None,
) -> dict[str, Any]:
    """Run one queued demo attempt through the real Factory Coordinator."""
    if worker_id != DEMO_WORKER_ID:
        raise GeminiDispatchError("only the fixed gemini-demo-worker is allowed")
    runtime = ExperimentalGeminiDemoRuntime(
        artifact_store,
        enabled=demo_mode_enabled,
        demo_root=demo_root,
    )
    coordinator = Coordinator(database_path, runtime)
    work_item_started = False
    try:
        # Check explicit demo-mode opt-in before changing the WorkItem lifecycle.
        runtime.assert_qualified()
        with session(database_path) as connection:
            active = connection.execute(
                "SELECT attempt_id FROM dispatch_attempts WHERE status = 'Running' LIMIT 1"
            ).fetchone()
            global_queued = connection.execute(
                "SELECT attempt_id, work_item_id FROM dispatch_attempts "
                "WHERE worker_id = ? AND status = 'Created' ORDER BY created_at, attempt_id",
                (worker_id,),
            ).fetchall()
        if active is not None:
            raise GeminiDispatchError("global Coordinator concurrency limit is occupied")
        if len(global_queued) != 1 or global_queued[0]["work_item_id"] != work_item_id:
            raise GeminiDispatchError("exactly one globally queued demo dispatch is required")
        queued = [
            item for item in dispatch_store.list_dispatch_attempts(
                database_path, work_item_id=work_item_id
            )
            if item["worker_id"] == worker_id and item["status"] == "Created"
        ]
        if len(queued) != 1:
            raise GeminiDispatchError("exactly one queued demo dispatch is required")
        queued_attempt = queued[0]
        with session(database_path) as connection:
            work_item = connection.execute(
                "SELECT status, version, project_id FROM work_items WHERE work_item_id = ?",
                (work_item_id,),
            ).fetchone()
        if (
            work_item is None
            or work_item["project_id"] != DEMO_PROJECT_ID
            or work_item["status"] != "Ready"
            or work_item["version"] != queued_attempt["contract"]["work_item_version"]
        ):
            raise GeminiDispatchError("demo WorkItem is not Ready at the dispatch contract version")
        service.transition_work_item(
            database_path,
            work_item_id=work_item_id,
            target_status="InProgress",
            expected_version=work_item["version"],
            reason="Approved Gemini demo patch dispatched to experimental runtime",
        )
        work_item_started = True
        result = coordinator.run_next(worker_id=worker_id, lease_seconds=120)
        attempt_id = result.get("attempt_id")
        if attempt_id != queued_attempt["attempt_id"]:
            raise GeminiDispatchError("Coordinator did not claim the expected demo attempt")
        attempt = dispatch_store.get_dispatch_attempt(
            database_path, attempt_id=attempt_id
        )
        contract = attempt["contract"]
        with session(database_path) as connection:
            row = connection.execute(
                "SELECT status, version FROM work_items WHERE work_item_id = ?",
                (attempt["work_item_id"],),
            ).fetchone()
        if row is None:
            raise GeminiDispatchError("dispatched WorkItem disappeared")
        lifecycle = []
        if result.get("status") == "Succeeded" and row["status"] == "InProgress":
            verifying = service.transition_work_item(
                database_path,
                work_item_id=attempt["work_item_id"],
                target_status="Verifying",
                expected_version=row["version"],
                reason="Experimental Gemini demo tests passed",
            )
            lifecycle.append(verifying)
            review = service.transition_work_item(
                database_path,
                work_item_id=attempt["work_item_id"],
                target_status="InReview",
                expected_version=verifying["version"],
                reason="Patch and execution evidence require human review",
            )
            lifecycle.append(review)
        elif result.get("status") == "Failed" and row["status"] == "InProgress":
            blocked = service.transition_work_item(
                database_path,
                work_item_id=attempt["work_item_id"],
                target_status="Blocked",
                expected_version=row["version"],
                reason="Experimental Gemini demo runtime failed; inspect execution evidence",
            )
            lifecycle.append(blocked)
        return {
            **result,
            "runtime": "experimental_unisolated",
            "work_item_id": attempt["work_item_id"],
            "work_item_lifecycle": lifecycle,
            "work_item_final_status": lifecycle[-1]["status"] if lifecycle else row["status"],
            "dispatch_attempt_id": attempt_id,
            "fencing_token": attempt.get("fencing_token"),
            "contract_digest": attempt.get("contract_digest"),
        }
    except Exception as error:
        if work_item_started:
            with session(database_path) as connection:
                current = connection.execute(
                    "SELECT status, version FROM work_items WHERE work_item_id = ?",
                    (work_item_id,),
                ).fetchone()
            if current is not None and current["status"] == "InProgress":
                service.transition_work_item(
                    database_path,
                    work_item_id=work_item_id,
                    target_status="Blocked",
                    expected_version=current["version"],
                    reason="Experimental Gemini dispatch did not complete; inspect attempt evidence",
                )
        if isinstance(error, GeminiDispatchError):
            raise
        raise GeminiDispatchError(
            f"Coordinator could not run the demo dispatch: {type(error).__name__}"
        ) from error
