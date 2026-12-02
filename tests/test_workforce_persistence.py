import hashlib
import json
import sqlite3

import pytest

from software_factory import service
from software_factory.workforce import ExecutorCandidate, plan_workforce
from software_factory.workforce_persistence import (
    WorkforcePersistenceError,
    get_workforce_plan,
    list_workforce_plans,
    persist_workforce_plan,
)


def registered_work_item(tmp_path, *, status="Planned"):
    db = tmp_path / "factory.sqlite3"
    service.initialize(db)
    service.register_project(
        db, project_id="pilot", name="Pilot", repository="owner/repo"
    )
    item = service.create_work_item(
        db,
        project_id="pilot",
        title="Fix booking validation",
        description="Reject invalid booking input.",
        acceptance_criteria=["Invalid input is rejected", "Valid input still works"],
    )
    current = item
    for target in ("Clarifying", "Specified", "Planned"):
        current = service.transition_work_item(
            db,
            work_item_id=item["work_item_id"],
            target_status=target,
            expected_version=current["version"],
        )
    if status == "Ready":
        current = service.transition_work_item(
            db,
            work_item_id=item["work_item_id"],
            target_status="Ready",
            expected_version=current["version"],
        )
    registered = service.list_work_items(db, project_id="pilot")[0]
    return db, registered


def build_plan(item, *, candidates=None):
    return plan_workforce(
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


def test_persist_plan_creates_immutable_delegations_and_audit_events(tmp_path):
    db, item = registered_work_item(tmp_path)
    plan = build_plan(item)
    result = persist_workforce_plan(db, plan, expected_work_item_version=item["version"])

    assert result["delegation_count"] == 4
    assert result["prepared_count"] == 0
    assert result["blocked_count"] == 4
    assert result["execution_enabled"] is False
    assert result["dispatch_performed"] is False

    stored = get_workforce_plan(db, plan_id=result["plan_id"])
    assert stored["plan"]["plan_digest"] == plan["plan_digest"]
    assert [row["status"] for row in stored["delegations"]] == ["BlockedUnassigned"] * 4
    assert len(list_workforce_plans(db, work_item_id=item["work_item_id"])) == 1

    with sqlite3.connect(db) as connection:
        event_types = [
            row[0] for row in connection.execute(
                "SELECT event_type FROM events WHERE aggregate_type IN ('WorkforcePlan', 'WorkforceDelegation')"
            )
        ]
    assert event_types.count("WorkforcePlanPersisted") == 1
    assert event_types.count("WorkforceDelegationPrepared") == 4


def test_persist_plan_is_idempotent_for_same_work_item_version_and_digest(tmp_path):
    db, item = registered_work_item(tmp_path)
    plan = build_plan(item)

    first = persist_workforce_plan(db, plan)
    second = persist_workforce_plan(db, plan)

    assert second["plan_id"] == first["plan_id"]
    assert second["idempotent_replay"] is True
    assert len(list_workforce_plans(db)) == 1


def test_persist_plan_records_only_qualified_assignments_as_prepared(tmp_path):
    db, item = registered_work_item(tmp_path)
    candidates = [
        ExecutorCandidate("analyst", "agent", ("product_analyst",), ("analysis",), hashlib.sha256(b"a").hexdigest()),
        ExecutorCandidate("developer", "worker", ("developer",), ("code_change",), hashlib.sha256(b"d").hexdigest()),
        ExecutorCandidate("qa", "tool", ("qa_engineer",), ("verification",), hashlib.sha256(b"q").hexdigest()),
        ExecutorCandidate("reviewer", "agent", ("code_reviewer",), ("review",), hashlib.sha256(b"r").hexdigest()),
    ]
    plan = build_plan(item, candidates=candidates)
    result = persist_workforce_plan(db, plan, qualification_verifier=lambda _claim: True)

    assert result["prepared_count"] == 1
    assert result["blocked_count"] == 3
    statuses = [row["status"] for row in get_workforce_plan(db, plan_id=result["plan_id"])["delegations"]]
    assert statuses == ["Prepared", "BlockedDependency", "BlockedDependency", "BlockedDependency"]


def test_plan_persistence_rejects_tampered_digest(tmp_path):
    db, item = registered_work_item(tmp_path)
    plan = build_plan(item)
    plan["risk"] = "critical"

    with pytest.raises(WorkforcePersistenceError, match="plan_digest"):
        persist_workforce_plan(db, plan)


def test_plan_persistence_rejects_work_item_version_race(tmp_path):
    db, item = registered_work_item(tmp_path)
    plan = build_plan(item)

    with pytest.raises(WorkforcePersistenceError, match="version changed"):
        persist_workforce_plan(db, plan, expected_work_item_version=item["version"] - 1)


def test_plan_persistence_rejects_work_item_not_ready_for_planning(tmp_path):
    db = tmp_path / "factory.sqlite3"
    service.initialize(db)
    service.register_project(db, project_id="pilot", name="Pilot", repository="owner/repo")
    item = service.create_work_item(
        db, project_id="pilot", title="Task", description="Description",
        acceptance_criteria=["Criterion"],
    )
    plan = build_plan(item)

    with pytest.raises(WorkforcePersistenceError, match="Planned or Ready"):
        persist_workforce_plan(db, plan)


def test_persisted_workforce_records_are_immutable(tmp_path):
    db, item = registered_work_item(tmp_path)
    result = persist_workforce_plan(db, build_plan(item))

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with sqlite3.connect(db) as connection:
            connection.execute(
                "UPDATE workforce_plans SET plan_json = '{}' WHERE plan_id = ?",
                (result["plan_id"],),
            )


def test_persistence_rejects_task_dependency_that_is_not_topologically_ordered(tmp_path):
    db, item = registered_work_item(tmp_path)
    plan = build_plan(item)
    plan["tasks"][0]["depends_on"] = [plan["tasks"][1]["task_id"]]
    canonical = json.dumps(
        {key: value for key, value in plan.items() if key != "plan_digest"},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    plan["plan_digest"] = hashlib.sha256(canonical.encode()).hexdigest()

    with pytest.raises(WorkforcePersistenceError, match="topologically ordered"):
        persist_workforce_plan(db, plan)



def test_persist_plan_reverifies_assigned_executor_and_fails_closed(tmp_path):
    db, item = registered_work_item(tmp_path)
    candidates = [
        ExecutorCandidate("analyst", "agent", ("product_analyst",), ("analysis",), hashlib.sha256(b"a").hexdigest()),
        ExecutorCandidate("developer", "worker", ("developer",), ("code_change",), hashlib.sha256(b"d").hexdigest()),
        ExecutorCandidate("qa", "tool", ("qa_engineer",), ("verification",), hashlib.sha256(b"q").hexdigest()),
        ExecutorCandidate("reviewer", "agent", ("code_reviewer",), ("review",), hashlib.sha256(b"r").hexdigest()),
    ]
    plan = build_plan(item, candidates=candidates)

    with pytest.raises(WorkforcePersistenceError, match="trusted qualification_verifier"):
        persist_workforce_plan(db, plan)

    with pytest.raises(WorkforcePersistenceError, match="qualification failed"):
        persist_workforce_plan(db, plan, qualification_verifier=lambda _claim: False)

    assert list_workforce_plans(db) == []
