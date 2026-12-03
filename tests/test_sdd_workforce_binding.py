from __future__ import annotations

import sqlite3

import pytest

from software_factory import service
from software_factory.sdd_preview import preview_sdd_bundle
from software_factory.workforce import plan_workforce
from software_factory.workforce_persistence import get_workforce_plan, persist_workforce_plan
from software_factory.sdd_revision_registry import register_sdd_revision
from software_factory.readiness import readiness_status


def registered_work_item(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database, project_id="pilot", name="Pilot",
        repository="https://github.com/example/pilot",
    )
    item = service.create_work_item(
        database, project_id="pilot", title="Fix booking validation",
        description="Reject invalid booking input.",
        acceptance_criteria=["Invalid input is rejected", "Valid input still works"],
    )
    current = item
    for target in ("Clarifying", "Specified", "Planned"):
        current = service.transition_work_item(
            database, work_item_id=item["work_item_id"],
            target_status=target, expected_version=current["version"],
        )
    item = service.list_work_items(database, project_id="pilot")[0]
    return database, item


def sdd_bundle(item):
    spec = {
        "schema_version": 1, "artifact_type": "specification",
        "artifact_id": "pilot.booking.spec.v1", "project_id": "pilot",
        "work_item_id": item["work_item_id"], "title": "Booking validation",
        "problem_statement": "Reject invalid booking input without breaking valid bookings.",
        "goals": ["Reject invalid input.", "Preserve valid booking behavior."],
        "non_goals": ["Change payment processing."],
        "requirements": [
            {"id": "REQ-001", "statement": "Reject invalid booking input.", "kind": "functional", "priority": "P1"},
            {"id": "REQ-002", "statement": "Preserve valid booking behavior.", "kind": "reliability", "priority": "P1"},
        ],
        "acceptance_criteria": [
            {"id": "AC-001", "requirement_ids": ["REQ-001"], "given": "input is invalid", "when": "booking is submitted", "then": "the booking is rejected", "verification_method": "unit test"},
            {"id": "AC-002", "requirement_ids": ["REQ-002"], "given": "input is valid", "when": "booking is submitted", "then": "the booking succeeds", "verification_method": "integration test"},
        ],
        "success_criteria": [{"id": "SC-001", "metric": "booking validation", "target": "both cases behave correctly", "measurement": "automated tests"}],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    }
    roles = ["analyst", "architect", "implementer", "verifier", "reviewer"]
    tasks = []
    previous = None
    for index, role in enumerate(roles, start=1):
        criterion = "AC-001" if index <= 3 else "AC-002"
        requirement = "REQ-001" if index <= 3 else "REQ-002"
        tasks.append({
            "id": f"TASK-{index:03d}",
            "title": f"{role.title()} booking validation",
            "outcome": f"{role} contribution is completed and verifiable.",
            "requirement_ids": [requirement],
            "acceptance_criteria_ids": [criterion],
            "depends_on": [previous] if previous else [],
            "executor_role": role,
            "risk_level": "low",
            "verification_method": "Automated tests.",
            "parallelizable": False,
            "technical_enabler_rationale": None,
        })
        previous = f"TASK-{index:03d}"
    dag = {
        "schema_version": 1, "artifact_type": "task_dag",
        "artifact_id": "pilot.booking.tasks.v1",
        "work_item_id": item["work_item_id"],
        "specification_id": spec["artifact_id"], "tasks": tasks,
    }
    plan = {
        "schema_version": 1, "artifact_type": "technical_plan",
        "artifact_id": "pilot.booking.plan.v1", "project_id": "pilot",
        "work_item_id": item["work_item_id"], "specification_id": spec["artifact_id"],
        "summary": "Implement bounded booking validation.",
        "affected_components": [{"id": "COMP-001", "path": "src/booking/validation.py", "change": "Add input validation."}],
        "data_changes": [], "security_controls": ["Reject malformed and out-of-range input."],
        "runtime_requirements": {
            "target_environment": "development", "required_isolation": "none",
            "network_access": "none", "secrets_required": False,
        },
        "model_and_egress": {
            "model_required": False, "data_classification": "internal",
            "remote_egress": "not_required", "provider_constraints": [],
            "estimated_cost_microusd": 0,
        },
        "verification_strategy": ["Test invalid input.", "Test valid input."],
        "rollout_and_recovery": {
            "rollout_strategy": "Preview after review.", "health_checks": ["Booking endpoint health check passes."],
            "rollback_strategy": "Restore prior application revision.", "rollback_trigger": "Validation regression.",
        },
        "alternatives": [{"id": "ALT-001", "option": "Client-side-only validation.", "rationale_for_rejection": "Server-side validation remains authoritative."}],
        "policy_check": {"status": "ready_for_review", "findings": [], "independent_review_required": False},
    }
    analysis = {
        "schema_version": 1, "artifact_type": "analysis_report",
        "artifact_id": "pilot.booking.analysis.v1", "project_id": "pilot",
        "work_item_id": item["work_item_id"], "specification_id": spec["artifact_id"],
        "technical_plan_id": plan["artifact_id"], "task_dag_id": dag["artifact_id"],
        "decision_log_id": None, "readiness": "ready",
        "coverage": {
            "requirement_ids": ["REQ-001", "REQ-002"],
            "acceptance_criteria_ids": ["AC-001", "AC-002"],
        },
        "unresolved_question_ids": [], "approval_requirements": [],
        "runtime_gate": "not_required", "model_egress_gate": "not_required",
        "findings": [], "checked_at": "2026-12-02T18:00:00+02:00",
        "limitations": ["Analysis does not authorize execution."],
    }
    return {
        "specification": spec, "technical_plan": plan,
        "task_dag": dag, "analysis_report": analysis,
    }


def checkpoint_database(database):
    connection = sqlite3.connect(database)
    try:
        result = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if result is not None and result[0] != 0:
            raise RuntimeError("test database WAL checkpoint remained busy")
    finally:
        connection.close()


def create_binding(database, item, bundle):
    work_item_input = {
        "work_item_id": item["work_item_id"], "project_id": item["project_id"],
        "title": item["title"], "description": item["description"],
        "acceptance_criteria": item["acceptance_criteria"],
    }
    plan = plan_workforce(
        work_item_input, task_type="feature", risk="low",
        requested_autonomy="L1",
    )
    persisted = persist_workforce_plan(
        database, plan, expected_work_item_version=item["version"],
    )
    stored = get_workforce_plan(database, plan_id=persisted["plan_id"])
    checkpoint_database(database)
    delegations = stored["delegations"]
    bindings = []
    for sdd_task, delegation in zip(bundle["task_dag"]["tasks"], delegations, strict=True):
        bindings.append({
            "sdd_task_id": sdd_task["id"],
            "delegation_id": delegation["delegation_id"],
            "delegation_task_id": delegation["task_id"],
            "delegation_task_digest": delegation["task_digest"],
        })
    binding = {
        "schema_version": 1, "artifact_type": "workforce_binding",
        "artifact_id": "pilot.booking.workforce-binding.v1",
        "project_id": item["project_id"], "work_item_id": item["work_item_id"],
        "specification_id": bundle["specification"]["artifact_id"],
        "task_dag_id": bundle["task_dag"]["artifact_id"],
        "workforce_plan_id": stored["plan_id"],
        "workforce_plan_digest": stored["plan_digest"],
        "work_item_version": stored["work_item_version"],
        "bindings": bindings,
    }
    return persisted, stored, binding


def test_preview_validates_exact_mapping_to_immutable_workforce_delegations(tmp_path):
    database, item = registered_work_item(tmp_path)
    bundle = sdd_bundle(item)
    persisted, stored, binding = create_binding(database, item, bundle)
    before = database.stat().st_mtime_ns

    result = preview_sdd_bundle(database, **bundle, workforce_binding=binding)

    assert result["workforce"]["plan_id"] == persisted["plan_id"]
    assert result["workforce"]["delegation_count"] == 5
    assert len(result["workforce"]["delegations"]) == 5
    assert len(result["workforce"]["bindings"]) == 5
    assert result["artifacts"]["workforce_binding"] == binding["artifact_id"]
    assert all(item["status"] == "BlockedUnassigned" for item in result["workforce"]["delegations"])
    assert result["workforce"]["execution_enabled"] is False
    assert result["workforce"]["dispatch_performed"] is False
    assert all(row["status"] == "BlockedUnassigned" for row in stored["delegations"])
    assert database.stat().st_mtime_ns == before
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM dispatch_attempts").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM workforce_delegation_events").fetchone()[0] == 0


def test_workforce_binding_rejects_role_or_digest_mismatch(tmp_path):
    database, item = registered_work_item(tmp_path)
    bundle = sdd_bundle(item)
    _, _, binding = create_binding(database, item, bundle)

    first, second = binding["bindings"][0], binding["bindings"][1]
    for field in ("delegation_id", "delegation_task_id", "delegation_task_digest"):
        first[field], second[field] = second[field], first[field]
    with pytest.raises(ValueError, match="executor role does not match"):
        preview_sdd_bundle(database, **bundle, workforce_binding=binding)


def test_workforce_binding_rejects_stale_work_item_version(tmp_path):
    database, item = registered_work_item(tmp_path)
    bundle = sdd_bundle(item)
    _, _, binding = create_binding(database, item, bundle)

    service.transition_work_item(
        database, work_item_id=item["work_item_id"],
        target_status="Ready", expected_version=item["version"],
    )
    checkpoint_database(database)
    with pytest.raises(ValueError, match="Workforce plan is stale"):
        preview_sdd_bundle(database, **bundle, workforce_binding=binding)


def test_workforce_binding_must_preserve_sdd_dependency_order(tmp_path):
    database, item = registered_work_item(tmp_path)
    bundle = sdd_bundle(item)
    _, _, binding = create_binding(database, item, bundle)

    bundle["task_dag"]["tasks"][0]["depends_on"] = ["TASK-002"]
    bundle["task_dag"]["tasks"][1]["depends_on"] = []
    with pytest.raises(ValueError, match="dependencies do not preserve SDD dependency"):
        preview_sdd_bundle(database, **bundle, workforce_binding=binding)


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("workforce_plan_digest", "f" * 64, "does not match the persisted Workforce plan"),
        ("delegation_task_digest", "e" * 64, "does not match the immutable delegation task"),
    ],
)
def test_workforce_binding_rejects_forged_immutable_digests(tmp_path, field, value, message):
    database, item = registered_work_item(tmp_path)
    bundle = sdd_bundle(item)
    _, _, binding = create_binding(database, item, bundle)
    if field == "workforce_plan_digest":
        binding[field] = value
    else:
        binding["bindings"][0][field] = value
    with pytest.raises(ValueError, match=message):
        preview_sdd_bundle(database, **bundle, workforce_binding=binding)


def test_safe_factory_acceptance_flow_stops_before_unqualified_execution(tmp_path):
    """Exercise intake → SDD → revision approval → Workforce plan, then prove fail-closed gates."""
    database, item = registered_work_item(tmp_path)
    bundle = sdd_bundle(item)

    persisted, stored, binding = create_binding(database, item, bundle)
    preview = preview_sdd_bundle(database, **bundle, workforce_binding=binding)
    assert preview["valid"] is True
    assert preview["workforce"]["plan_id"] == persisted["plan_id"]
    assert preview["workforce"]["execution_enabled"] is False
    assert all(row["status"] == "BlockedUnassigned" for row in stored["delegations"])

    revision = register_sdd_revision(
        database,
        bundle["specification"],
        actor_id="acceptance-author",
        actor_role="product_owner",
    )
    scope = {
        "project_id": item["project_id"],
        "work_item_id": item["work_item_id"],
        "revision_id": revision["revision_id"],
        "artifact_type": revision["artifact_type"],
        "artifact_id": revision["artifact_id"],
        "revision_number": str(revision["revision_number"]),
    }
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="sdd.artifact.approve",
        subject_digest=revision["artifact_digest"],
        scope=scope,
        ttl_seconds=600,
        sdd_revision_id=revision["revision_id"],
    )
    decision = service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    assert decision["status"] == "Approved"
    assert decision["reviewer_identity_kind"] == "caller_asserted"
    assert decision["trusted_review"] is False

    report = readiness_status()
    assert report["assessment"] == "foundation_available_execution_blocked"
    assert report["gates"]["worker_execution"] is False
    assert report["gates"]["trusted_verification"] is False
    assert report["gates"]["trusted_review"] is False
    assert report["gates"]["deployment"] is False

    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM dispatch_attempts").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM verification_runs").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM review_runs").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM delivery_packages").fetchone()[0] == 0
