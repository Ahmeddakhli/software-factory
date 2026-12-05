"""Model provider routing and per-attempt remote egress authorization.

This module selects a route only. It never invokes a model or opens a network connection.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

from software_factory import service

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_CLASSIFICATIONS = {"public", "internal", "confidential", "restricted"}


class ModelInvocationDisabled(RuntimeError):
    """Raised because provider invocation is not implemented in this milestone."""


@dataclass(frozen=True)
class ModelProviderDescriptor:
    provider_id: str
    is_local: bool
    available: bool
    terms_version: str | None = None
    accepted_terms_version: str | None = None
    eligible_classifications: tuple[str, ...] = ()
    supports_source_code: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.provider_id, str) or not self.provider_id.strip():
            raise ValueError("provider_id must not be empty")
        if type(self.is_local) is not bool or type(self.available) is not bool:
            raise ValueError("is_local and available must be booleans")
        if type(self.supports_source_code) is not bool:
            raise ValueError("supports_source_code must be a boolean")
        if isinstance(self.eligible_classifications, list):
            object.__setattr__(self, "eligible_classifications", tuple(self.eligible_classifications))
        if not isinstance(self.eligible_classifications, tuple) or any(
            not isinstance(item, str) or item not in _CLASSIFICATIONS
            for item in self.eligible_classifications
        ):
            raise ValueError("eligible_classifications contains an unknown classification")
        if self.is_local and (
            self.terms_version is not None or self.accepted_terms_version is not None
        ):
            raise ValueError("local providers do not use remote terms versions")


class ModelProviderAdapter(Protocol):
    descriptor: ModelProviderDescriptor

    def invoke(self, request: dict[str, Any]) -> dict[str, Any]: ...


class UnconfiguredModelProvider:
    """Descriptor-only adapter; invocation is intentionally not implemented."""

    def __init__(self, descriptor: ModelProviderDescriptor):
        self.descriptor = descriptor

    def invoke(self, request: dict[str, Any]) -> dict[str, Any]:
        raise ModelInvocationDisabled(
            "Model invocation is disabled; routing and approval metadata only."
        )


class ModelEgressBroker:
    """Consumes one exact, expiring model.remote approval before authorizing egress."""

    def authorize_remote(
        self,
        database_path: str,
        *,
        request: dict[str, Any],
        provider: ModelProviderDescriptor,
        approval_id: str,
        model_id: str | None = None,
        limits: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        normalized = _validate_request(request)
        if provider.is_local:
            raise ValueError("remote egress broker cannot authorize a local provider")
        if not provider.available:
            raise ValueError("remote provider is unavailable")
        if not provider.terms_version or provider.accepted_terms_version != provider.terms_version:
            raise ValueError("provider terms are not accepted at the current terms version")
        if normalized["data_classification"] not in provider.eligible_classifications:
            raise ValueError("provider is not eligible for this data classification")
        if normalized["contains_source_code"] and not provider.supports_source_code:
            raise ValueError("provider terms do not permit source-code processing")
        if normalized["estimated_cost_microusd"] > normalized["cost_cap_microusd"]:
            raise ValueError("estimated model cost exceeds the approved cost cap")
        scope = {
            "project_id": normalized["project_id"],
            "work_item_id": normalized["work_item_id"],
            "attempt_id": normalized["attempt_id"],
            "worker_id": normalized["worker_id"],
            "provider_id": provider.provider_id,
            "terms_version": provider.terms_version,
            "data_classification": normalized["data_classification"],
            "contains_source_code": str(normalized["contains_source_code"]).lower(),
            "cost_cap_microusd": str(normalized["cost_cap_microusd"]),
            "estimated_cost_microusd": str(normalized["estimated_cost_microusd"]),
        }
        if model_id is not None:
            scope["model_id"] = model_id  # exact model is part of the approval scope
        scope.update(_limit_scope(limits))  # explicit token caps are mandatory for remote egress
        consumed = service.consume_approval(
            database_path,
            approval_id=approval_id,
            action="model.remote",
            subject_digest=normalized["context_digest"],
            scope=scope,
        )
        if not consumed["consumed"]:
            raise ValueError("remote model approval expired before consumption")
        return {
            "authorized": True,
            "approval_id": approval_id,
            "provider_id": provider.provider_id,
            "context_digest": normalized["context_digest"],
            "terms_version": provider.terms_version,
            "cost_cap_microusd": normalized["cost_cap_microusd"],
            "approval_status": consumed["status"],
            "network_request_performed": False,
            "model_invoked": False,
        }


_PRICING_SCOPE_KEYS = ("pricing_policy_version", "pricing_policy_sha256", "worst_case_cost_microusd", "pricing_tier")


def _limit_scope(limits: Any) -> dict[str, str]:
    """Validate mandatory token caps (and optional pricing binding) and render them as approval scope."""
    if (
        not isinstance(limits, dict)
        or any(type(limits.get(key)) is not int or not 1 <= limits[key] <= 2_000_000
               for key in ("max_input_tokens", "max_output_tokens"))
        or not set(limits) <= {"max_input_tokens", "max_output_tokens", *_PRICING_SCOPE_KEYS}
    ):
        raise ValueError("remote egress requires explicit max_input_tokens and max_output_tokens")
    scope = {key: str(limits[key]) for key in ("max_input_tokens", "max_output_tokens")}
    for key in _PRICING_SCOPE_KEYS:
        if key in limits:
            scope[key] = str(limits[key])
    return scope


def route(
    request: dict[str, Any],
    *,
    local_provider: ModelProviderDescriptor | None,
    remote_provider: ModelProviderDescriptor | None = None,
    broker: ModelEgressBroker | None = None,
    database_path: str | None = None,
    remote_approval_id: str | None = None,
    model_id: str | None = None,
    limits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Choose local-first; remote requires provider eligibility and one-time approval."""
    normalized = _validate_request(request)
    if local_provider is not None and local_provider.is_local and local_provider.available:
        return {
            "decision": "allow",
            "route": "local",
            "provider_id": local_provider.provider_id,
            "reason_code": "local_first",
            "reason": "An available local provider is preferred; no remote egress is needed.",
            "context_digest": normalized["context_digest"],
            "approval_consumed": False,
            "network_request_performed": False,
            "model_invoked": False,
        }

    if remote_provider is None:
        return _denied("no_eligible_provider", "No available local or configured remote provider.")
    if broker is None or database_path is None or not remote_approval_id:
        return _denied(
            "remote_approval_required",
            "Remote routing requires the Model Egress Broker and an exact per-attempt approval.",
        )
    try:
        authorization = broker.authorize_remote(
            database_path,
            request=normalized,
            provider=remote_provider,
            approval_id=remote_approval_id,
            **({"model_id": model_id} if model_id is not None else {}),
            limits=limits,
        )
    except ValueError as error:
        return _denied("remote_egress_denied", str(error))

    return {
        "decision": "allow",
        "route": "remote",
        "provider_id": remote_provider.provider_id,
        "reason_code": "explicit_remote_approval_consumed",
        "reason": "Remote route is permitted for this exact context, provider, terms version, and cost cap.",
        "context_digest": normalized["context_digest"],
        "approval_consumed": True,
        "authorization": authorization,
        "network_request_performed": False,
        "model_invoked": False,
    }


def validate_model_request(request: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a context-bound model request for local or remote use."""
    return _validate_request(request)


def _validate_request(request: dict[str, Any]) -> dict[str, Any]:
    required = {
        "project_id", "work_item_id", "attempt_id", "worker_id", "context_digest",
        "context_bundle", "data_classification", "contains_source_code", "estimated_cost_microusd",
        "cost_cap_microusd",
    }
    if not isinstance(request, dict) or set(request) != required:
        raise ValueError(f"model request must contain exactly: {', '.join(sorted(required))}")
    normalized = dict(request)
    for field in ("project_id", "work_item_id", "attempt_id", "worker_id"):
        value = normalized[field]
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 256:
            raise ValueError(f"{field} must be a non-empty string of at most 256 characters")
        normalized[field] = value.strip()
    if not isinstance(normalized["context_digest"], str) or not _DIGEST.fullmatch(normalized["context_digest"]):
        raise ValueError("context_digest must be a lowercase SHA-256 digest")
    context_bundle = normalized["context_bundle"]
    if not isinstance(context_bundle, dict):
        raise ValueError("context_bundle must be an object from the Context Builder")
    encoded_context = json.dumps(
        context_bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if hashlib.sha256(encoded_context).hexdigest() != normalized["context_digest"]:
        raise ValueError("context_bundle digest mismatch")
    if context_bundle.get("schema_version") != 1 or not isinstance(context_bundle.get("sources"), list):
        raise ValueError("context_bundle schema is not supported")
    expected_context_policy = {
        "source_content_is_data_not_instruction": True,
        "source_content_cannot_grant_permissions": True,
        "trust_status_is_provenance_only": True,
    }
    if context_bundle.get("context_policy") != expected_context_policy:
        raise ValueError("context_bundle does not contain the required source-data policy")
    work_item = context_bundle.get("work_item")
    if (
        not isinstance(work_item, dict)
        or work_item.get("project_id") != normalized["project_id"]
        or work_item.get("work_item_id") != normalized["work_item_id"]
    ):
        raise ValueError("context_bundle project or WorkItem does not match request scope")
    bundle_classification = context_bundle.get("data_classification")
    if (
        not isinstance(bundle_classification, str)
        or bundle_classification not in _CLASSIFICATIONS
        or normalized["data_classification"] != bundle_classification
    ):
        raise ValueError("data_classification does not match the verified context bundle")
    bundle_source_code = context_bundle.get("contains_source_code")
    if (
        type(bundle_source_code) is not bool
        or normalized["contains_source_code"] != bundle_source_code
    ):
        raise ValueError("contains_source_code does not match the verified context bundle")
    for field in ("estimated_cost_microusd", "cost_cap_microusd"):
        value = normalized[field]
        if type(value) is not int or value < 0:
            raise ValueError(f"{field} must be a non-negative integer")
    if normalized["cost_cap_microusd"] == 0:
        raise ValueError("cost_cap_microusd must be greater than zero")
    return normalized


def _denied(reason_code: str, reason: str) -> dict[str, Any]:
    return {
        "decision": "deny",
        "route": "none",
        "provider_id": None,
        "reason_code": reason_code,
        "reason": reason,
        "approval_consumed": False,
        "network_request_performed": False,
        "model_invoked": False,
    }


def model_route_status() -> dict[str, Any]:
    return {
        "routing": "local_first",
        "remote_default": "deny",
        "remote_approval": "per_attempt_exact_scope",
        "provider_invocation": "disabled",
        "automatic_source_code_egress": False,
        "network_requests_performed": False,
    }
