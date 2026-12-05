"""Approval-gated invocation gateway for qualified model-provider adapters.

Resource-aware routing remains the authority for model selection and remote
egress approval. This module invokes only an adapter whose exact descriptor
and adapter digest passed an injected trusted qualification verifier.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from software_factory.inference import (
    HostResources,
    ModelCandidate,
    TaskRequirements,
    resource_aware_route,
)
from software_factory.models import ModelEgressBroker, ModelProviderAdapter, validate_model_request
from software_factory.pricing_policy import PricingPolicy, PricingPolicyError
from software_factory.db import session
from software_factory.service import _append_event, _now

_HEX = re.compile(r"^[0-9a-f]{64}$")
_FINISH_REASONS = {"stop", "length", "refusal", "content_filter"}
DEFAULT_MAX_OUTPUT_BYTES = 256 * 1024


class ModelInvocationError(RuntimeError):
    """Raised when an authorized provider invocation cannot be completed safely."""


def compute_adapter_source_digest(adapter_or_class: Any) -> str:
    """Hash the Python source module that defines a provider adapter."""
    adapter_class = adapter_or_class if inspect.isclass(adapter_or_class) else type(adapter_or_class)
    try:
        source_name = inspect.getsourcefile(adapter_class)
    except (TypeError, OSError):
        source_name = None
    if not isinstance(source_name, str) or not source_name:
        raise ValueError("provider adapter must have an inspectable Python source file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(source_name, flags)
    except OSError as error:
        raise ValueError("provider adapter source file could not be opened safely") from error
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 4 * 1024 * 1024:
            raise ValueError("provider adapter source must be a regular file no larger than 4 MiB")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(descriptor, 64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > 4 * 1024 * 1024:
                raise ValueError("provider adapter source exceeds the 4 MiB digest limit")
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(descriptor)


@dataclass(frozen=True)
class QualifiedProviderBinding:
    adapter: ModelProviderAdapter
    adapter_digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.adapter_digest, str) or not _HEX.fullmatch(self.adapter_digest):
            raise ValueError("adapter_digest must be a lowercase SHA-256 digest")
        if not callable(getattr(self.adapter, "invoke", None)):
            raise ValueError("provider adapter must implement invoke(request)")
        if compute_adapter_source_digest(self.adapter) != self.adapter_digest:
            raise ValueError("adapter_digest does not match the loaded provider adapter source")


ProviderAdapterVerifier = Callable[[dict[str, Any]], bool]


def invoke_resource_aware_model(
    database_path: str | Path,
    *,
    host: HostResources,
    task: TaskRequirements,
    candidates: list[ModelCandidate],
    context_request: dict[str, Any],
    provider_adapters: Mapping[str, QualifiedProviderBinding],
    qualification_verifier: Callable[[dict[str, Any]], bool],
    adapter_qualification_verifier: ProviderAdapterVerifier,
    broker: ModelEgressBroker | None = None,
    remote_approval_id: str | None = None,
    timeout_seconds: int = 60,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    max_input_tokens: int | None = None,
    max_output_tokens: int | None = None,
    pricing_policy: PricingPolicy | None = None,
    pricing_model_versions: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Select, authorize, and invoke one qualified adapter; never retries/falls back.

    Remote candidates require explicit token caps and a pinned pricing policy; the worst-case price is
    computed here from those caps, never taken from the caller, and the caps/price are part of the approval.
    """
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 120:
        raise ValueError("timeout_seconds must be between 1 and 120")
    if type(max_output_bytes) is not int or not 1 <= max_output_bytes <= DEFAULT_MAX_OUTPUT_BYTES:
        raise ValueError(f"max_output_bytes must be between 1 and {DEFAULT_MAX_OUTPUT_BYTES}")
    if not isinstance(provider_adapters, Mapping) or not provider_adapters:
        raise ModelInvocationError("no qualified provider adapters are registered")
    if not callable(qualification_verifier) or not callable(adapter_qualification_verifier):
        raise ModelInvocationError("trusted model and adapter qualification verifiers are required")
    try:
        normalized_request = validate_model_request(context_request)
    except (TypeError, ValueError) as error:
        raise ModelInvocationError(f"model context request is invalid: {error}") from error
    if (
        normalized_request["data_classification"] != task.data_classification
        or normalized_request["contains_source_code"] is not task.contains_source_code
        or normalized_request["cost_cap_microusd"] != task.cost_cap_microusd
    ):
        raise ModelInvocationError("model context request does not match task privacy/source/cost requirements")

    remote = [candidate for candidate in candidates if not candidate.provider.is_local]
    egress_limits: dict[str, Any] | None = None
    if remote:
        if len(remote) != 1:
            raise ModelInvocationError("exactly one remote candidate is allowed: no paid fallback chains")
        if (
            type(max_input_tokens) is not int or not 1 <= max_input_tokens <= 1_000_000
            or type(max_output_tokens) is not int or not 1 <= max_output_tokens <= 65_536
        ):
            raise ModelInvocationError("remote invocation requires explicit max_input_tokens and max_output_tokens")
        if not isinstance(pricing_policy, PricingPolicy) or not isinstance(pricing_model_versions, Mapping):
            raise ModelInvocationError("remote invocation requires a pinned pricing policy and model versions")
        chosen = remote[0]
        chosen_binding = provider_adapters.get(chosen.provider.provider_id)
        priced_version = pricing_model_versions.get(chosen.model_id)
        if (
            not isinstance(priced_version, str)
            or getattr(getattr(chosen_binding, "adapter", None), "model_version", None) != priced_version
        ):
            raise ModelInvocationError("adapter model version is not pinned to the priced model version")
        try:
            worst_case = pricing_policy.worst_case_microusd(
                provider_id=chosen.provider.provider_id,
                model_id=chosen.model_id,
                model_version=pricing_model_versions.get(chosen.model_id, ""),
                policy_version=pricing_policy.policy_version,
                max_input_tokens=max_input_tokens,
                max_output_tokens=max_output_tokens,
            )
        except PricingPolicyError as error:
            raise ModelInvocationError(f"remote price could not be established: {error}") from error
        if chosen.estimated_cost_microusd < worst_case or worst_case > task.cost_cap_microusd:
            raise ModelInvocationError("worst-case price exceeds the candidate estimate or the approved cost cap")
        egress_limits = {
            "max_input_tokens": max_input_tokens,
            "max_output_tokens": max_output_tokens,
            "pricing_policy_version": pricing_policy.policy_version,
            "pricing_policy_sha256": pricing_policy.sha256,
            "worst_case_cost_microusd": worst_case,
            "pricing_tier": pricing_policy.tier_for(chosen.model_id),
        }

    # Verify adapter identity before resource routing can consume a remote approval.
    for candidate in candidates:
        binding = provider_adapters.get(candidate.provider.provider_id)
        if not isinstance(binding, QualifiedProviderBinding):
            raise ModelInvocationError(
                f"no qualified adapter binding for provider {candidate.provider.provider_id}"
            )
        if binding.adapter.descriptor != candidate.provider:
            raise ModelInvocationError(
                f"provider adapter descriptor mismatch for {candidate.provider.provider_id}"
            )
        if compute_adapter_source_digest(binding.adapter) != binding.adapter_digest:
            raise ModelInvocationError(
                f"provider adapter source changed after binding for {candidate.provider.provider_id}"
            )
        claim = {
            "provider_id": candidate.provider.provider_id,
            "model_id": candidate.model_id,
            "adapter_digest": binding.adapter_digest,
            "is_local": candidate.provider.is_local,
            "terms_version": candidate.provider.terms_version,
            "eligible_classifications": list(candidate.provider.eligible_classifications),
            "supports_source_code": candidate.provider.supports_source_code,
        }
        try:
            verified = adapter_qualification_verifier(claim) is True
        except Exception:
            verified = False
        if not verified:
            raise ModelInvocationError(
                f"provider adapter qualification failed for {candidate.provider.provider_id}"
            )

    route = resource_aware_route(
        host,
        task,
        candidates,
        qualification_verifier=qualification_verifier,
        egress_request=normalized_request,
        broker=broker,
        database_path=str(database_path),
        remote_approval_id=remote_approval_id,
        egress_limits=egress_limits,
    )
    if route.get("decision") != "allow":
        return {
            **route,
            "model_invoked": False,
            "network_request_performed": False,
            "response": None,
        }

    selected = next(
        (candidate for candidate in candidates if candidate.model_id == route.get("model_id")),
        None,
    )
    if selected is None or selected.provider.provider_id != route.get("provider_id"):
        raise ModelInvocationError("resource-aware route returned a model outside the supplied candidate set")
    binding = provider_adapters[selected.provider.provider_id]
    invocation_id = str(uuid.uuid4())
    payload = {
        "schema_version": 1,
        "model_id": selected.model_id,
        "task_type": task.task_type,
        "context_digest": normalized_request["context_digest"],
        "context_bundle": normalized_request["context_bundle"],
        "data_classification": task.data_classification,
        "contains_source_code": task.contains_source_code,
        "timeout_seconds": timeout_seconds,
        "max_output_bytes": max_output_bytes,
    }
    if max_input_tokens is not None and max_output_tokens is not None:
        payload["max_input_tokens"] = max_input_tokens
        payload["max_output_tokens"] = max_output_tokens

    try:
        response = binding.adapter.invoke(payload)
        normalized = _normalize_response(response, max_output_bytes=max_output_bytes)
        response_digest = hashlib.sha256(
            normalized["content"].encode("utf-8")
        ).hexdigest()
        audit = {
            "invocation_id": invocation_id,
            "provider_id": selected.provider.provider_id,
            "model_id": selected.model_id,
            "route": route["route"],
            "context_digest": normalized_request["context_digest"],
            "adapter_digest": binding.adapter_digest,
            "response_digest": response_digest,
            "finish_reason": normalized["finish_reason"],
            "usage": normalized["usage"],
            "approval_id": route.get("authorization", {}).get("approval_id"),
            "automatic_retry": False,
            "automatic_fallback": False,
        }
        _record_invocation_event(database_path, "ModelInvocationCompleted", audit)
        return {
            **route,
            "model_invoked": True,
            "network_request_performed": route["route"] == "remote",
            "invocation_id": invocation_id,
            "adapter_digest": binding.adapter_digest,
            "response": normalized,
            "response_digest": response_digest,
            "automatic_retry": False,
            "automatic_fallback": False,
        }
    except Exception as error:
        _record_invocation_event(database_path, "ModelInvocationFailed", {
            "invocation_id": invocation_id,
            "provider_id": selected.provider.provider_id,
            "model_id": selected.model_id,
            "route": route["route"],
            "context_digest": normalized_request["context_digest"],
            "adapter_digest": binding.adapter_digest,
            "approval_id": route.get("authorization", {}).get("approval_id"),
            "failure_type": type(error).__name__,
            "automatic_retry": False,
            "automatic_fallback": False,
        })
        raise


def _normalize_response(response: Any, *, max_output_bytes: int) -> dict[str, Any]:
    if not isinstance(response, dict) or set(response) != {"content", "finish_reason", "usage"}:
        raise ModelInvocationError("provider response must contain exactly content, finish_reason, and usage")
    content = response["content"]
    if not isinstance(content, str) or not content.strip():
        raise ModelInvocationError("provider content must be a non-empty string")
    encoded = content.encode("utf-8")
    if len(encoded) > max_output_bytes:
        raise ModelInvocationError("provider output exceeds the configured byte limit")
    finish_reason = response["finish_reason"]
    if not isinstance(finish_reason, str) or finish_reason not in _FINISH_REASONS:
        raise ModelInvocationError("provider finish_reason is unsupported; tool calls are not accepted")
    usage = response["usage"]
    if (
        not isinstance(usage, dict)
        or set(usage) != {"input_tokens", "output_tokens"}
        or any(type(usage[key]) is not int or usage[key] < 0 for key in usage)
    ):
        raise ModelInvocationError("provider usage must contain non-negative input_tokens and output_tokens")
    return {
        "content": content,
        "finish_reason": finish_reason,
        "usage": dict(usage),
    }


def _record_invocation_event(database_path: str | Path, event_type: str, payload: dict[str, Any]) -> None:
    with session(database_path) as connection:
        _append_event(
            connection,
            aggregate_type="ModelInvocation",
            aggregate_id=payload["invocation_id"],
            event_type=event_type,
            payload=payload,
            created_at=_now(),
        )
