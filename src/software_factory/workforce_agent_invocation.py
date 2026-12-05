"""Resource-aware model invocation for persisted Workforce Agent delegations.

Agents may reason and return bounded text, but this module never dispatches a
Worker, issues Tool capabilities, changes WorkItem state, or completes a
delegation. All model routing and remote egress remain owned by the generic
Resource-Aware Inference and Model Egress gateways.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from software_factory.db import session
from software_factory.inference import (
    HostResources,
    ModelCandidate,
    TaskRequirements,
)
from software_factory.model_invocation import (
    QualifiedProviderBinding,
    invoke_resource_aware_model,
)
from software_factory.service import _append_event, _now
from software_factory.workforce import ExecutorCandidate, ROLE_REGISTRY
from software_factory.workforce_persistence import get_workforce_plan
from software_factory.workforce_context import (
    WorkforceContextError,
    build_workforce_context,
    context_role_for_workforce,
  )


class WorkforceAgentInvocationError(ValueError):
    """Raised when a Workforce Agent delegation cannot be safely invoked."""


_ROLE_MODEL_TASK_TYPES = {
    "product_analyst": "analysis",
    "architect": "design",
    "developer": "code",
    "qa_engineer": "test",
    "security_reviewer": "security",
    "code_reviewer": "review",
    "docs_writer": "documentation",
}


def invoke_workforce_agent(
    database_path: str | Path,
    *,
    candidate: ExecutorCandidate,
    plan_record: dict[str, Any],
    delegation: dict[str, Any],
    sources: list[dict[str, Any]],
    context_budget_bytes: int,
    host: HostResources,
    task: TaskRequirements,
    model_candidates: list[ModelCandidate],
    provider_adapters: Mapping[str, QualifiedProviderBinding],
    executor_qualification_verifier: Callable[[dict[str, Any]], bool],
    model_qualification_verifier: Callable[[dict[str, Any]], bool],
    adapter_qualification_verifier: Callable[[dict[str, Any]], bool],
    estimated_cost_microusd: int,
    broker: Any = None,
    remote_approval_id: str | None = None,
    timeout_seconds: int = 60,
    max_output_bytes: int = 256 * 1024,
    max_input_tokens: int | None = None,
    max_output_tokens: int | None = None,
    pricing_policy: Any = None,
    pricing_model_versions: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Invoke one prepared Agent delegation through the existing model gateway."""
    if not isinstance(plan_record, dict) or not isinstance(delegation, dict):
        raise WorkforceAgentInvocationError("persisted plan and delegation identifiers are required")
    plan_id_hint = plan_record.get("plan_id")
    delegation_id_hint = delegation.get("delegation_id")
    if not isinstance(plan_id_hint, str) or not isinstance(delegation_id_hint, str):
        raise WorkforceAgentInvocationError("persisted plan and delegation identifiers are invalid")
    try:
        persisted_plan = get_workforce_plan(database_path, plan_id=plan_id_hint)
    except ValueError as error:
        raise WorkforceAgentInvocationError("persisted Workforce plan could not be loaded") from error
    persisted_delegation = next(
        (
            item for item in persisted_plan["delegations"]
            if item.get("delegation_id") == delegation_id_hint
        ),
        None,
    )
    if persisted_delegation is None:
        raise WorkforceAgentInvocationError("delegation does not belong to the persisted plan")
    with session(database_path) as connection:
        work_item = connection.execute(
            """
            SELECT work_item_id, project_id, title, description,
                   acceptance_criteria_json, status, version
            FROM work_items WHERE work_item_id = ?
            """,
            (persisted_plan["work_item_id"],),
        ).fetchone()
    if (
        work_item is None
        or work_item["project_id"] != persisted_plan["project_id"]
        or work_item["status"] not in {"Planned", "Ready"}
        or work_item["version"] != persisted_plan["work_item_version"]
    ):
        raise WorkforceAgentInvocationError("WorkItem state or version changed after Workforce plan persistence")
    if not isinstance(sources, list):
        raise WorkforceAgentInvocationError("sources must be a list supplied to the Context Builder")
    if type(context_budget_bytes) is not int or context_budget_bytes < 1:
        raise WorkforceAgentInvocationError("context_budget_bytes must be a positive integer")
    work_item_input = {
        "work_item_id": work_item["work_item_id"],
        "project_id": work_item["project_id"],
        "title": work_item["title"],
        "description": work_item["description"],
        "acceptance_criteria": json.loads(work_item["acceptance_criteria_json"]),
        "version": work_item["version"],
    }
    try:
        context_bundle = build_workforce_context(
            work_item_input,
            workforce_role=persisted_delegation["role_id"],
            budget_bytes=context_budget_bytes,
            sources=sources,
        )["context"]
    except WorkforceContextError as error:
        raise WorkforceAgentInvocationError(f"Workforce context build failed: {error}") from error

    prepared = _prepare_agent_invocation(
        candidate=candidate,
        plan_record=persisted_plan,
        delegation=persisted_delegation,
        context_bundle=context_bundle,
        task=task,
        estimated_cost_microusd=estimated_cost_microusd,
        executor_qualification_verifier=executor_qualification_verifier,
    )
    try:
        result = invoke_resource_aware_model(
            database_path,
            host=host,
            task=task,
            candidates=model_candidates,
            context_request=prepared["context_request"],
            provider_adapters=provider_adapters,
            qualification_verifier=model_qualification_verifier,
            adapter_qualification_verifier=adapter_qualification_verifier,
            broker=broker,
            remote_approval_id=remote_approval_id,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
            max_input_tokens=max_input_tokens,
            max_output_tokens=max_output_tokens,
            pricing_policy=pricing_policy,
            pricing_model_versions=pricing_model_versions,
        )
    except Exception as error:
        _record_agent_event(
            database_path,
            delegation_id=prepared["delegation_id"],
            event_type="WorkforceAgentInvocationFailed",
            payload={
                "plan_id": prepared["plan_id"],
                "role_id": prepared["role_id"],
                "executor_id": prepared["executor_id"],
                "context_digest": prepared["context_digest"],
                "failure_type": type(error).__name__,
            },
        )
        raise

    if result.get("model_invoked") is True:
        event_type = "WorkforceAgentInvocationCompleted"
    else:
        event_type = "WorkforceAgentInvocationDenied"
    _record_agent_event(
        database_path,
        delegation_id=prepared["delegation_id"],
        event_type=event_type,
        payload={
            "plan_id": prepared["plan_id"],
            "role_id": prepared["role_id"],
            "executor_id": prepared["executor_id"],
            "context_digest": prepared["context_digest"],
            "invocation_id": result.get("invocation_id"),
            "provider_id": result.get("provider_id"),
            "model_id": result.get("model_id"),
            "route": result.get("route"),
            "decision": result.get("decision"),
            "reason_code": result.get("reason_code"),
            "response_digest": result.get("response_digest"),
        },
    )
    return {
        **result,
        "workforce_plan_id": prepared["plan_id"],
        "workforce_delegation_id": prepared["delegation_id"],
        "workforce_role": prepared["role_id"],
        "agent_executor_id": prepared["executor_id"],
        "worker_dispatched": False,
        "tool_capabilities_issued": False,
        "delegation_completed": False,
    }


def _prepare_agent_invocation(
    *,
    candidate: ExecutorCandidate,
    plan_record: dict[str, Any],
    delegation: dict[str, Any],
    context_bundle: dict[str, Any],
    task: TaskRequirements,
    estimated_cost_microusd: int,
    executor_qualification_verifier: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    if not isinstance(candidate, ExecutorCandidate) or candidate.executor_kind != "agent":
        raise WorkforceAgentInvocationError("candidate must be a Workforce Agent executor")
    if not isinstance(plan_record, dict) or not isinstance(delegation, dict):
        raise WorkforceAgentInvocationError("persisted plan and delegation records are required")
    if not isinstance(context_bundle, dict):
        raise WorkforceAgentInvocationError("role-filtered context bundle is required")
    if not isinstance(task, TaskRequirements):
        raise WorkforceAgentInvocationError("TaskRequirements are required")
    if not callable(executor_qualification_verifier):
        raise WorkforceAgentInvocationError("trusted executor qualification verifier is required")
    if type(estimated_cost_microusd) is not int or estimated_cost_microusd < 0:
        raise WorkforceAgentInvocationError("estimated_cost_microusd must be a non-negative integer")

    plan = plan_record.get("plan")
    delegations = plan_record.get("delegations")
    if (
        not isinstance(plan, dict)
        or not isinstance(delegations, list)
        or plan.get("execution_enabled") is not False
        or plan.get("dispatch_performed") is not False
        or plan.get("plan_digest") != plan_record.get("plan_digest")
        or plan.get("project_id") != plan_record.get("project_id")
        or plan.get("work_item_id") != plan_record.get("work_item_id")
    ):
        raise WorkforceAgentInvocationError("persisted Workforce plan schema or execution boundary is invalid")
    unsigned_plan = dict(plan)
    stored_plan_digest = unsigned_plan.pop("plan_digest", None)
    canonical_plan = json.dumps(
        unsigned_plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if (
        not isinstance(stored_plan_digest, str)
        or hashlib.sha256(canonical_plan).hexdigest() != stored_plan_digest
        or stored_plan_digest != plan_record.get("plan_digest")
    ):
        raise WorkforceAgentInvocationError("persisted Workforce plan digest is invalid")

    delegation_id = delegation.get("delegation_id")
    if (
        not isinstance(delegation_id, str)
        or not delegation_id
        or not any(
            isinstance(item, dict)
            and item.get("delegation_id") == delegation_id
            and item.get("task_digest") == delegation.get("task_digest")
            and item.get("executor_id") == delegation.get("executor_id")
            and item.get("role_id") == delegation.get("role_id")
            for item in delegations
        )
    ):
        raise WorkforceAgentInvocationError("delegation is not a member of the supplied persisted plan")

    plan_id = plan_record.get("plan_id")
    project_id = plan_record.get("project_id")
    work_item_id = plan_record.get("work_item_id")
    plan_digest = plan_record.get("plan_digest")
    work_item_version = plan_record.get("work_item_version")
    if (
        not isinstance(plan_id, str)
        or not isinstance(project_id, str)
        or not isinstance(work_item_id, str)
        or not isinstance(plan_digest, str)
        or len(plan_digest) != 64
        or type(work_item_version) is not int
        or work_item_version < 0
    ):
        raise WorkforceAgentInvocationError("persisted plan identity is invalid")

    role_id = delegation.get("role_id")
    executor_id = delegation.get("executor_id")
    task_record = delegation.get("task")
    if (
        delegation.get("status") != "Prepared"
        or delegation.get("executor_kind") != "agent"
        or executor_id != candidate.executor_id
        or role_id not in candidate.roles
        or role_id not in ROLE_REGISTRY
        or not isinstance(task_record, dict)
        or task_record.get("role_id") != role_id
        or task_record.get("task_id") != delegation.get("task_id")
        or task_record.get("project_id") != project_id
        or task_record.get("work_item_id") != work_item_id
    ):
        raise WorkforceAgentInvocationError("delegation is not a prepared assignment for this Agent")

    required_capabilities = set(ROLE_REGISTRY[role_id].required_capabilities)
    if not required_capabilities.issubset(candidate.capabilities):
        raise WorkforceAgentInvocationError("Agent candidate lacks the role's required capabilities")

    canonical_task = json.dumps(
        task_record, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    task_digest = hashlib.sha256(canonical_task).hexdigest()
    if task_digest != delegation.get("task_digest"):
        raise WorkforceAgentInvocationError("delegation task digest does not match its immutable task")

    assignments = plan.get("assignments")
    if not isinstance(assignments, list):
        raise WorkforceAgentInvocationError("persisted plan assignments are invalid")
    assignment = next(
        (entry for entry in assignments if isinstance(entry, dict) and entry.get("role_id") == role_id),
        None,
    )
    if (
        assignment is None
        or assignment.get("assignment_status") != "assigned"
        or assignment.get("executor_id") != candidate.executor_id
        or assignment.get("executor_kind") != "agent"
        or assignment.get("qualification_digest") != candidate.qualification_digest
    ):
        raise WorkforceAgentInvocationError("persisted plan assignment does not match the Agent candidate")

    claim = {
        "executor_id": candidate.executor_id,
        "executor_kind": candidate.executor_kind,
        "role_id": role_id,
        "qualification_digest": candidate.qualification_digest,
        "project_id": project_id,
        "work_item_id": work_item_id,
        "work_item_version": work_item_version,
        "plan_digest": plan_digest,
    }
    try:
        verified = executor_qualification_verifier(claim) is True
    except Exception:
        verified = False
    if not verified:
        raise WorkforceAgentInvocationError("Agent executor qualification failed at invocation time")

    work_item_context = context_bundle.get("work_item")
    if (
        context_bundle.get("workforce_role") != role_id
        or context_bundle.get("role") != context_role_for_workforce(role_id)
        or not isinstance(work_item_context, dict)
        or work_item_context.get("project_id") != project_id
        or work_item_context.get("work_item_id") != work_item_id
        or work_item_context.get("version") != work_item_version
        or work_item_context.get("acceptance_criteria") != task_record.get("acceptance_criteria")
    ):
        raise WorkforceAgentInvocationError("role-filtered context does not match the persisted delegation")

    if (
        task.task_type != _ROLE_MODEL_TASK_TYPES.get(role_id)
        or task.data_classification != context_bundle.get("data_classification")
        or task.contains_source_code is not context_bundle.get("contains_source_code")
    ):
        raise WorkforceAgentInvocationError("model task requirements do not match the role context and plan")

    encoded_context = json.dumps(
        context_bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    context_digest = hashlib.sha256(encoded_context).hexdigest()
    context_request = {
        "project_id": project_id,
        "work_item_id": work_item_id,
        # A delegation ID is used as the model-egress attempt scope; this is not
        # a Coordinator dispatch attempt or a Worker lease.
        "attempt_id": delegation_id,
        "worker_id": candidate.executor_id,
        "context_digest": context_digest,
        "context_bundle": context_bundle,
        "data_classification": context_bundle["data_classification"],
        "contains_source_code": context_bundle["contains_source_code"],
        "estimated_cost_microusd": estimated_cost_microusd,
        "cost_cap_microusd": task.cost_cap_microusd,
    }
    return {
        "plan_id": plan_id,
        "delegation_id": delegation_id,
        "role_id": role_id,
        "executor_id": candidate.executor_id,
        "context_digest": context_digest,
        "context_request": context_request,
    }


def _record_agent_event(
    database_path: str | Path,
    *,
    delegation_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    with session(database_path) as connection:
        _append_event(
            connection,
            aggregate_type="WorkforceAgentInvocation",
            aggregate_id=delegation_id,
            event_type=event_type,
            payload=payload,
            created_at=_now(),
        )
