import hashlib
import json
import uuid

import pytest

from software_factory import service
from software_factory.context import build_context
from software_factory.cli import main
from software_factory.db import session
from software_factory.models import (
    ModelEgressBroker,
    ModelInvocationDisabled,
    ModelProviderDescriptor,
    UnconfiguredModelProvider,
    model_route_status,
    route,
)


def request_data(**overrides):
    work_item = {
        "work_item_id": "work-001",
        "project_id": "transitx",
        "title": "Model egress test",
        "description": "Context bundle fixture",
        "acceptance_criteria": ["Exact context digest"],
        "version": 4,
    }
    sources = []
    if overrides.get("contains_source_code", False):
        content = "def find_routes(): return []"
        sources.append({
            "source_id": "source-code-summary",
            "project_id": "transitx",
            "revision": "rev-1",
            "content": content,
            "digest": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "kind": "file_summary",
            "classification": "confidential",
            "trust_status": "trusted",
            "contains_source_code": True,
            "allowed_roles": ["implementer"],
            "priority": 10,
        })
    bundle = build_context(
        work_item,
        role="implementer",
        budget_bytes=10000,
        sources=sources,
    )["context"]
    context_digest = hashlib.sha256(
        json.dumps(
            bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    request = {
        "project_id": "transitx",
        "work_item_id": "work-001",
        "attempt_id": "attempt-001",
        "worker_id": "implementer-01",
        "context_digest": context_digest,
        "context_bundle": bundle,
        "data_classification": bundle["data_classification"],
        "contains_source_code": bundle["contains_source_code"],
        "estimated_cost_microusd": 1200,
        "cost_cap_microusd": 2000,
    }
    request.update(overrides)
    return request

def setup_model_approval(database, request, provider):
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
        title="Model egress approval test",
        description="Test exact one-attempt remote approval",
        acceptance_criteria=["Remote egress is bound to exact context"],
    )
    request["work_item_id"] = item["work_item_id"]
    request["context_bundle"]["work_item"]["work_item_id"] = item["work_item_id"]
    request["context_digest"] = hashlib.sha256(
        json.dumps(
            request["context_bundle"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    scope = {
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "attempt_id": request["attempt_id"],
        "worker_id": request["worker_id"],
        "provider_id": provider.provider_id,
        "terms_version": provider.terms_version,
        "data_classification": request["data_classification"],
        "contains_source_code": str(request["contains_source_code"]).lower(),
        "cost_cap_microusd": str(request["cost_cap_microusd"]),
        "estimated_cost_microusd": str(request["estimated_cost_microusd"]),
        "max_input_tokens": "1000",
        "max_output_tokens": "500",
    }
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="model.remote",
        subject_digest=request["context_digest"],
        scope=scope,
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    return approval


def remote_provider(**overrides):
    values = {
        "provider_id": "remote-test-provider",
        "is_local": False,
        "available": True,
        "terms_version": "terms-2026-01",
        "accepted_terms_version": "terms-2026-01",
        "eligible_classifications": ("public", "internal"),
        "supports_source_code": False,
    }
    values.update(overrides)
    return ModelProviderDescriptor(**values)


def test_route_prefers_available_local_provider_without_remote_approval(tmp_path):
    local = ModelProviderDescriptor(
        provider_id="local-ollama",
        is_local=True,
        available=True,
    )
    result = route(
        request_data(contains_source_code=True, data_classification="confidential"),
        local_provider=local,
        remote_provider=remote_provider(),
    )

    assert result["decision"] == "allow"
    assert result["route"] == "local"
    assert result["reason_code"] == "local_first"
    assert result["approval_consumed"] is False
    assert result["network_request_performed"] is False
    assert result["model_invoked"] is False


def test_remote_route_is_denied_by_default_without_exact_approval():
    result = route(
        request_data(),
        local_provider=None,
        remote_provider=remote_provider(),
    )
    assert result["decision"] == "deny"
    assert result["reason_code"] == "remote_approval_required"
    assert result["network_request_performed"] is False


def test_remote_route_consumes_exact_approval_without_invoking_model(tmp_path):
    database = tmp_path / "factory.sqlite3"
    request = request_data()
    provider = remote_provider()
    approval = setup_model_approval(database, request, provider)

    result = route(
        request,
        local_provider=None,
        remote_provider=provider,
        broker=ModelEgressBroker(),
        database_path=str(database),
        remote_approval_id=approval["approval_id"],
        limits={"max_input_tokens": 1000, "max_output_tokens": 500},
    )

    assert result["decision"] == "allow"
    assert result["route"] == "remote"
    assert result["approval_consumed"] is True
    assert result["authorization"]["network_request_performed"] is False
    assert result["model_invoked"] is False
    with session(database) as connection:
        stored = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
    assert stored["status"] == "Consumed"


def test_remote_approval_cannot_be_replayed(tmp_path):
    database = tmp_path / "factory.sqlite3"
    request = request_data()
    provider = remote_provider()
    approval = setup_model_approval(database, request, provider)
    broker = ModelEgressBroker()

    first = route(
        request,
        local_provider=None,
        remote_provider=provider,
        broker=broker,
        database_path=str(database),
        remote_approval_id=approval["approval_id"],
        limits={"max_input_tokens": 1000, "max_output_tokens": 500},
    )
    second = route(
        request,
        local_provider=None,
        remote_provider=provider,
        broker=broker,
        database_path=str(database),
        remote_approval_id=approval["approval_id"],
        limits={"max_input_tokens": 1000, "max_output_tokens": 500},
    )

    assert first["decision"] == "allow"
    assert second["decision"] == "deny"
    assert second["reason_code"] == "remote_egress_denied"


@pytest.mark.parametrize(
    "provider_overrides, request_overrides, expected_reason",
    [
        ({"accepted_terms_version": "old-terms"}, {}, "provider terms are not accepted"),
        ({"eligible_classifications": ("public",)}, {}, "not eligible"),
        ({"eligible_classifications": ("confidential",), "supports_source_code": False}, {"contains_source_code": True}, "source-code processing"),
        ({}, {"estimated_cost_microusd": 3000}, "exceeds the approved cost cap"),
    ],
)
def test_remote_egress_policy_denials_do_not_consume_approval(
    tmp_path, provider_overrides, request_overrides, expected_reason
):
    database = tmp_path / "factory.sqlite3"
    request = request_data(**request_overrides)
    provider = remote_provider(**provider_overrides)
    approval = setup_model_approval(database, request, provider)

    result = route(
        request,
        local_provider=None,
        remote_provider=provider,
        broker=ModelEgressBroker(),
        database_path=str(database),
        remote_approval_id=approval["approval_id"],
        limits={"max_input_tokens": 1000, "max_output_tokens": 500},
    )

    assert result["decision"] == "deny"
    assert expected_reason in result["reason"]
    with session(database) as connection:
        stored = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
    assert stored["status"] == "Approved"


def test_remote_egress_requires_exact_context_and_scope(tmp_path):
    database = tmp_path / "factory.sqlite3"
    request = request_data()
    provider = remote_provider()
    approval = setup_model_approval(database, request, provider)
    changed = dict(request)
    changed["context_bundle"] = dict(request["context_bundle"])
    changed["context_bundle"]["work_item"]["description"] = "Different context bytes"
    changed["context_digest"] = hashlib.sha256(
        json.dumps(
            changed["context_bundle"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()

    result = route(
        changed,
        local_provider=None,
        remote_provider=provider,
        broker=ModelEgressBroker(),
        database_path=str(database),
        remote_approval_id=approval["approval_id"],
        limits={"max_input_tokens": 1000, "max_output_tokens": 500},
    )

    assert result["decision"] == "deny"
    assert "digest mismatch" in result["reason"]


def test_model_request_rejects_malformed_digest_and_unknown_fields():
    with pytest.raises(ValueError, match="context_digest"):
        route(
            request_data(context_digest="not-a-digest"),
            local_provider=None,
        )
    with pytest.raises(ValueError, match="exactly"):
        route(
            request_data(unreviewed_context="extra"),
            local_provider=None,
        )


def test_unconfigured_provider_cannot_invoke_model():
    adapter = UnconfiguredModelProvider(
        ModelProviderDescriptor(provider_id="local", is_local=True, available=True)
    )
    with pytest.raises(ModelInvocationDisabled, match="disabled"):
        adapter.invoke({})


def test_model_route_status_is_local_first_and_remote_deny():
    status = model_route_status()
    assert status["routing"] == "local_first"
    assert status["remote_default"] == "deny"
    assert status["automatic_source_code_egress"] is False
    assert status["provider_invocation"] == "disabled"



def test_model_cli_local_route_and_status(tmp_path, capsys):
    request_file = tmp_path / "request.json"
    provider_file = tmp_path / "local-provider.json"
    request_file.write_text(json.dumps(request_data()), encoding="utf-8")
    provider_file.write_text(
        json.dumps({
            "provider_id": "local-test",
            "is_local": True,
            "available": True,
            "eligible_classifications": ["public", "internal", "confidential", "restricted"],
        }),
        encoding="utf-8",
    )

    assert main([
        "model", "route",
        "--request-file", str(request_file),
        "--local-provider-file", str(provider_file),
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["route"] == "local"
    assert result["network_request_performed"] is False

    assert main(["model", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["remote_default"] == "deny"
    assert status["provider_invocation"] == "disabled"



def test_model_route_cannot_downgrade_context_classification(tmp_path):
    database = tmp_path / "factory.sqlite3"
    request = request_data()
    provider = remote_provider()
    approval = setup_model_approval(database, request, provider)
    downgraded = dict(request, data_classification="public")

    with pytest.raises(ValueError, match="does not match the verified context bundle"):
        route(
            downgraded,
            local_provider=None,
            remote_provider=provider,
            broker=ModelEgressBroker(),
            database_path=str(database),
            remote_approval_id=approval["approval_id"],
        )
    with session(database) as connection:
        stored = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
    assert stored["status"] == "Approved"




def test_model_status_cli_reports_resource_aware_layer(capsys):
    result = main(["model", "status"])
    output = json.loads(capsys.readouterr().out)

    assert result == 0
    assert output["resource_aware_inference"]["selection"] == "deterministic_capability_and_resource_fit"
    assert output["resource_aware_inference"]["qualification"] == "trusted_verifier_required"
    assert output["resource_aware_inference"]["provider_invocation"] == "disabled"
