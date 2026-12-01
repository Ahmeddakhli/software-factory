import hashlib

from software_factory.inference import (
    HostResources,
    ModelCandidate,
    TaskRequirements,
    resource_aware_route,
    resource_aware_status,
)
from software_factory.models import ModelProviderDescriptor


HOST_DIGEST = hashlib.sha256(b"factory-host").hexdigest()
QUAL_DIGEST = hashlib.sha256(b"qualified-model-report").hexdigest()


def host(**overrides):
    values = {
        "host_fingerprint": HOST_DIGEST,
        "cpu_cores": 8,
        "available_ram_mb": 8192,
        "available_vram_mb": 4096,
        "accelerator": "cuda",
    }
    values.update(overrides)
    return HostResources(**values)


def task(**overrides):
    values = {
        "task_type": "code_review",
        "minimum_quality": 0.75,
        "context_tokens": 12000,
        "data_classification": "confidential",
        "contains_source_code": True,
        "maximum_latency_ms": 30000,
        "cost_cap_microusd": 5000,
    }
    values.update(overrides)
    return TaskRequirements(**values)


def candidate(model_id, *, local=True, **overrides):
    values = {
        "model_id": model_id,
        "provider": ModelProviderDescriptor(
            provider_id=f"provider-{model_id}",
            is_local=local,
            available=True,
            eligible_classifications=("public", "internal", "confidential"),
            supports_source_code=True,
            terms_version=None if local else "v1",
            accepted_terms_version=None if local else "v1",
        ),
        "qualification_digest": QUAL_DIGEST,
        "host_fingerprint": HOST_DIGEST if local else None,
        "supported_task_types": ("code_review", "implementation"),
        "quality_score": 0.85,
        "max_context_tokens": 32000,
        "min_cpu_cores": 4,
        "min_ram_mb": 4096,
        "min_vram_mb": 2048,
        "required_accelerator": "cuda",
        "estimated_latency_ms": 12000,
        "eligible_classifications": ("public", "internal", "confidential"),
        "supports_source_code": True,
        "estimated_cost_microusd": 0 if local else 1500,
    }
    values.update(overrides)
    return ModelCandidate(**values)


def trusted(candidate_record):
    return candidate_record["qualification_digest"] == QUAL_DIGEST


def test_local_first_selects_best_qualified_candidate_and_ignores_higher_remote_score():
    local_a = candidate("local-a", quality_score=0.81, estimated_latency_ms=9000)
    local_b = candidate("local-b", quality_score=0.92, estimated_latency_ms=14000)
    remote = candidate(
        "remote-best",
        local=False,
        quality_score=0.99,
        estimated_latency_ms=1000,
    )

    result = resource_aware_route(
        host(),
        task(),
        [local_a, remote, local_b],
        qualification_verifier=trusted,
    )

    assert result["decision"] == "allow"
    assert result["route"] == "local"
    assert result["model_id"] == "local-b"
    assert result["provider_id"] == "provider-local-b"
    assert result["reason_code"] == "best_qualified_local_fit"
    assert result["model_invoked"] is False
    assert result["network_request_performed"] is False


def test_candidates_are_filtered_by_resources_quality_context_latency_and_task():
    candidates = [
        candidate("low-ram", min_ram_mb=9000),
        candidate("low-vram", min_vram_mb=5000),
        candidate("low-quality", quality_score=0.5),
        candidate("long-context", max_context_tokens=4000),
        candidate("slow", estimated_latency_ms=50000),
        candidate("wrong-task", supported_task_types=("summarization",)),
        candidate("winner", quality_score=0.8),
    ]

    result = resource_aware_route(
        host(),
        task(),
        candidates,
        qualification_verifier=trusted,
    )

    assert result["decision"] == "allow"
    assert result["model_id"] == "winner"
    rejected = {item["model_id"]: item["reasons"] for item in result["rejected_candidates"]}
    assert "insufficient_ram" in rejected["low-ram"]
    assert "insufficient_vram" in rejected["low-vram"]
    assert "quality_below_minimum" in rejected["low-quality"]
    assert "context_window_too_small" in rejected["long-context"]
    assert "latency_budget_exceeded" in rejected["slow"]
    assert "task_type_unsupported" in rejected["wrong-task"]


def test_local_candidate_must_match_current_host_fingerprint():
    result = resource_aware_route(
        host(),
        task(),
        [candidate("stale-host", host_fingerprint="f" * 64)],
        qualification_verifier=trusted,
    )

    assert result["decision"] == "deny"
    assert result["reason_code"] == "no_qualified_candidate"
    assert "host_fingerprint_mismatch" in result["rejected_candidates"][0]["reasons"]


def test_missing_or_failing_qualification_verifier_fails_closed():
    unverified = resource_aware_route(host(), task(), [candidate("local")])
    verifier_error = resource_aware_route(
        host(),
        task(),
        [candidate("local")],
        qualification_verifier=lambda _: (_ for _ in ()).throw(RuntimeError("registry unavailable")),
    )

    assert unverified["decision"] == "deny"
    assert "qualification_verifier_unavailable" in unverified["rejected_candidates"][0]["reasons"]
    assert verifier_error["decision"] == "deny"
    assert "qualification_not_verified" in verifier_error["rejected_candidates"][0]["reasons"]


def test_privacy_and_source_code_capability_are_enforced():
    result = resource_aware_route(
        host(),
        task(data_classification="restricted"),
        [candidate("not-eligible")],
        qualification_verifier=trusted,
    )

    assert result["decision"] == "deny"
    assert "data_classification_not_supported" in result["rejected_candidates"][0]["reasons"]

    source_result = resource_aware_route(
        host(),
        task(),
        [candidate("no-source", supports_source_code=False)],
        qualification_verifier=trusted,
    )
    assert source_result["decision"] == "deny"
    assert "source_code_not_supported" in source_result["rejected_candidates"][0]["reasons"]


def test_remote_candidate_is_never_invoked_and_requires_egress_approval():
    remote = candidate(
        "remote-reviewer",
        local=False,
        quality_score=0.91,
        estimated_latency_ms=8000,
    )
    result = resource_aware_route(
        host(available_ram_mb=1024, available_vram_mb=0, accelerator="cpu"),
        task(),
        [remote],
        qualification_verifier=trusted,
    )

    assert result["decision"] == "deny"
    assert result["reason_code"] == "remote_approval_required"
    assert result["route"] == "none"
    assert result["model_invoked"] is False
    assert result["network_request_performed"] is False


def test_duplicate_model_ids_and_invalid_host_resources_are_rejected():
    duplicate = candidate("same")
    import pytest

    with pytest.raises(ValueError, match="unique"):
        resource_aware_route(
            host(),
            task(),
            [duplicate, duplicate],
            qualification_verifier=trusted,
        )
    with pytest.raises(ValueError, match="available_ram_mb"):
        HostResources(
            host_fingerprint=HOST_DIGEST,
            cpu_cores=4,
            available_ram_mb=0,
            available_vram_mb=0,
            accelerator="cpu",
        )


def test_resource_aware_status_is_explicit_about_unimplemented_provider_execution():
    status = resource_aware_status()
    assert status["selection"] == "deterministic_capability_and_resource_fit"
    assert status["qualification"] == "trusted_verifier_required"
    assert status["provider_invocation"] == "disabled"
    assert status["automatic_remote_fallback"] is False
