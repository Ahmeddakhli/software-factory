from datetime import datetime, timedelta, timezone
import hashlib
import json
import uuid

import pytest

from software_factory import dispatch_store, service
from software_factory.db import session
from software_factory.workforce import ExecutorCandidate, plan_workforce
from software_factory.workforce_lifecycle import (
    WorkforceLifecycleError,
    bind_dispatch_attempt,
    get_workforce_plan_lifecycle,
    record_delegation_completion,
)
from software_factory.workforce_persistence import persist_workforce_plan
from software_factory.verification import TrustedVerificationAdapter


def setup_workforce_attempt(tmp_path, *, task_index=0, task_digest_override=None):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database, project_id="pilot", name="Pilot", repository="owner/repo"
    )
    item = service.create_work_item(
        database,
        project_id="pilot",
        title="Fix booking validation",
        description="Reject invalid booking input.",
        acceptance_criteria=["Invalid input is rejected"],
    )
    current = item
    for target in ("Clarifying", "Specified", "Planned", "Ready"):
        current = service.transition_work_item(
            database, work_item_id=item["work_item_id"],
            target_status=target, expected_version=current["version"],
        )
    item = service.list_work_items(database, project_id="pilot")[0]
    candidates = [
        ExecutorCandidate("analyst", "worker", ("product_analyst",), ("analysis",), hashlib.sha256(b"a").hexdigest()),
        ExecutorCandidate("developer", "worker", ("developer",), ("code_change",), hashlib.sha256(b"d").hexdigest()),
        ExecutorCandidate("qa", "worker", ("qa_engineer",), ("verification",), hashlib.sha256(b"q").hexdigest()),
        ExecutorCandidate("reviewer", "worker", ("code_reviewer",), ("review",), hashlib.sha256(b"r").hexdigest()),
    ]
    plan = plan_workforce(
        {
            "work_item_id": item["work_item_id"],
            "project_id": item["project_id"],
            "title": item["title"],
            "description": item["description"],
            "acceptance_criteria": item["acceptance_criteria"],
        },
        task_type="bugfix",
        risk="low",
        requested_autonomy="L1",
        candidates=candidates,
        qualification_verifier=lambda _claim: True,
    )
    saved = persist_workforce_plan(
        database, plan, expected_work_item_version=item["version"],
        qualification_verifier=lambda _claim: True,
    )
    delegations = plan["tasks"]
    with session(database) as connection:
        rows = connection.execute(
            "SELECT * FROM workforce_delegations WHERE plan_id = ? ORDER BY created_at, task_id",
            (saved["plan_id"],),
        ).fetchall()
    by_task = {row["task_id"]: dict(row) for row in rows}
    selected_task = delegations[task_index]
    delegation = by_task[selected_task["task_id"]]
    task_digest = task_digest_override or delegation["task_digest"]

    dispatch_id, attempt_id = str(uuid.uuid4()), str(uuid.uuid4())
    policy_digest = hashlib.sha256(b"policy").hexdigest()
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest=task_digest,
        scope={
            "project_id": "pilot",
            "work_item_id": item["work_item_id"],
            "dispatch_id": dispatch_id,
            "attempt_id": attempt_id,
            "policy_digest": policy_digest,
        },
    )
    service.decide_approval(
        database, approval_id=approval["approval_id"],
        decision="Approved", expected_version=0,
    )
    now = datetime.now(timezone.utc)
    role_map = {
        "product_analyst": "planner", "architect": "planner",
        "developer": "implementer", "docs_writer": "implementer",
        "qa_engineer": "verifier", "security_reviewer": "reviewer",
        "code_reviewer": "reviewer",
    }
    contract = {
        "schema_version": 1,
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "project_id": "pilot",
        "work_item_id": item["work_item_id"],
        "work_item_version": item["version"],
        "worker_id": delegation["executor_id"],
        "role": role_map[delegation["role_id"]],
        "task_digest": task_digest,
        "policy_digest": policy_digest,
        "approval_ids": [approval["approval_id"]],
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
        "capabilities": {
            "filesystem": {"read_paths": ["src", "tests"], "write_paths": ["src"]},
            "process": {"allowed_argv": [["python", "-m", "pytest"]], "max_processes": 1},
            "network": "deny", "model": "none", "git": "none", "deployment": "none",
        },
        "limits": {
            "wall_seconds": 600, "cpu_seconds": 300,
            "memory_mb": 2048, "max_output_bytes": 1048576,
        },
    }
    attempt = dispatch_store.create_dispatch_attempt(database, contract)
    return database, saved["plan_id"], delegation, item, attempt


def test_binds_exact_existing_dispatch_attempt_and_is_idempotent(tmp_path):
    database, plan_id, delegation, _item, attempt = setup_workforce_attempt(tmp_path)

    first = bind_dispatch_attempt(
        database, plan_id=plan_id,
        delegation_id=delegation["delegation_id"], attempt_id=attempt["attempt_id"],
    )
    replay = bind_dispatch_attempt(
        database, plan_id=plan_id,
        delegation_id=delegation["delegation_id"], attempt_id=attempt["attempt_id"],
    )

    assert first["idempotent_replay"] is False
    assert replay["idempotent_replay"] is True
    assert first["contract_digest"] == attempt["contract_digest"]


def test_rejects_attempt_with_mismatched_task_digest(tmp_path):
    database, plan_id, delegation, _item, attempt = setup_workforce_attempt(
        tmp_path, task_digest_override="f" * 64,
    )

    with pytest.raises(WorkforceLifecycleError, match="does not exactly match"):
        bind_dispatch_attempt(
            database, plan_id=plan_id,
            delegation_id=delegation["delegation_id"], attempt_id=attempt["attempt_id"],
        )


def test_dependent_task_stays_blocked_until_trusted_completion(tmp_path):
    database, plan_id, first, _item, _attempt = setup_workforce_attempt(tmp_path)
    state = get_workforce_plan_lifecycle(database, plan_id=plan_id)

    assert state["delegations"][0]["lifecycle_status"] == "ReadyForDispatch"
    assert state["delegations"][0]["dispatch_ready"] is True
    assert state["delegations"][1]["lifecycle_status"] == "BlockedDependency"
    assert state["execution_enabled"] is False
    assert state["dispatch_attempts_created"] is False


def test_fixture_verification_cannot_complete_a_delegation(tmp_path, monkeypatch):
    monkeypatch.setattr(TrustedVerificationAdapter, "assert_qualified", lambda self: None)
    database, plan_id, delegation, item, attempt = setup_workforce_attempt(tmp_path)
    bind_dispatch_attempt(
        database, plan_id=plan_id,
        delegation_id=delegation["delegation_id"], attempt_id=attempt["attempt_id"],
    )
    lease = dispatch_store.claim_dispatch_attempt(
        database, attempt_id=attempt["attempt_id"],
        worker_id=delegation["executor_id"], lease_seconds=60,
    )
    dispatch_store.finish_dispatch_attempt(
        database, attempt_id=attempt["attempt_id"],
        worker_id=delegation["executor_id"], lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"], outcome="Succeeded",
    )
    verification_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with session(database) as connection:
        connection.execute(
            """
            INSERT INTO verification_runs(
                verification_id, work_item_id, attempt_id, work_item_version,
                contract_digest, verifier_kind, trusted, result_status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'fixture', 0, 'Passed', ?)
            """,
            (verification_id, item["work_item_id"], attempt["attempt_id"],
             item["version"], attempt["contract_digest"], now),
        )
        connection.execute(
            """
            INSERT INTO verification_checks(
                check_id, verification_id, criterion_index, criterion_text,
                status, evidence_type, evidence_summary, evidence_digest, created_at
            ) VALUES (?, ?, 0, ?, 'Passed', 'fixture', 'fixture only', ?, ?)
            """,
            (str(uuid.uuid4()), verification_id, item["acceptance_criteria"][0],
             hashlib.sha256(b"fixture").hexdigest(), now),
        )

    with pytest.raises(WorkforceLifecycleError, match="trusted passing"):
        record_delegation_completion(
            database, plan_id=plan_id,
            delegation_id=delegation["delegation_id"], verification_id=verification_id,
        )


def test_trusted_completion_releases_only_direct_dependents(tmp_path, monkeypatch):
    monkeypatch.setattr(TrustedVerificationAdapter, "assert_qualified", lambda self: None)
    database, plan_id, delegation, item, attempt = setup_workforce_attempt(tmp_path)
    bind_dispatch_attempt(
        database, plan_id=plan_id,
        delegation_id=delegation["delegation_id"], attempt_id=attempt["attempt_id"],
    )
    lease = dispatch_store.claim_dispatch_attempt(
        database, attempt_id=attempt["attempt_id"],
        worker_id=delegation["executor_id"], lease_seconds=60,
    )
    dispatch_store.finish_dispatch_attempt(
        database, attempt_id=attempt["attempt_id"],
        worker_id=delegation["executor_id"], lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"], outcome="Succeeded",
    )
    verification_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with session(database) as connection:
        connection.execute(
            """
            INSERT INTO verification_runs(
                verification_id, work_item_id, attempt_id, work_item_version,
                contract_digest, verifier_kind, trusted, result_status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'trusted', 1, 'Passed', ?)
            """,
            (verification_id, item["work_item_id"], attempt["attempt_id"],
             item["version"], attempt["contract_digest"], now),
        )
        connection.execute(
            """
            INSERT INTO verification_checks(
                check_id, verification_id, criterion_index, criterion_text,
                status, evidence_type, evidence_summary, evidence_digest, created_at
            ) VALUES (?, ?, 0, ?, 'Passed', 'signed_attestation', 'trusted pass', ?, ?)
            """,
            (str(uuid.uuid4()), verification_id, item["acceptance_criteria"][0],
             hashlib.sha256(b"trusted-evidence").hexdigest(), now),
        )

    result = record_delegation_completion(
        database, plan_id=plan_id,
        delegation_id=delegation["delegation_id"], verification_id=verification_id,
    )
    state = get_workforce_plan_lifecycle(database, plan_id=plan_id)

    assert result["completed"] is True
    assert state["delegations"][0]["lifecycle_status"] == "Completed"
    assert state["delegations"][1]["lifecycle_status"] == "ReadyForDispatch"
    assert state["delegations"][1]["dispatch_ready"] is True
    assert state["completed_task_ids"] == [delegation["task_id"]]



def test_completion_stays_disabled_until_trusted_verifier_is_qualified(tmp_path):
    database, plan_id, delegation, _item, attempt = setup_workforce_attempt(tmp_path)
    bind_dispatch_attempt(
        database, plan_id=plan_id,
        delegation_id=delegation["delegation_id"], attempt_id=attempt["attempt_id"],
    )

    with pytest.raises(WorkforceLifecycleError, match="trusted verification adapter is qualified"):
        record_delegation_completion(
            database, plan_id=plan_id,
            delegation_id=delegation["delegation_id"], verification_id=str(uuid.uuid4()),
        )

def test_lifecycle_events_are_append_only(tmp_path):
    database, plan_id, delegation, _item, attempt = setup_workforce_attempt(tmp_path)
    bind_dispatch_attempt(
        database, plan_id=plan_id,
        delegation_id=delegation["delegation_id"], attempt_id=attempt["attempt_id"],
    )
    with session(database) as connection:
        event_id = connection.execute(
            "SELECT event_id FROM workforce_delegation_events WHERE delegation_id = ?",
            (delegation["delegation_id"],),
        ).fetchone()["event_id"]
        with pytest.raises(Exception, match="append-only"):
            connection.execute(
                "UPDATE workforce_delegation_events SET payload_json = '{}' WHERE event_id = ?",
                (event_id,),
            )
        with pytest.raises(Exception, match="append-only"):
            connection.execute(
                "DELETE FROM workforce_delegation_events WHERE event_id = ?",
                (event_id,),
            )
