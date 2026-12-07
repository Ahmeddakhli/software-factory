"""Run one bounded Software Factory Worker attempt in ephemeral GitHub Actions CI."""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from software_factory import dispatch_store, service
from software_factory.experimental_runtime import ExperimentalCiRuntime
from software_factory.coordinator import Coordinator


def main() -> int:
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    database = Path(tempfile.mkdtemp(prefix="sf-experimental-")) / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="software-factory",
        name="Software Factory",
        repository="Ahmeddakhli/software-factory",
    )
    item = service.create_work_item(
        database,
        project_id="software-factory",
        title="Experimental Worker: execute the repository test suite",
        description=(
            "Run the fixed, allowlisted pytest verification command on an "
            "ephemeral GitHub Actions runner. No source edits or deployment."
        ),
        acceptance_criteria=[
            "The dispatch attempt completes with exit code zero.",
            "The command is exactly python -m pytest.",
        ],
    )
    for version, target in enumerate(["Clarifying", "Specified", "Planned", "Ready"]):
        item = service.transition_work_item(
            database,
            work_item_id=item["work_item_id"],
            target_status=target,
            expected_version=version,
        )

    dispatch_id, attempt_id = str(uuid.uuid4()), str(uuid.uuid4())
    task_digest, policy_digest = "a" * 64, "b" * 64
    scope = {
        "project_id": "software-factory",
        "work_item_id": item["work_item_id"],
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "policy_digest": policy_digest,
    }
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest=task_digest,
        scope=scope,
        ttl_seconds=900,
    )
    # CI has no host-authenticated owner identity provider. Never let the smoke
    # script approve its own worker.execute request or create an executable attempt.
    print(json.dumps({
        "status": "Blocked",
        "approval_id": approval["approval_id"],
        "reason": (
            "host-authenticated owner approval is required; caller-asserted CI "
            "self-approval cannot authorize Worker execution"
        ),
        "dispatch_created": False,
        "worker_executed": False,
    }, ensure_ascii=False, indent=2))
    return 2
    now = datetime.now(timezone.utc)
    contract = {
        "schema_version": 1,
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "project_id": "software-factory",
        "work_item_id": item["work_item_id"],
        "work_item_version": item["version"],
        "worker_id": "experimental-ci-worker",
        "role": "verifier",
        "task_digest": task_digest,
        "policy_digest": policy_digest,
        "approval_ids": [approval["approval_id"]],
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
        "capabilities": {
            "filesystem": {"read_paths": ["src", "tests", "scripts"], "write_paths": []},
            "process": {"allowed_argv": [["python", "-m", "pytest"]], "max_processes": 1},
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": {
            "wall_seconds": 180,
            "cpu_seconds": 180,
            "memory_mb": 2048,
            "max_output_bytes": 65536,
        },
    }
    dispatch_store.create_dispatch_attempt(database, contract)
    result = Coordinator(
        database, ExperimentalCiRuntime(workspace)
    ).run_next(worker_id="experimental-ci-worker")
    print(json.dumps({
        "work_item_id": item["work_item_id"],
        "attempt_id": attempt_id,
        "worker": "experimental-ci-worker",
        "runtime": result.get("runtime"),
        "status": result.get("status"),
        "execution": result.get("execution"),
        "execution_scope": "fixed pytest command; ephemeral GitHub Actions runner",
        "security_note": (
            "Experimental runner, not a qualified sandbox. No secrets are passed "
            "to the subprocess; network/filesystem isolation is not claimed."
        ),
    }, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "Succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
