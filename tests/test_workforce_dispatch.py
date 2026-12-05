import hashlib
import uuid

import pytest

from software_factory import service
from software_factory.workforce import ExecutorCandidate, plan_workforce
from software_factory.workforce_dispatch import (
    WorkforceDispatchError,
    prepare_dispatch_contract,
)
from software_factory.workforce_persistence import (
    get_workforce_plan,
    persist_workforce_plan,
)


def persisted_ready_delegation(tmp_path):
    db = tmp_path / "factory.sqlite3"
    service.initialize(db)
    service.register_project(db, project_id="pilot", name="Pilot", repository="owner/repo")
    item = service.create_work_item(
        db,
        project_id="pilot",
        title="Fix booking validation",
        description="Reject invalid input.",
        acceptance_criteria=["Invalid input is rejected"],
    )
    current = item
    for target in ("Clarifying", "Specified", "Planned"):
        current = service.transition_work_item(
            db, work_item_id=item["work_item_id"],
            target_status=target, expected_version=current["version"],
        )
    item = service.list_work_items(db, project_id="pilot")[0]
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
    saved = persist_workforce_plan(db, plan, qualification_verifier=lambda _claim: True)
    record = get_workforce_plan(db, plan_id=saved["plan_id"])
    delegation = record["delegations"][0]
    return db, record, delegation


def dispatch_inputs(delegation):
    return {
        "worker_id": delegation["executor_id"],
        "dispatch_id": str(uuid.uuid4()),
        "attempt_id": str(uuid.uuid4()),
        "policy_digest": hashlib.sha256(b"policy").hexdigest(),
        "approval_ids": [str(uuid.uuid4())],
        "created_at": "2026-12-02T12:00:00+00:00",
        "expires_at": "2026-12-02T13:00:00+00:00",
        "capabilities": {
            "filesystem": {"read_paths": ["src"], "write_paths": ["src"]},
            "process": {"allowed_argv": [], "max_processes": 0},
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": {
            "wall_seconds": 30,
            "cpu_seconds": 20,
            "memory_mb": 256,
            "max_output_bytes": 4096,
        },
    }


def test_prepares_existing_dispatch_contract_for_ready_worker_delegation(tmp_path):
    _, record, delegation = persisted_ready_delegation(tmp_path)

    contract = prepare_dispatch_contract(record, delegation, **dispatch_inputs(delegation))

    assert contract["role"] == "planner"
    assert contract["worker_id"] == "analyst"
    assert contract["work_item_id"] == record["work_item_id"]
    assert contract["work_item_version"] == record["work_item_version"]
    assert contract["task_digest"] == delegation["task_digest"]
    assert contract["capabilities"]["network"] == "deny"
    assert contract["capabilities"]["model"] == "none"
    assert contract["capabilities"]["git"] == "none"
    assert contract["capabilities"]["deployment"] == "none"


def test_rejects_delegation_until_dependencies_are_completed(tmp_path):
    _, record, _ = persisted_ready_delegation(tmp_path)
    blocked = record["delegations"][1]

    with pytest.raises(WorkforceDispatchError, match="only Prepared"):
        prepare_dispatch_contract(record, blocked, **dispatch_inputs(blocked))


def test_rejects_non_worker_executor_kind(tmp_path):
    _, record, delegation = persisted_ready_delegation(tmp_path)
    delegation["executor_kind"] = "agent"
    record["delegations"][0]["executor_kind"] = "agent"

    with pytest.raises(WorkforceDispatchError, match="only Worker"):
        prepare_dispatch_contract(record, delegation, **dispatch_inputs(delegation))


def test_rejects_worker_identity_mismatch(tmp_path):
    _, record, delegation = persisted_ready_delegation(tmp_path)
    values = dispatch_inputs(delegation)
    values["worker_id"] = "different-worker"

    with pytest.raises(WorkforceDispatchError, match="exactly match"):
        prepare_dispatch_contract(record, delegation, **values)


def test_rejects_tampered_task_payload(tmp_path):
    _, record, delegation = persisted_ready_delegation(tmp_path)
    delegation["task"]["description"] = "Run arbitrary commands"
    record["delegations"][0]["task"]["description"] = "Run arbitrary commands"

    with pytest.raises(WorkforceDispatchError, match="task digest"):
        prepare_dispatch_contract(record, delegation, **dispatch_inputs(delegation))


def test_rejects_delegation_from_another_persisted_plan(tmp_path):
    _, record, delegation = persisted_ready_delegation(tmp_path)
    other = dict(delegation)
    other["delegation_id"] = str(uuid.uuid4())

    with pytest.raises(WorkforceDispatchError, match="does not belong"):
        prepare_dispatch_contract(record, other, **dispatch_inputs(other))


def test_contract_builder_does_not_create_dispatch_attempt(tmp_path):
    db, record, delegation = persisted_ready_delegation(tmp_path)
    contract = prepare_dispatch_contract(record, delegation, **dispatch_inputs(delegation))

    from software_factory.dispatch_store import list_dispatch_attempts

    assert list_dispatch_attempts(db, work_item_id=record["work_item_id"]) == []
    assert contract["contract_digest"]


def test_rejects_dispatch_of_blocked_unassigned_delegation(tmp_path):
    _, record, _ = persisted_ready_delegation(tmp_path)
    unassigned = record["delegations"][0]
    unassigned["status"] = "BlockedUnassigned"
    unassigned["executor_id"] = None

    with pytest.raises(WorkforceDispatchError):
        prepare_dispatch_contract(record, unassigned, **dispatch_inputs({"executor_id": "analyst"}))
