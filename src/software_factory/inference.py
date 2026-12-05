"""Resource-aware, local-first model selection.

This module selects a qualified model route; it never invokes a provider.
Remote routes still require the existing per-attempt Model Egress Broker.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Callable

from software_factory.models import (
    ModelEgressBroker,
    ModelProviderDescriptor,
    route as authorize_model_route,
)

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_CLASSIFICATIONS = {"public", "internal", "confidential", "restricted"}
_ACCELERATORS = {"cpu", "cuda", "rocm", "metal", "none"}


@dataclass(frozen=True)
class HostResources:
    host_fingerprint: str
    cpu_cores: int
    available_ram_mb: int
    available_vram_mb: int
    accelerator: str

    def __post_init__(self) -> None:
        if not isinstance(self.host_fingerprint, str) or not _DIGEST.fullmatch(self.host_fingerprint):
            raise ValueError("host_fingerprint must be a lowercase SHA-256 digest")
        for field_name in ("cpu_cores", "available_ram_mb"):
            value = getattr(self, field_name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{field_name} must be a positive integer")
        if type(self.available_vram_mb) is not int or self.available_vram_mb < 0:
            raise ValueError("available_vram_mb must be a non-negative integer")
        if not isinstance(self.accelerator, str) or self.accelerator not in _ACCELERATORS:
            raise ValueError(f"accelerator must be one of {sorted(_ACCELERATORS)}")


@dataclass(frozen=True)
class TaskRequirements:
    task_type: str
    minimum_quality: float
    context_tokens: int
    data_classification: str
    contains_source_code: bool
    maximum_latency_ms: int
    cost_cap_microusd: int

    def __post_init__(self) -> None:
        if not isinstance(self.task_type, str) or not self.task_type.strip() or len(self.task_type) > 64:
            raise ValueError("task_type must be a non-empty string of at most 64 characters")
        if (
            isinstance(self.minimum_quality, bool)
            or not isinstance(self.minimum_quality, (int, float))
            or not math.isfinite(self.minimum_quality)
            or not 0 <= self.minimum_quality <= 1
        ):
            raise ValueError("minimum_quality must be a finite number between 0 and 1")
        if type(self.context_tokens) is not int or self.context_tokens < 1:
            raise ValueError("context_tokens must be a positive integer")
        if not isinstance(self.data_classification, str) or self.data_classification not in _CLASSIFICATIONS:
            raise ValueError("data_classification is not supported")
        if type(self.contains_source_code) is not bool:
            raise ValueError("contains_source_code must be a boolean")
        if type(self.maximum_latency_ms) is not int or self.maximum_latency_ms < 1:
            raise ValueError("maximum_latency_ms must be a positive integer")
        if type(self.cost_cap_microusd) is not int or self.cost_cap_microusd < 1:
            raise ValueError("cost_cap_microusd must be a positive integer")


@dataclass(frozen=True)
class ModelCandidate:
    model_id: str
    provider: ModelProviderDescriptor
    qualification_digest: str
    host_fingerprint: str | None
    supported_task_types: tuple[str, ...]
    quality_score: float
    max_context_tokens: int
    min_cpu_cores: int
    min_ram_mb: int
    min_vram_mb: int
    required_accelerator: str | None
    estimated_latency_ms: int
    eligible_classifications: tuple[str, ...]
    supports_source_code: bool
    estimated_cost_microusd: int

    def __post_init__(self) -> None:
        if not isinstance(self.model_id, str) or not self.model_id.strip() or len(self.model_id) > 128:
            raise ValueError("model_id must be a non-empty string of at most 128 characters")
        if not isinstance(self.provider, ModelProviderDescriptor):
            raise ValueError("provider must be a ModelProviderDescriptor")
        if not isinstance(self.qualification_digest, str) or not _DIGEST.fullmatch(self.qualification_digest):
            raise ValueError("qualification_digest must be a lowercase SHA-256 digest")
        if self.provider.is_local:
            if not isinstance(self.host_fingerprint, str) or not _DIGEST.fullmatch(self.host_fingerprint):
                raise ValueError("local candidates require a host_fingerprint digest")
        elif self.host_fingerprint is not None:
            raise ValueError("remote candidates must not be bound to a local host fingerprint")
        if isinstance(self.supported_task_types, list):
            object.__setattr__(self, "supported_task_types", tuple(self.supported_task_types))
        if not isinstance(self.supported_task_types, tuple) or not self.supported_task_types or any(
            not isinstance(item, str) or not item.strip() for item in self.supported_task_types
        ):
            raise ValueError("supported_task_types must be a non-empty tuple of names")
        if (
            isinstance(self.quality_score, bool)
            or not isinstance(self.quality_score, (int, float))
            or not math.isfinite(self.quality_score)
            or not 0 <= self.quality_score <= 1
        ):
            raise ValueError("quality_score must be a finite number between 0 and 1")
        for field_name in (
            "max_context_tokens", "min_cpu_cores", "min_ram_mb",
            "estimated_latency_ms",
        ):
            value = getattr(self, field_name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{field_name} must be a positive integer")
        for field_name in ("min_vram_mb", "estimated_cost_microusd"):
            value = getattr(self, field_name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{field_name} must be a non-negative integer")
        if self.required_accelerator is not None and (
            not isinstance(self.required_accelerator, str)
            or self.required_accelerator not in _ACCELERATORS
        ):
            raise ValueError("required_accelerator is not supported")
        if isinstance(self.eligible_classifications, list):
            object.__setattr__(self, "eligible_classifications", tuple(self.eligible_classifications))
        if not isinstance(self.eligible_classifications, tuple) or any(
            not isinstance(item, str) or item not in _CLASSIFICATIONS
            for item in self.eligible_classifications
        ):
            raise ValueError("eligible_classifications contains an unknown classification")
        if type(self.supports_source_code) is not bool:
            raise ValueError("supports_source_code must be a boolean")
        if self.provider.is_local != bool(self.host_fingerprint):
            raise ValueError("provider locality and host binding are inconsistent")


QualificationVerifier = Callable[[dict[str, Any]], bool]


def resource_aware_route(
    host: HostResources,
    task: TaskRequirements,
    candidates: list[ModelCandidate],
    *,
    qualification_verifier: QualificationVerifier | None = None,
    egress_request: dict[str, Any] | None = None,
    broker: ModelEgressBroker | None = None,
    database_path: str | None = None,
    remote_approval_id: str | None = None,
    egress_limits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Select the best eligible local model, otherwise require approved remote egress.

    The injected qualification verifier must check the candidate's qualification
    digest against a trusted registry/attestation source. Without it, all models
    are rejected. This module deliberately has no built-in trust-root shortcut.
    """
    if not isinstance(host, HostResources):
        raise ValueError("host must be a HostResources snapshot")
    if not isinstance(task, TaskRequirements):
        raise ValueError("task must be TaskRequirements")
    if not isinstance(candidates, list) or any(
        not isinstance(item, ModelCandidate) for item in candidates
    ):
        raise ValueError("candidates must be a list of ModelCandidate values")
    model_ids = [item.model_id for item in candidates]
    if len(model_ids) != len(set(model_ids)):
        raise ValueError("model_id values must be unique")

    eligible_local: list[ModelCandidate] = []
    eligible_remote: list[ModelCandidate] = []
    rejected: list[dict[str, Any]] = []
    for candidate in candidates:
        reasons = _eligibility_reasons(
            host,
            task,
            candidate,
            qualification_verifier=qualification_verifier,
        )
        if reasons:
            rejected.append({"model_id": candidate.model_id, "reasons": reasons})
        elif candidate.provider.is_local:
            eligible_local.append(candidate)
        else:
            eligible_remote.append(candidate)

    eligible_local.sort(key=_candidate_rank)
    if eligible_local:
        selected = eligible_local[0]
        return {
            "decision": "allow",
            "route": "local",
            "model_id": selected.model_id,
            "provider_id": selected.provider.provider_id,
            "reason_code": "best_qualified_local_fit",
            "reason": (
                "Selected the highest-quality qualified local model that fits "
                "the task, host resources, privacy, context, and latency limits."
            ),
            "qualification_digest": selected.qualification_digest,
            "eligible_local_candidates": [item.model_id for item in eligible_local],
            "rejected_candidates": rejected,
            "approval_consumed": False,
            "network_request_performed": False,
            "model_invoked": False,
        }

    eligible_remote.sort(key=_candidate_rank)
    if not eligible_remote:
        return _denied(
            "no_qualified_candidate",
            "No candidate passed qualification, task capability, privacy, and resource checks.",
            rejected,
        )

    selected = eligible_remote[0]
    if egress_request is None or broker is None or database_path is None or not remote_approval_id:
        return {
            **_denied(
                "remote_approval_required",
                "A qualified remote model exists, but exact per-attempt egress approval is required.",
                rejected,
            ),
            "model_id": selected.model_id,
            "provider_id": selected.provider.provider_id,
            "qualification_digest": selected.qualification_digest,
        }

    if not isinstance(egress_request, dict):
        raise ValueError("egress_request must be an object")
    if egress_request.get("data_classification") != task.data_classification:
        return _denied("request_task_mismatch", "Egress request classification differs from task requirements.", rejected)
    if egress_request.get("contains_source_code") is not task.contains_source_code:
        return _denied("request_task_mismatch", "Egress request source-code flag differs from task requirements.", rejected)

    scoped_request = dict(egress_request)
    scoped_request["estimated_cost_microusd"] = selected.estimated_cost_microusd
    scoped_request["cost_cap_microusd"] = task.cost_cap_microusd
    authorization = authorize_model_route(
        scoped_request,
        local_provider=None,
        remote_provider=selected.provider,
        broker=broker,
        database_path=database_path,
        remote_approval_id=remote_approval_id,
        model_id=selected.model_id,
        limits=egress_limits,
    )
    if authorization["decision"] != "allow":
        return {
            **authorization,
            "model_id": selected.model_id,
            "qualification_digest": selected.qualification_digest,
            "rejected_candidates": rejected,
        }
    return {
        **authorization,
        "model_id": selected.model_id,
        "qualification_digest": selected.qualification_digest,
        "reason_code": "approved_resource_aware_remote_fallback",
        "reason": "No qualified local model fit; exact remote egress approval was consumed.",
        "rejected_candidates": rejected,
        "model_invoked": False,
        "network_request_performed": False,
    }


def _eligibility_reasons(
    host: HostResources,
    task: TaskRequirements,
    candidate: ModelCandidate,
    *,
    qualification_verifier: QualificationVerifier | None,
) -> list[str]:
    reasons: list[str] = []
    if not candidate.provider.available:
        reasons.append("provider_unavailable")
    if qualification_verifier is None:
        reasons.append("qualification_verifier_unavailable")
    else:
        record = {
            "model_id": candidate.model_id,
            "provider_id": candidate.provider.provider_id,
            "is_local": candidate.provider.is_local,
            "qualification_digest": candidate.qualification_digest,
            "host_fingerprint": candidate.host_fingerprint,
            "supported_task_types": list(candidate.supported_task_types),
            "quality_score": candidate.quality_score,
            "max_context_tokens": candidate.max_context_tokens,
            "min_cpu_cores": candidate.min_cpu_cores,
            "min_ram_mb": candidate.min_ram_mb,
            "min_vram_mb": candidate.min_vram_mb,
            "required_accelerator": candidate.required_accelerator,
            "estimated_latency_ms": candidate.estimated_latency_ms,
            "eligible_classifications": list(candidate.eligible_classifications),
            "supports_source_code": candidate.supports_source_code,
            "estimated_cost_microusd": candidate.estimated_cost_microusd,
        }
        try:
            verified = qualification_verifier(record) is True
        except Exception:
            verified = False
        if not verified:
            reasons.append("qualification_not_verified")

    if candidate.provider.is_local:
        if candidate.host_fingerprint != host.host_fingerprint:
            reasons.append("host_fingerprint_mismatch")
        if candidate.min_cpu_cores > host.cpu_cores:
            reasons.append("insufficient_cpu_cores")
        if candidate.min_ram_mb > host.available_ram_mb:
            reasons.append("insufficient_ram")
        if candidate.min_vram_mb > host.available_vram_mb:
            reasons.append("insufficient_vram")
        if (
            candidate.required_accelerator not in (None, "none")
            and candidate.required_accelerator != host.accelerator
        ):
            reasons.append("accelerator_unavailable")
    if task.task_type not in candidate.supported_task_types:
        reasons.append("task_type_unsupported")
    if candidate.quality_score < task.minimum_quality:
        reasons.append("quality_below_minimum")
    if candidate.max_context_tokens < task.context_tokens:
        reasons.append("context_window_too_small")
    if task.data_classification not in candidate.eligible_classifications:
        reasons.append("data_classification_not_supported")
    if task.contains_source_code and not candidate.supports_source_code:
        reasons.append("source_code_not_supported")
    if candidate.estimated_latency_ms > task.maximum_latency_ms:
        reasons.append("latency_budget_exceeded")
    if candidate.estimated_cost_microusd > task.cost_cap_microusd:
        reasons.append("cost_cap_exceeded")
    if not candidate.provider.is_local:
        if (
            not candidate.provider.terms_version
            or candidate.provider.accepted_terms_version != candidate.provider.terms_version
        ):
            reasons.append("provider_terms_not_accepted")
        if task.data_classification not in candidate.provider.eligible_classifications:
            reasons.append("provider_data_classification_not_supported")
        if task.contains_source_code and not candidate.provider.supports_source_code:
            reasons.append("provider_source_code_not_supported")
    return reasons


def _candidate_rank(candidate: ModelCandidate) -> tuple[float, int, int, int, str]:
    return (
        -float(candidate.quality_score),
        candidate.estimated_latency_ms,
        candidate.min_ram_mb,
        candidate.min_vram_mb,
        candidate.model_id,
    )


def _denied(reason_code: str, reason: str, rejected: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "decision": "deny",
        "route": "none",
        "model_id": None,
        "provider_id": None,
        "reason_code": reason_code,
        "reason": reason,
        "rejected_candidates": rejected,
        "approval_consumed": False,
        "network_request_performed": False,
        "model_invoked": False,
    }


def resource_aware_status() -> dict[str, Any]:
    return {
        "selection": "deterministic_capability_and_resource_fit",
        "preference": "qualified_local_first",
        "qualification": "trusted_verifier_required",
        "adapter_qualification": "independent_ed25519_manifest_gate_available_unconfigured",
        "host_binding": "local_candidates_bound_to_host_fingerprint",
        "privacy": "task_and_provider_classification_enforced",
        "remote_fallback": "exact_per_attempt_egress_approval",
        "automatic_remote_fallback": False,
        "invocation_gateway": "qualified_adapter_contract_available",
        "provider_invocation": "disabled",
        "provider_invocation_reason": "requires_registered_qualified_provider_adapter",
    }
