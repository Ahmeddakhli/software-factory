import hashlib
import json

import pytest

from software_factory import service
from software_factory.context import build_context
from software_factory.db import session
from software_factory.inference import HostResources, ModelCandidate, TaskRequirements
from software_factory.models import ModelEgressBroker, ModelProviderDescriptor
from software_factory.model_invocation import (
    ModelInvocationError,
    QualifiedProviderBinding,
    invoke_resource_aware_model,
    compute_adapter_source_digest,
)


HOST_DIGEST = hashlib.sha256(b"invocation-test-host").hexdigest()
MODEL_DIGEST = hashlib.sha256(b"qualified-model").hexdigest()
class FakeProvider:
    def __init__(self, descriptor, response=None, error=None):
        self.descriptor = descriptor
        self.model_version = "v1"
        self.response = response or {
            "content": "A bounded model response.",
            "finish_reason": "stop",
            "usage": {"input_tokens": 120, "output_tokens": 40},
        }
        self.error = error
        self.calls = []

    def invoke(self, request):
        self.calls.append(request)
        if self.error:
            raise self.error
        return self.response


ADAPTER_DIGEST = compute_adapter_source_digest(FakeProvider)


from pricing_support import limits_scope, make_policy


def pricing_kwargs():
    return {"max_input_tokens": 1000, "max_output_tokens": 500, "pricing_policy": make_policy("model-remote"),
            "pricing_model_versions": {"model-remote": "v1"}}


def make_context(database):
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
        title="Analyze booking validation",
        description="Review the validation flow and identify gaps.",
        acceptance_criteria=["The validation risks are identified"],
    )
    context = build_context(
        item,
        role="planner",
        budget_bytes=10000,
        sources=[],
    )["context"]
    digest = hashlib.sha256(
        json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    request = {
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "attempt_id": "attempt-model-01",
        "worker_id": "planner-01",
        "context_digest": digest,
        "context_bundle": context,
        "data_classification": context["data_classification"],
        "contains_source_code": context["contains_source_code"],
        "estimated_cost_microusd": 0,
        "cost_cap_microusd": 5000,
    }
    requirements = TaskRequirements(
        task_type="analysis",
        minimum_quality=0.8,
        context_tokens=1000,
        data_classification=context["data_classification"],
        contains_source_code=context["contains_source_code"],
        maximum_latency_ms=30000,
        cost_cap_microusd=5000,
    )
    host = HostResources(
        host_fingerprint=HOST_DIGEST,
        cpu_cores=8,
        available_ram_mb=8192,
        available_vram_mb=4096,
        accelerator="cuda",
    )
    return item, context, request, requirements, host


def make_candidate(context, *, local=True, cost=0):
    classification = context["data_classification"]
    provider = ModelProviderDescriptor(
        provider_id="provider-local" if local else "provider-remote",
        is_local=local,
        available=True,
        terms_version=None if local else "terms-v1",
        accepted_terms_version=None if local else "terms-v1",
        eligible_classifications=(classification,),
        supports_source_code=context["contains_source_code"],
    )
    candidate = ModelCandidate(
        model_id="model-local" if local else "model-remote",
        provider=provider,
        qualification_digest=MODEL_DIGEST,
        host_fingerprint=HOST_DIGEST if local else None,
        supported_task_types=("analysis",),
        quality_score=0.95,
        max_context_tokens=16000,
        min_cpu_cores=2,
        min_ram_mb=1024,
        min_vram_mb=0,
        required_accelerator=None,
        estimated_latency_ms=500,
        eligible_classifications=(classification,),
        supports_source_code=context["contains_source_code"],
        estimated_cost_microusd=cost,
    )
    return candidate, provider


def adapter_verifier(_claim):
    return True


def model_verifier(claim):
    return claim["qualification_digest"] == MODEL_DIGEST


def test_local_qualified_adapter_invoked_after_resource_aware_selection(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, context, request, requirements, host = make_context(database)
    candidate, provider = make_candidate(context)
    adapter = FakeProvider(provider)
    result = invoke_resource_aware_model(
        database,
        **pricing_kwargs(),
        host=host,
        task=requirements,
        candidates=[candidate],
        context_request=request,
        provider_adapters={
            provider.provider_id: QualifiedProviderBinding(adapter, ADAPTER_DIGEST)
        },
        qualification_verifier=model_verifier,
        adapter_qualification_verifier=adapter_verifier,
    )

    assert result["decision"] == "allow"
    assert result["route"] == "local"
    assert result["model_invoked"] is True
    assert result["network_request_performed"] is False
    assert result["response"]["content"] == "A bounded model response."
    assert len(adapter.calls) == 1
    assert adapter.calls[0]["context_digest"] == request["context_digest"]
    assert adapter.calls[0]["max_output_bytes"] == 256 * 1024
    with session(database) as connection:
        event = connection.execute(
            "SELECT event_type, payload_json FROM events WHERE aggregate_type = 'ModelInvocation'"
        ).fetchone()
    assert event["event_type"] == "ModelInvocationCompleted"
    assert "A bounded model response." not in event["payload_json"]


def test_remote_adapter_requires_exact_egress_approval_and_then_invokes(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, context, request, requirements, host = make_context(database)
    candidate, provider = make_candidate(context, local=False, cost=1200)
    request["cost_cap_microusd"] = 5000
    scope = {
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "attempt_id": request["attempt_id"],
        "worker_id": request["worker_id"],
        "provider_id": provider.provider_id,
        "terms_version": provider.terms_version,
        "data_classification": request["data_classification"],
        "contains_source_code": str(request["contains_source_code"]).lower(),
        "cost_cap_microusd": "5000",
        "estimated_cost_microusd": "1200",
        "model_id": "model-remote",
        **limits_scope(make_policy("model-remote")),
    }
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="model.remote",
        subject_digest=request["context_digest"],
        scope=scope,
    )
    service.decide_approval(
        database, approval_id=approval["approval_id"],
        decision="Approved", expected_version=0,
    )
    adapter = FakeProvider(provider)
    result = invoke_resource_aware_model(
        database,
        **pricing_kwargs(),
        host=HostResources(
            host_fingerprint=HOST_DIGEST,
            cpu_cores=2,
            available_ram_mb=256,
            available_vram_mb=0,
            accelerator="cpu",
        ),
        task=requirements,
        candidates=[candidate],
        context_request=request,
        provider_adapters={
            provider.provider_id: QualifiedProviderBinding(adapter, ADAPTER_DIGEST)
        },
        qualification_verifier=model_verifier,
        adapter_qualification_verifier=adapter_verifier,
        broker=ModelEgressBroker(),
        remote_approval_id=approval["approval_id"],
    )

    assert result["decision"] == "allow"
    assert result["route"] == "remote"
    assert result["approval_consumed"] is True
    assert result["network_request_performed"] is True
    assert result["model_invoked"] is True
    assert len(adapter.calls) == 1
    with session(database) as connection:
        stored = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
    assert stored["status"] == "Consumed"


def test_remote_model_egress_is_denied_without_exact_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, context, request, requirements, _host = make_context(database)
    candidate, provider = make_candidate(context, local=False, cost=1200)
    adapter = FakeProvider(provider)

    result = invoke_resource_aware_model(
        database,
        **pricing_kwargs(),
        host=HostResources(
            host_fingerprint=HOST_DIGEST,
            cpu_cores=2,
            available_ram_mb=256,
            available_vram_mb=0,
            accelerator="cpu",
        ),
        task=requirements,
        candidates=[candidate],
        context_request=request,
        provider_adapters={
            provider.provider_id: QualifiedProviderBinding(adapter, ADAPTER_DIGEST)
        },
        qualification_verifier=model_verifier,
        adapter_qualification_verifier=adapter_verifier,
    )

    assert result["decision"] == "deny"
    assert result["reason_code"] == "remote_approval_required"
    assert result["model_invoked"] is False
    assert result["network_request_performed"] is False
    assert result["approval_consumed"] is False
    assert adapter.calls == []


def test_unqualified_provider_adapter_fails_before_remote_approval_consumption(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, context, request, requirements, host = make_context(database)
    candidate, provider = make_candidate(context, local=False, cost=1200)
    scope = {
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "attempt_id": request["attempt_id"],
        "worker_id": request["worker_id"],
        "provider_id": provider.provider_id,
        "terms_version": provider.terms_version,
        "data_classification": request["data_classification"],
        "contains_source_code": str(request["contains_source_code"]).lower(),
        "cost_cap_microusd": "5000",
        "estimated_cost_microusd": "1200",
        "model_id": "model-remote",
        **limits_scope(make_policy("model-remote")),
    }
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="model.remote",
        subject_digest=request["context_digest"],
        scope=scope,
    )
    service.decide_approval(
        database, approval_id=approval["approval_id"],
        decision="Approved", expected_version=0,
    )
    adapter = FakeProvider(provider)

    with pytest.raises(ModelInvocationError, match="adapter qualification failed"):
        invoke_resource_aware_model(
            database,
            **pricing_kwargs(),
            host=host,
            task=requirements,
            candidates=[candidate],
            context_request=request,
            provider_adapters={
                provider.provider_id: QualifiedProviderBinding(adapter, ADAPTER_DIGEST)
            },
            qualification_verifier=model_verifier,
            adapter_qualification_verifier=lambda _claim: False,
            broker=ModelEgressBroker(),
            remote_approval_id=approval["approval_id"],
        )

    assert adapter.calls == []
    with session(database) as connection:
        stored = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
    assert stored["status"] == "Approved"


def test_provider_descriptor_mismatch_fails_before_any_model_call(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, context, request, requirements, host = make_context(database)
    candidate, provider = make_candidate(context)
    wrong = ModelProviderDescriptor(
        provider_id=provider.provider_id,
        is_local=True,
        available=False,
        eligible_classifications=provider.eligible_classifications,
        supports_source_code=provider.supports_source_code,
    )
    adapter = FakeProvider(wrong)

    with pytest.raises(ModelInvocationError, match="descriptor mismatch"):
        invoke_resource_aware_model(
            database,
            **pricing_kwargs(),
            host=host,
            task=requirements,
            candidates=[candidate],
            context_request=request,
            provider_adapters={
                provider.provider_id: QualifiedProviderBinding(adapter, ADAPTER_DIGEST)
            },
            qualification_verifier=model_verifier,
            adapter_qualification_verifier=adapter_verifier,
        )

    assert adapter.calls == []


@pytest.mark.parametrize(
    "response",
    [
        {"content": "x" * (256 * 1024 + 1), "finish_reason": "stop", "usage": {"input_tokens": 1, "output_tokens": 1}},
        {"content": "call tool", "finish_reason": "tool_calls", "usage": {"input_tokens": 1, "output_tokens": 1}},
        {"content": "bad usage", "finish_reason": "stop", "usage": {"input_tokens": -1, "output_tokens": 1}},
    ],
)
def test_invalid_provider_response_is_rejected_and_audited(tmp_path, response):
    database = tmp_path / "factory.sqlite3"
    _item, context, request, requirements, host = make_context(database)
    candidate, provider = make_candidate(context)
    adapter = FakeProvider(provider, response=response)

    with pytest.raises(ModelInvocationError):
        invoke_resource_aware_model(
            database,
            **pricing_kwargs(),
            host=host,
            task=requirements,
            candidates=[candidate],
            context_request=request,
            provider_adapters={
                provider.provider_id: QualifiedProviderBinding(adapter, ADAPTER_DIGEST)
            },
            qualification_verifier=model_verifier,
            adapter_qualification_verifier=adapter_verifier,
        )

    assert len(adapter.calls) == 1
    with session(database) as connection:
        event = connection.execute(
            "SELECT event_type FROM events WHERE aggregate_type = 'ModelInvocation'"
        ).fetchone()
    assert event["event_type"] == "ModelInvocationFailed"


def test_provider_failure_is_not_retried_or_fallbacked(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, context, request, requirements, host = make_context(database)
    candidate, provider = make_candidate(context)
    adapter = FakeProvider(provider, error=RuntimeError("provider unavailable"))

    with pytest.raises(RuntimeError, match="provider unavailable"):
        invoke_resource_aware_model(
            database,
            **pricing_kwargs(),
            host=host,
            task=requirements,
            candidates=[candidate],
            context_request=request,
            provider_adapters={
                provider.provider_id: QualifiedProviderBinding(adapter, ADAPTER_DIGEST)
            },
            qualification_verifier=model_verifier,
            adapter_qualification_verifier=adapter_verifier,
        )

    assert len(adapter.calls) == 1
    with session(database) as connection:
        event = connection.execute(
            "SELECT event_type, payload_json FROM events WHERE aggregate_type = 'ModelInvocation'"
        ).fetchone()
    assert event["event_type"] == "ModelInvocationFailed"
    assert json.loads(event["payload_json"])["automatic_retry"] is False


def test_local_invocation_rejects_tampered_context_digest_before_provider_call(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, context, request, requirements, host = make_context(database)
    candidate, provider = make_candidate(context)
    adapter = FakeProvider(provider)
    tampered = dict(request)
    tampered["context_digest"] = "f" * 64

    with pytest.raises(ModelInvocationError, match="model context request is invalid"):
        invoke_resource_aware_model(
            database,
            **pricing_kwargs(),
            host=host,
            task=requirements,
            candidates=[candidate],
            context_request=tampered,
            provider_adapters={
                provider.provider_id: QualifiedProviderBinding(adapter, ADAPTER_DIGEST)
            },
            qualification_verifier=model_verifier,
            adapter_qualification_verifier=adapter_verifier,
        )

    assert adapter.calls == []



def test_provider_binding_rejects_a_caller_supplied_digest_for_different_source():
    provider = ModelProviderDescriptor(
        provider_id="provider-local",
        is_local=True,
        available=True,
        eligible_classifications=("public",),
        supports_source_code=False,
    )
    adapter = FakeProvider(provider)
    with pytest.raises(ValueError, match="does not match"):
        QualifiedProviderBinding(adapter, hashlib.sha256(b"unrelated adapter").hexdigest())


def test_provider_source_digest_is_rechecked_before_qualification(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    _item, context, request, requirements, host = make_context(database)
    candidate, provider = make_candidate(context)
    adapter = FakeProvider(provider)
    binding = QualifiedProviderBinding(adapter, compute_adapter_source_digest(adapter))

    monkeypatch.setattr(
        "software_factory.model_invocation.compute_adapter_source_digest",
        lambda _adapter: "f" * 64,
    )
    with pytest.raises(ModelInvocationError, match="source changed after binding"):
        invoke_resource_aware_model(
            database,
            **pricing_kwargs(),
            host=host,
            task=requirements,
            candidates=[candidate],
            context_request=request,
            provider_adapters={provider.provider_id: binding},
            qualification_verifier=model_verifier,
            adapter_qualification_verifier=adapter_verifier,
        )
    assert adapter.calls == []


# ---- token caps, worst-case pricing and no paid fallback: all fail closed before approval consumption ----
def _remote_case(tmp_path, *, scope_extra=None, cost=1200, **overrides):
    database = tmp_path / "factory.sqlite3"
    item, context, request, requirements, host = make_context(database)
    candidate, provider = make_candidate(context, local=False, cost=cost)
    scope = {
        "project_id": "transitx", "work_item_id": item["work_item_id"], "attempt_id": request["attempt_id"],
        "worker_id": request["worker_id"], "provider_id": provider.provider_id,
        "terms_version": provider.terms_version, "data_classification": request["data_classification"],
        "contains_source_code": str(request["contains_source_code"]).lower(),
        "cost_cap_microusd": "5000", "estimated_cost_microusd": str(cost), "model_id": "model-remote",
        **(limits_scope(make_policy("model-remote")) if scope_extra is None else scope_extra),
    }
    approval = service.request_approval(database, work_item_id=item["work_item_id"], action="model.remote",
                                        subject_digest=request["context_digest"], scope=scope)
    service.decide_approval(database, approval_id=approval["approval_id"], decision="Approved", expected_version=0)
    adapter = FakeProvider(provider)
    kwargs = dict(
        host=host, task=requirements, candidates=[candidate], context_request=request,
        provider_adapters={provider.provider_id: QualifiedProviderBinding(adapter, ADAPTER_DIGEST)},
        qualification_verifier=model_verifier, adapter_qualification_verifier=adapter_verifier,
        broker=ModelEgressBroker(), remote_approval_id=approval["approval_id"], **pricing_kwargs(),
    )
    kwargs.update(overrides)
    return database, approval, adapter, kwargs


def _still_approved_and_uncalled(database, approval, adapter):
    assert adapter.calls == []
    with session(database) as connection:
        row = connection.execute("SELECT status FROM approvals WHERE approval_id = ?",
                                 (approval["approval_id"],)).fetchone()
    assert row["status"] == "Approved"


@pytest.mark.parametrize("override", [
    {"max_input_tokens": None}, {"max_output_tokens": None}, {"max_input_tokens": 0},
    {"max_output_tokens": 65_537}, {"max_input_tokens": True},
    {"pricing_policy": None}, {"pricing_model_versions": {}}, {"pricing_model_versions": {"model-remote": "v2"}},
    {"pricing_policy": make_policy("another-model"), "pricing_model_versions": {"another-model": "v1"}},
    {"max_output_tokens": 4000},  # worst-case price 6800 > cap 5000 (and > the candidate estimate)
])
def test_missing_invalid_or_unpriceable_limits_raise_before_approval_consumption(tmp_path, override):
    database, approval, adapter, kwargs = _remote_case(tmp_path)
    kwargs.update(override)
    with pytest.raises(ModelInvocationError):
        invoke_resource_aware_model(database, **kwargs)
    _still_approved_and_uncalled(database, approval, adapter)


def test_caller_cost_estimate_below_the_computed_worst_case_is_rejected(tmp_path):
    database, approval, adapter, kwargs = _remote_case(tmp_path, cost=1000)  # worst case is 1200
    with pytest.raises(ModelInvocationError, match="worst-case"):
        invoke_resource_aware_model(database, **kwargs)
    _still_approved_and_uncalled(database, approval, adapter)


def test_approval_for_different_caps_or_without_caps_is_denied_and_not_consumed(tmp_path):
    cases = (limits_scope(make_policy("model-remote"), max_input=999), {"unrelated": "x"})
    for index, extra in enumerate(cases):
        case_dir = tmp_path / f"case{index}"
        case_dir.mkdir()
        database, approval, adapter, kwargs = _remote_case(case_dir, scope_extra=extra)
        result = invoke_resource_aware_model(database, **kwargs)
        assert result["decision"] == "deny" and result["model_invoked"] is False
        _still_approved_and_uncalled(database, approval, adapter)


def test_a_second_remote_candidate_cannot_act_as_paid_fallback(tmp_path):
    database, approval, adapter, kwargs = _remote_case(tmp_path)
    second = ModelCandidate(**{**kwargs["candidates"][0].__dict__, "model_id": "model-remote-2"})
    kwargs["candidates"] = [kwargs["candidates"][0], second]
    with pytest.raises(ModelInvocationError, match="exactly one remote"):
        invoke_resource_aware_model(database, **kwargs)
    _still_approved_and_uncalled(database, approval, adapter)


def test_matching_caps_price_and_approval_still_invoke_exactly_once(tmp_path):
    database, approval, adapter, kwargs = _remote_case(tmp_path)
    result = invoke_resource_aware_model(database, **kwargs)
    assert result["model_invoked"] is True and len(adapter.calls) == 1
    assert result["automatic_retry"] is False and result["automatic_fallback"] is False


def test_adapter_without_the_priced_model_version_is_rejected_before_approval_consumption(tmp_path):
    database, approval, adapter, kwargs = _remote_case(tmp_path)
    adapter.model_version = "v-other"  # adapter pinned to a different version than the priced one
    with pytest.raises(ModelInvocationError, match="model version"):
        invoke_resource_aware_model(database, **kwargs)
    _still_approved_and_uncalled(database, approval, adapter)
