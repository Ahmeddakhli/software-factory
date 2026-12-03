"""Unified, read-only readiness view across Factory subsystems.

This is an evidence summary, not an environment qualification or execution switch.
"""
from __future__ import annotations

from typing import Any

from software_factory.coordinator import coordinator_status
from software_factory.delivery import handoff_status
from software_factory.inference import resource_aware_status
from software_factory.models import model_route_status
from software_factory.review import reviewer_status
from software_factory.runtime import runtime_status
from software_factory.sandbox import sandbox_status
from software_factory.tool_gateway import tool_gateway_status
from software_factory.verification import verifier_status
from software_factory.workforce_status import workforce_status


def readiness_status() -> dict[str, Any]:
    """Return subsystem states without opening the database or performing I/O."""
    runtime = runtime_status()
    sandbox = sandbox_status()
    workforce = workforce_status()
    coordinator = coordinator_status()
    inference = resource_aware_status()
    model = model_route_status()
    tools = tool_gateway_status()
    verifier = verifier_status()
    reviewer = reviewer_status()
    delivery = handoff_status()

    gates = {
        "worker_execution": sandbox["worker_execution_enabled"],
        "agent_invocation": workforce["readiness"]["agent_invocation"]["status"] == "available",
        "tool_execution": tools["worker_execution_enabled"],
        "trusted_verification": verifier["trusted_verifier"] == "available",
        "trusted_review": reviewer["trusted_readonly_reviewer"] == "available",
        "remote_model_invocation": model["provider_invocation"] == "available",
        "github_draft_pr_creation": delivery["github_draft_pr_creation"] == "available",
        "merge": delivery["merge"] == "available",
        "deployment": delivery["deployment"] == "available",
    }
    blockers = [name for name, enabled in gates.items() if not enabled]

    return {
        "report_schema_version": 3,
        "assessment": "foundation_available_execution_blocked" if blockers else "operational_gates_available",
        "read_only": True,
        "side_effects_performed": False,
        "project_code_executed": False,
        "network_requests_performed": False,
        "implemented_foundations": {
            "work_item_and_approval_control_plane": "available",
            "sdd_artifact_and_revision_registry": "available",
            "workforce_planning_and_persistence": workforce["persistent_plans_and_delegations"],
            "coordinator_queue": coordinator["coordinator"],
            "tool_capability_contracts": tools["capability_tokens"],
            "local_first_model_selection": inference["selection"],
            "source_and_workspace_contracts": "available",
            "immutable_delivery_handoff_package": "available",
        },
        "subsystems": {
            "runtime": runtime,
            "sandbox": sandbox,
            "workforce": workforce,
            "coordinator": coordinator,
            "inference": inference,
            "model": model,
            "tool_gateway": tools,
            "verification": verifier,
            "review": reviewer,
            "delivery": delivery,
        },
        "gates": gates,
        "blocking_gates": blockers,
        "gate_assessments": {
            name: {
                "status": "available" if enabled else "blocked",
                "implementation": "present",
                "environment_qualification": (
                    "not_qualified"
                    if name in {"worker_execution", "tool_execution"}
                    else "not_established"
                ),
                "operational_proof": "not_proven",
                "reason": (
                    "Required subsystem reports this gate as available."
                    if enabled
                    else "Required subsystem is disabled, unavailable, or not qualified."
                ),
            }
            for name, enabled in gates.items()
        },
        "evidence_boundaries": {
            "automated_tests": "not_inspected_by_this_read_only_command",
            "environment_qualification": sandbox["qualification_status"],
            "live_operational_proof": "not_proven",
            "production_readiness": "not_established",
            "backup_restore": "not_proven",
            "production_recovery": "not_proven",
            "note": (
                "This report does not query CI, inspect external attestations, "
                "probe the host, or perform live operations. Consult exact-commit "
                "CI results and host-specific qualification evidence separately."
            ),
        },
        "operational_requirements": {
            "backup_restore": {
                "status": "not_proven",
                "decision": "O-007",
                "reason": "No approved backup encryption/key strategy or successful restore drill is recorded.",
            },
            "production_recovery": {
                "status": "not_proven",
                "reason": "No production recovery, rollback, or restore operation has been qualified.",
            },
        },
        "interpretation": (
            "A green unit-test suite does not qualify the current host or enable project-code execution. "
            "Every gate must be independently configured and evidenced before the related operation is enabled."
        ),
    }
