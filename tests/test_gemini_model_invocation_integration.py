from __future__ import annotations

import base64
import hashlib
import inspect
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from software_factory import service
from software_factory.context import build_context
from software_factory.db import session
from software_factory.gemini_text_adapter import GeminiTextModelAdapter
from software_factory.inference import HostResources, ModelCandidate, TaskRequirements
from software_factory.model_invocation import (
    QualifiedProviderBinding,
    compute_adapter_source_digest,
    invoke_resource_aware_model,
)
from software_factory.models import ModelEgressBroker, ModelProviderDescriptor
from software_factory.provider_adapter_attestation import (
    ProviderAdapterAttestationGate,
    build_provider_adapter_manifest,
    finalize_provider_adapter_manifest,
    provider_adapter_manifest_signing_payload,
)


class FakeGeminiTransport:
    def __init__(self):
        self.calls = []

    def post_json(self, url, *, headers, body, timeout_seconds, max_response_bytes):
        self.calls.append({
            "url": url,
            "headers": headers,
            "body": json.loads(body),
            "timeout_seconds": timeout_seconds,
            "max_response_bytes": max_response_bytes,
        })
        return {
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": "The booking validation needs a server-side guard."}]},
            }],
            "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 28},
            "modelVersion": "v1",
        }

from package_support import make_package
from pricing_support import limits_scope, make_policy


def test_gemini_adapter_runs_through_signed_model_gateway_and_exact_remote_approval(tmp_path):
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
        title="Analyze booking validation",
        description="Review the booking validation flow.",
        acceptance_criteria=["Identify validation risks"],
    )
    context = build_context(
        item,
        role="planner",
        budget_bytes=10000,
        sources=[],
    )["context"]
    context_digest = hashlib.sha256(
        json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    context_request = {
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "attempt_id": "attempt-gemini-integration",
        "worker_id": "planner-01",
        "context_digest": context_digest,
        "context_bundle": context,
        "data_classification": context["data_classification"],
        "contains_source_code": context["contains_source_code"],
        "estimated_cost_microusd": 100,
        "cost_cap_microusd": 1000,
    }
    task = TaskRequirements(
        task_type="analysis",
        minimum_quality=0.8,
        context_tokens=1000,
        data_classification=context["data_classification"],
        contains_source_code=context["contains_source_code"],
        maximum_latency_ms=30000,
        cost_cap_microusd=1000,
    )
    host = HostResources(
        host_fingerprint=hashlib.sha256(b"small-test-host").hexdigest(),
        cpu_cores=2,
        available_ram_mb=256,
        available_vram_mb=0,
        accelerator="cpu",
    )
    provider = ModelProviderDescriptor(
        provider_id="google-gemini",
        is_local=False,
        available=True,
        terms_version="terms-v1",
        accepted_terms_version="terms-v1",
        eligible_classifications=("internal",),
        supports_source_code=False,
    )
    policy = make_policy("gemini-3.5-flash-lite", provider_id="google-gemini", rate_in=2_000, rate_out=100_000)
    candidate = ModelCandidate(
        model_id="gemini-3.5-flash-lite",
        provider=provider,
        qualification_digest=hashlib.sha256(b"qualified-model").hexdigest(),
        host_fingerprint=None,
        supported_task_types=("analysis",),
        quality_score=0.95,
        max_context_tokens=16000,
        min_cpu_cores=2,
        min_ram_mb=2048,
        min_vram_mb=0,
        required_accelerator=None,
        estimated_latency_ms=500,
        eligible_classifications=("internal",),
        supports_source_code=False,
        estimated_cost_microusd=100,
    )

    scope = {
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "attempt_id": context_request["attempt_id"],
        "worker_id": context_request["worker_id"],
        "provider_id": provider.provider_id,
        "terms_version": provider.terms_version,
        "data_classification": context_request["data_classification"],
        "contains_source_code": "false",
        "cost_cap_microusd": "1000",
        "estimated_cost_microusd": "100",
        "model_id": candidate.model_id,
        **limits_scope(policy, max_input=20_000, max_output=500, worst=90),
    }
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="model.remote",
        subject_digest=context_digest,
        scope=scope,
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )

    transport = FakeGeminiTransport()
    adapter = GeminiTextModelAdapter(
        descriptor=provider,
        model_id=candidate.model_id,
        api_key="test-only-api-key",
        transport=transport,
        model_version="v1",
    )
    adapter_digest = compute_adapter_source_digest(adapter)

    reviewer_key = Ed25519PrivateKey.generate()
    reviewer_public_key = reviewer_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    now = datetime.now(timezone.utc)
    package_spec, package_digest = make_package(
        tmp_path / "pkg",
        {"src/gemini_text_adapter.py": Path(inspect.getsourcefile(GeminiTextModelAdapter)).read_bytes(),
         "docs/notes.md": b"notes"},
        adapter_path="src/gemini_text_adapter.py",
    )
    unsigned_manifest = build_provider_adapter_manifest(
        provider_id=provider.provider_id,
        adapter_digest=adapter_digest,
        package_digest=package_digest,
        model_ids=[candidate.model_id],
        is_local=False,
        terms_version=provider.terms_version,
        eligible_classifications=["internal"],
        supports_source_code=False,
        signer_id="independent-reviewer",
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(days=30)).isoformat(),
    )
    signature = reviewer_key.sign(
        provider_adapter_manifest_signing_payload(unsigned_manifest)
    )
    manifest = finalize_provider_adapter_manifest(
        unsigned_manifest,
        signature=signature,
    )
    manifest_path = tmp_path / "provider-adapter.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_path.chmod(0o600)
    trust_store_path = tmp_path / "trust-store.json"
    trust_store_path.write_text(json.dumps({
        "schema_version": 1,
        "trusted_signers": {
            "independent-reviewer": {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(reviewer_public_key).decode("ascii"),
            }
        },
    }), encoding="utf-8")
    trust_store_path.chmod(0o600)
    adapter_gate = ProviderAdapterAttestationGate(
        manifest_path=manifest_path,
        trust_store_path=trust_store_path,
        independent_signers={
            "independent-reviewer": hashlib.sha256(reviewer_public_key).hexdigest()
        },
        owner_signer_ids={"owner-approval-key"},
        package=package_spec,
    )

    result = invoke_resource_aware_model(
        database,
        host=host,
        task=task,
        candidates=[candidate],
        context_request=context_request,
        provider_adapters={
            provider.provider_id: QualifiedProviderBinding(adapter, adapter_digest)
        },
        qualification_verifier=lambda claim: (
            claim["qualification_digest"] == candidate.qualification_digest
        ),
        adapter_qualification_verifier=adapter_gate,
        broker=ModelEgressBroker(),
        remote_approval_id=approval["approval_id"],
        max_input_tokens=20_000,
        max_output_tokens=500,
        pricing_policy=policy,
        pricing_model_versions={"gemini-3.5-flash-lite": "v1"},
    )

    assert result["decision"] == "allow"
    assert result["route"] == "remote"
    assert result["approval_consumed"] is True
    assert result["model_invoked"] is True
    assert result["network_request_performed"] is True
    assert result["response"]["content"] == "The booking validation needs a server-side guard."
    assert result["response"]["usage"] == {"input_tokens": 120, "output_tokens": 28}
    assert len(transport.calls) == 1
    assert transport.calls[0]["headers"]["x-goog-api-key"] == "test-only-api-key"
    assert "test-only-api-key" not in transport.calls[0]["url"]
    assert transport.calls[0]["timeout_seconds"] == 60
    assert transport.calls[0]["max_response_bytes"] == 1024 * 1024
    with session(database) as connection:
        stored = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
        event = connection.execute(
            "SELECT event_type, payload_json FROM events WHERE aggregate_type = 'ModelInvocation'"
        ).fetchone()
    assert stored["status"] == "Consumed"
    assert event["event_type"] == "ModelInvocationCompleted"
    assert "The booking validation needs a server-side guard." not in event["payload_json"]
    with session(database) as connection:  # the credential must not reach any persisted row
        dump = json.dumps([
            dict(row) for table in ("events", "approvals")
            for row in connection.execute(f"SELECT * FROM {table}").fetchall()
        ], default=str)
    assert "test-only-api-key" not in dump
