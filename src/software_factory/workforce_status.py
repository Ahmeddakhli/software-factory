"""Aggregated, read-only readiness status for the AI Workforce Layer."""

from __future__ import annotations

from typing import Any

from software_factory.coordinator import coordinator_status
from software_factory.inference import resource_aware_status
from software_factory.runtime import runtime_status
from software_factory.tool_gateway import tool_gateway_status


def workforce_status() -> dict[str, Any]:
    runtime = runtime_status()
    inference = resource_aware_status()
    coordinator = coordinator_status()
    gateway = tool_gateway_status()
    return {
        "team_pattern": "hybrid",
        "autonomy_model": "graduated",
        "planning": "available",
        "persistent_plans_and_delegations": "available",
        "role_context_mapping": "available",
        "adapter_registry": "metadata_only",
        "dispatch_contract_bridge": "contract_preparation_only",
        "delegation_lifecycle": "append_only_evidence_gated",
        "execution_enabled": False,
        "provider_adapter_qualification": inference["adapter_qualification"],
        "readiness": {
            "agent_invocation": {
                "status": "disabled",
                "reason": "Resource-aware Workforce Agent invocation is implemented, but remains disabled until a trusted executor registry, model qualification, provider-adapter attestation, and any required exact remote approval are configured.",
            },
            "worker_execution": {
                "status": "disabled",
                "reason": runtime["reason"],
                "local_sandbox_qualification": runtime["local_sandbox_qualification"],
                "aca_sandbox_qualification": runtime["aca_sandbox_qualification"],
                "coordinator_real_worker_execution": coordinator["real_worker_execution"],
            },
            "tool_invocation": {
                "status": "disabled",
                "reason": gateway["tool_execution"],
                "capability_tokens": gateway["capability_tokens"],
            },
            "dependent_task_release": {
                "status": "blocked_until_trusted_verifier",
                "reason": "Append-only delegation lifecycle is implemented, but downstream release requires a trusted passing verification; the trusted verifier remains disabled and fixture evidence is rejected.",
            },
        },
        "network_requests_performed": False,
        "processes_started": False,
        "dispatch_attempts_created": False,
    }
