import hashlib
import json

import pytest

from software_factory import service
from software_factory.db import session
from software_factory.inference import HostResources, ModelCandidate, TaskRequirements
from software_factory.model_invocation import QualifiedProviderBinding, compute_adapter_source_digest
from software_factory.models import ModelProviderDescriptor
from software_factory.workforce import ExecutorCandidate, plan_workforce
from software_factory.workforce_persistence import get_workforce_plan, persist_workforce_plan
from software_factory.workforce_agent_invocation import (
    WorkforceAgentInvocationError,
    invoke_workforce_agent,
)


HOST_DIGEST = hashlib.sha256(b"workforce-agent-host").hexdigest()
MODEL_DIGEST = hashlib.sha256(b"workforce-agent-model").hexdigest()


class FakeAgentModel:
    def __init__(self, descriptor):
        self.descriptor = descriptor
        self.calls = []

    def invoke(self, request):
        self.calls.append(request)
        return {
            "content": "The request needs a server-side validation check.",
            "finish_reason": "stop",
            "usage": {"input_tokens": 90, "output_tokens": 18},
        }


def build_ready_delegation(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="transitx",
        name="TransitX",
        repository="Ahmeddakhli/TransitX",
    )
    item = service.create_work_item(
        database,
        project_id="transitx",
        title="Fix booking validation",
        description="Reject invalid booking input.",
        acceptance_criteria=["Invalid input is rejected"],
    )
    for version, target in enumerate(["Clarifying", "Specified", "Planned", "Ready"]):
        service.transition_work_item(
            database,
            work_item_id=item["work_item_id"],
            target_status=target,
            expected_version=version,
        )
    current_item = service.list_work_items(database, project_id="transitx")[0]
    agent = ExecutorCandidate(
        executor_id="agent-product-analyst-01",
        executor_kind="agent",
        roles=("product_analyst",),
        capabilities=("analysis",),
        qualification_digest=hashlib.sha256(b"qualified-agent").hexdigest(),
    )
    plan = plan_workforce(
        {
            "work_item_id": current_item["work_item_id"],
            "project_id": current_item["project_id"],
            "title": current_item["title"],
            "description": current_item["description"],
            "acceptance_criteria": current_item["acceptance_criteria"],
        },
        task_type="bugfix",
        risk="low",
        requested_autonomy="L1",
        candidates=[agent],
        qualification_verifier=lambda _claim: True,
    )
    persisted = persist_workforce_plan(
        database,
        plan,
        expected_work_item_version=current_item["version"],
        qualification_verifier=lambda _claim: True,
    )
    plan_record = get_workforce_plan(database, plan_id=persisted["plan_id"])
    delegation = next(
        item for item in plan_record["delegations"]
        if item["role_id"] == "product_analyst"
    )
    provider = ModelProviderDescriptor(
        provider_id="local-test-provider",
        is_local=True,
        available=True,
        eligible_classifications=("internal",),
        supports_source_code=False,
    )
    host = HostResources(
        host_fingerprint=HOST_DIGEST,
        cpu_cores=8,
        available_ram_mb=8192,
        available_vram_mb=0,
        accelerator="cpu",
    )
    model = ModelCandidate(
        model_id="local-analysis-model",
        provider=provider,
        qualification_digest=MODEL_DIGEST,
        host_fingerprint=HOST_DIGEST,
        supported_task_types=("analysis",),
        quality_score=0.95,
        max_context_tokens=16000,
        min_cpu_cores=1,
        min_ram_mb=1024,
        min_vram_mb=0,
        required_accelerator=None,
        estimated_latency_ms=500,
        eligible_classifications=("internal",),
        supports_source_code=False,
        estimated_cost_microusd=0,
    )
    task = TaskRequirements(
        task_type="analysis",
        minimum_quality=0.8,
        context_tokens=1000,
        data_classification="internal",
        contains_source_code=False,
        maximum_latency_ms=30000,
        cost_cap_microusd=1000,
    )
    adapter = FakeAgentModel(provider)
    binding = QualifiedProviderBinding(
        adapter,
        compute_adapter_source_digest(adapter),
    )
    return {
        "database": database,
        "agent": agent,
        "plan_record": plan_record,
        "delegation": delegation,
        "host": host,
        "task": task,
        "model": model,
        "provider": provider,
        "adapter": adapter,
        "binding": binding,
    }


def invoke(fixture, *, executor_verifier=lambda _claim: True, sources=None):
    return invoke_workforce_agent(
        fixture["database"],
        candidate=fixture["agent"],
        plan_record=fixture["plan_record"],
        delegation=fixture["delegation"],
        sources=sources or [],
        context_budget_bytes=10000,
        host=fixture["host"],
        task=fixture["task"],
        model_candidates=[fixture["model"]],
        provider_adapters={
            fixture["provider"].provider_id: fixture["binding"]
        },
        executor_qualification_verifier=executor_verifier,
        model_qualification_verifier=lambda claim: (
            claim["qualification_digest"] == MODEL_DIGEST
        ),
        adapter_qualification_verifier=lambda _claim: True,
        estimated_cost_microusd=0,
    )


def test_prepared_workforce_agent_invokes_only_through_resource_aware_model_gateway(tmp_path):
    fixture = build_ready_delegation(tmp_path)
    result = invoke(
        fixture,
        executor_verifier=lambda claim: (
            claim["executor_id"] == fixture["agent"].executor_id
            and claim["plan_digest"] == fixture["plan_record"]["plan_digest"]
        ),
    )

    assert result["decision"] == "allow"
    assert result["route"] == "local"
    assert result["model_invoked"] is True
    assert result["network_request_performed"] is False
    assert result["response"]["content"] == "The request needs a server-side validation check."
    assert result["worker_dispatched"] is False
    assert result["tool_capabilities_issued"] is False
    assert result["delegation_completed"] is False
    assert len(fixture["adapter"].calls) == 1
    assert fixture["adapter"].calls[0]["context_bundle"]["workforce_role"] == "product_analyst"

    current_item = service.list_work_items(
        fixture["database"], project_id="transitx"
    )[0]
    assert current_item["status"] == "Ready"
    with session(fixture["database"]) as connection:
        event = connection.execute(
            """
            SELECT event_type, payload_json FROM events
            WHERE aggregate_type = 'WorkforceAgentInvocation'
            """
        ).fetchone()
        completed = connection.execute(
            """
            SELECT COUNT(*) AS count FROM events
            WHERE aggregate_type = 'WorkforceDelegation'
              AND event_type = 'WorkforceDelegationCompleted'
            """
        ).fetchone()
    assert event["event_type"] == "WorkforceAgentInvocationCompleted"
    assert "The request needs a server-side validation check." not in event["payload_json"]
    assert completed["count"] == 0


def test_agent_executor_qualification_is_rechecked_before_any_model_invocation(tmp_path):
    fixture = build_ready_delegation(tmp_path)

    with pytest.raises(WorkforceAgentInvocationError, match="qualification failed"):
        invoke(fixture, executor_verifier=lambda _claim: False)

    assert fixture["adapter"].calls == []
    with session(fixture["database"]) as connection:
        events = connection.execute(
            "SELECT COUNT(*) AS count FROM events WHERE aggregate_type = 'ModelInvocation'"
        ).fetchone()
    assert events["count"] == 0


def test_agent_context_builder_excludes_sources_not_allowed_for_its_role(tmp_path):
    fixture = build_ready_delegation(tmp_path)
    source_content = "Sensitive implementer-only source."
    source = {
        "source_id": "implementer-only-file",
        "project_id": "transitx",
        "revision": "rev-1",
        "content": source_content,
        "digest": hashlib.sha256(source_content.encode()).hexdigest(),
        "kind": "file_summary",
        "classification": "internal",
        "trust_status": "unreviewed",
        "contains_source_code": True,
        "allowed_roles": ["implementer"],
        "priority": 10,
    }

    result = invoke(fixture, sources=[source])

    assert result["model_invoked"] is True
    assert fixture["adapter"].calls[0]["context_bundle"]["sources"] == []
    assert fixture["adapter"].calls[0]["contains_source_code"] is False



def test_blocked_dependent_delegation_cannot_be_invoked(tmp_path):
    fixture = build_ready_delegation(tmp_path)
    blocked = next(
        item for item in fixture["plan_record"]["delegations"]
        if item["role_id"] == "developer"
    )
    with pytest.raises(WorkforceAgentInvocationError, match="prepared assignment"):
        invoke_workforce_agent(
            fixture["database"],
            candidate=fixture["agent"],
            plan_record=fixture["plan_record"],
            delegation=blocked,
            sources=[],
            context_budget_bytes=10000,
            host=fixture["host"],
            task=fixture["task"],
            model_candidates=[fixture["model"]],
            provider_adapters={fixture["provider"].provider_id: fixture["binding"]},
            executor_qualification_verifier=lambda _claim: True,
            model_qualification_verifier=lambda claim: claim["qualification_digest"] == MODEL_DIGEST,
            adapter_qualification_verifier=lambda _claim: True,
            estimated_cost_microusd=0,
        )
    assert fixture["adapter"].calls == []


def test_agent_invocation_rejects_work_item_state_changed_after_plan_persistence(tmp_path):
    fixture = build_ready_delegation(tmp_path)
    service.transition_work_item(
        fixture["database"],
        work_item_id=fixture["plan_record"]["work_item_id"],
        target_status="InProgress",
        expected_version=fixture["plan_record"]["work_item_version"],
    )
    with pytest.raises(WorkforceAgentInvocationError, match="state or version changed"):
        invoke(fixture)
    assert fixture["adapter"].calls == []



def test_agent_cannot_use_context_built_for_a_more_privileged_role(tmp_path):
    fixture = build_ready_delegation(tmp_path)
    wrong_context = dict(fixture["context"])
    wrong_context["role"] = "implementer"

    with pytest.raises(WorkforceAgentInvocationError, match="role-filtered context"):
        invoke(fixture, context=wrong_context)

    assert fixture["adapter"].calls == []
