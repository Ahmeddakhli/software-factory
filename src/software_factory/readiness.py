"""Unified, read-only readiness view across Factory subsystems.

This is an evidence summary, not an environment qualification or execution switch.
"""
from __future__ import annotations

from typing import Any

from software_factory.backup import backup_status
from software_factory.coordinator import coordinator_status
from software_factory.delivery import handoff_status
from software_factory.deployment_store import deployment_ledger_status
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
    backup = backup_status()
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
    deployment = deployment_ledger_status()

    gates = {
        "backup_restore": backup["operational_proof"] == "proven",
        "worker_execution": sandbox["worker_execution_enabled"],
        "agent_invocation": workforce["readiness"]["agent_invocation"]["status"] == "available",
        "tool_execution": tools["worker_execution_enabled"],
        "trusted_verification": verifier["trusted_verifier"] == "available",
        "trusted_review": reviewer["trusted_readonly_reviewer"] == "available",
        "remote_model_invocation": model["provider_invocation"] == "available",
        "github_draft_pr_creation": delivery["github_draft_pr_creation"] == "available",
        "merge": delivery["merge"] == "available",
        "deployment": deployment["live_deployment_enabled"],
    }
    blockers = [name for name, enabled in gates.items() if not enabled]

    gate_evidence = {
        "backup_restore": {
            "source": "backup.operational_proof",
            "source_status": backup["operational_proof"],
            "implementation": "present_operational_drill_required",
            "environment_qualification": "not_established",
            "reason": backup["reason"],
        },
        "worker_execution": {
            "source": "sandbox.worker_execution_enabled",
            "source_status": sandbox["worker_execution_enabled"],
            "implementation": "present_fail_closed",
            "environment_qualification": sandbox["qualification_status"],
            "reason": runtime["reason"],
        },
        "agent_invocation": {
            "source": "workforce.readiness.agent_invocation.status",
            "source_status": workforce["readiness"]["agent_invocation"]["status"],
            "implementation": "present_fail_closed",
            "environment_qualification": "not_established",
            "reason": workforce["readiness"]["agent_invocation"]["reason"],
        },
        "tool_execution": {
            "source": "tool_gateway.worker_execution_enabled",
            "source_status": tools["worker_execution_enabled"],
            "implementation": "present_fail_closed",
            "environment_qualification": sandbox["qualification_status"],
            "reason": workforce["readiness"]["tool_invocation"]["reason"],
        },
        "trusted_verification": {
            "source": "verification.trusted_verifier",
            "source_status": verifier["trusted_verifier"],
            "implementation": "fixture_only_trusted_path_unqualified",
            "environment_qualification": verifier["qualification"],
            "reason": verifier["reason"],
        },
        "trusted_review": {
            "source": "review.trusted_readonly_reviewer",
            "source_status": reviewer["trusted_readonly_reviewer"],
            "implementation": "fixture_only_trusted_path_unqualified",
            "environment_qualification": reviewer["qualification"],
            "reason": reviewer["reason"],
        },
        "remote_model_invocation": {
            "source": "model.provider_invocation",
            "source_status": model["provider_invocation"],
            "implementation": "adapter_contract_present_invocation_disabled",
            "environment_qualification": inference["adapter_qualification"],
            "reason": inference["provider_invocation_reason"],
        },
        "github_draft_pr_creation": {
            "source": "delivery.github_draft_pr_creation",
            "source_status": delivery["github_draft_pr_creation"],
            "implementation": "payload_contract_only",
            "environment_qualification": "not_established",
            "reason": delivery["reason"],
        },
        "merge": {
            "source": "delivery.merge",
            "source_status": delivery["merge"],
            "implementation": "disabled_by_mvp_policy",
            "environment_qualification": "not_established",
            "reason": delivery["reason"],
        },
        "deployment": {
            "source": "deployment_ledger.live_deployment_enabled",
            "source_status": deployment["live_deployment_enabled"],
            "implementation": "persistent_broker_and_provider_adapter_present_fail_closed",
            "environment_qualification": "not_qualified",
            "reason": deployment["reason"],
        },
    }
    gate_assessments = {
        name: {
            "status": "available" if gates[name] else "blocked",
            **evidence,
            "operational_proof": "not_proven",
        }
        for name, evidence in gate_evidence.items()
    }

    return {
        "report_schema_version": 6,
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
            "encrypted_local_backup_and_restore": backup["encrypted_backup"],
            "source_and_workspace_contracts": "available",
            "immutable_delivery_handoff_package": "available",
            "persistent_deployment_ledger_and_broker": "available",
            "passphrase_protected_owner_approval_identity": "available",
        },
        "subsystems": {
            "backup": backup,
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
            "deployment": deployment,
        },
        "gates": gates,
        "blocking_gates": blockers,
        "gate_assessments": gate_assessments,
        "evidence_boundaries": {
            "automated_tests": "not_inspected_by_this_read_only_command",
            "environment_qualification": sandbox["qualification_status"],
            "live_operational_proof": "not_proven",
            "backup_restore_operational_proof": backup["operational_proof"],
            "production_readiness": "not_established",
            "note": (
                "This report does not query CI, inspect external attestations, "
                "probe the host, or perform live operations. Consult exact-commit "
                "CI results and host-specific qualification evidence separately."
            ),
        },
        "interpretation": (
            "A green unit-test suite does not qualify the current host or enable project-code execution. "
            "Every gate must be independently configured and evidenced before the related operation is enabled."
        ),
    }
