"""Control-plane orchestration for one approved Gemini demo patch.

This module connects Context Builder, Resource-Aware Inference, Model Egress
Broker, Gemini adapter, and immutable patch staging. Worker dispatch is a
separate subsequent step; this module never executes generated code.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from software_factory import service
from software_factory.artifacts import ArtifactStore
from software_factory.context import build_context
from software_factory.gemini_patch import stage_demo_patch
from software_factory.inference import (
    HostResources,
    ModelCandidate,
    TaskRequirements,
    resource_aware_route,
)
from software_factory.models import ModelEgressBroker, ModelProviderDescriptor

DEMO_PROJECT_ID = "gemini-demo"
DEMO_SOURCE_ID = "gemini-demo-app-source"
DEMO_MODEL_ID = "gemini-3.5-flash-lite"
DEMO_EGRESS_LIMITS = {"max_input_tokens": 32_000, "max_output_tokens": 4_096}
EXPERIMENT_QUALIFICATION_DIGEST = hashlib.sha256(
    b"software-factory-experiment-only:google-gemini:gemini-3.5-flash-lite:v1"
).hexdigest()


class GeminiExperimentError(RuntimeError):
    """Raised when the bounded Gemini experiment cannot proceed."""


def build_demo_context(
    work_item: dict[str, Any],
    *,
    source_content: str,
) -> dict[str, Any]:
    """Build context from exactly the demo WorkItem and one toy source file."""
    if not isinstance(work_item, dict) or work_item.get("project_id") != DEMO_PROJECT_ID:
        raise GeminiExperimentError("Gemini experiment accepts only the gemini-demo project")
    if not isinstance(source_content, str) or not source_content.strip():
        raise GeminiExperimentError("demo source content must be non-empty text")
    source_bytes = source_content.encode("utf-8")
    if len(source_bytes) > 32 * 1024:
        raise GeminiExperimentError("demo source exceeds the 32 KiB context limit")
    source = {
        "source_id": DEMO_SOURCE_ID,
        "project_id": DEMO_PROJECT_ID,
        "revision": "working-tree-demo",
        "content": source_content,
        "digest": hashlib.sha256(source_bytes).hexdigest(),
        "kind": "file_summary",
        "classification": "internal",
        "trust_status": "unreviewed",
        "contains_source_code": True,
        "allowed_roles": ["implementer"],
        "priority": 100,
    }
    result = build_context(
        work_item,
        role="implementer",
        budget_bytes=64 * 1024,
        sources=[source],
        max_source_bytes=32 * 1024,
        max_sources=1,
    )
    if (
        result["omitted_sources"]
        or result["included_sources"] != [{
            "source_id": DEMO_SOURCE_ID,
            "revision": "working-tree-demo",
            "digest": source["digest"],
            "kind": "file_summary",
            "classification": "internal",
            "trust_status": "unreviewed",
            "contains_source_code": True,
        }]
        or not result["contains_source_code"]
    ):
        raise GeminiExperimentError("the exact demo source was not included in model context")
    return result


def request_gemini_model_approval(
    database_path: str,
    *,
    context_result: dict[str, Any],
    provider: ModelProviderDescriptor,
    attempt_id: str,
    worker_id: str,
    estimated_cost_microusd: int,
    cost_cap_microusd: int,
) -> dict[str, Any]:
    """Create a pending, exact-scope approval; this function does not invoke Gemini."""
    context = _validated_context(context_result)
    if provider.provider_id != "google-gemini" or provider.is_local:
        raise GeminiExperimentError("approval must target the remote google-gemini provider")
    if (
        not provider.terms_version
        or provider.accepted_terms_version != provider.terms_version
        or not provider.supports_source_code
        or context["data_classification"] not in provider.eligible_classifications
    ):
        raise GeminiExperimentError("Gemini provider terms do not permit this source-code context")
    if (
        type(estimated_cost_microusd) is not int
        or type(cost_cap_microusd) is not int
        or estimated_cost_microusd < 0
        or cost_cap_microusd < 1
        or estimated_cost_microusd > cost_cap_microusd
    ):
        raise GeminiExperimentError("a non-zero cost cap and in-cap cost estimate are required")
    if not isinstance(attempt_id, str) or not attempt_id.strip():
        raise GeminiExperimentError("attempt_id is required")
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise GeminiExperimentError("worker_id is required")

    scope = {
        "project_id": DEMO_PROJECT_ID,
        "work_item_id": context["work_item"]["work_item_id"],
        "attempt_id": attempt_id,
        "worker_id": worker_id,
        "provider_id": provider.provider_id,
        "terms_version": provider.terms_version,
        "data_classification": context["data_classification"],
        "contains_source_code": "true",
        "cost_cap_microusd": str(cost_cap_microusd),
        "estimated_cost_microusd": str(estimated_cost_microusd),
        "model_id": DEMO_MODEL_ID,
        **{key: str(value) for key, value in DEMO_EGRESS_LIMITS.items()},
    }
    return service.request_approval(
        database_path,
        work_item_id=context["work_item"]["work_item_id"],
        action="model.remote",
        subject_digest=context_result["context_digest"],
        scope=scope,
        ttl_seconds=3600,
    )


def invoke_approved_gemini_and_stage_patch(
    database_path: str,
    *,
    context_result: dict[str, Any],
    provider: ModelProviderDescriptor,
    adapter: Any,
    artifact_store: ArtifactStore,
    host: HostResources,
    task: str,
    attempt_id: str,
    worker_id: str,
    approval_id: str,
    estimated_cost_microusd: int,
    cost_cap_microusd: int,
) -> dict[str, Any]:
    """Consume exact approval, invoke Gemini once, and stage a review artifact."""
    context = _validated_context(context_result)
    if not isinstance(task, str) or not task.strip() or len(task) > 2000:
        raise GeminiExperimentError("task must contain 1-2000 characters")
    if not callable(getattr(adapter, "invoke", None)) or getattr(adapter, "descriptor", None) != provider:
        raise GeminiExperimentError("Gemini adapter and provider descriptor do not match")
    if (
        type(estimated_cost_microusd) is not int
        or type(cost_cap_microusd) is not int
        or estimated_cost_microusd < 0
        or cost_cap_microusd < 1
        or estimated_cost_microusd > cost_cap_microusd
    ):
        raise GeminiExperimentError("model cost estimate is missing or exceeds the explicit cap")

    bundle = context_result["context"]
    context_tokens = max(1, (context_result["budget_bytes_used"] + 3) // 4)
    task_requirements = TaskRequirements(
        task_type="implementation",
        minimum_quality=0.75,
        context_tokens=context_tokens,
        data_classification=context["data_classification"],
        contains_source_code=True,
        maximum_latency_ms=60_000,
        cost_cap_microusd=cost_cap_microusd,
    )
    candidate = ModelCandidate(
        model_id=DEMO_MODEL_ID,
        provider=provider,
        qualification_digest=EXPERIMENT_QUALIFICATION_DIGEST,
        host_fingerprint=None,
        supported_task_types=("implementation",),
        quality_score=0.85,
        max_context_tokens=32_000,
        min_cpu_cores=1,
        min_ram_mb=1,
        min_vram_mb=0,
        required_accelerator=None,
        estimated_latency_ms=30_000,
        eligible_classifications=("public", "internal"),
        supports_source_code=True,
        estimated_cost_microusd=estimated_cost_microusd,
    )
    egress_request = {
        "project_id": DEMO_PROJECT_ID,
        "work_item_id": context["work_item"]["work_item_id"],
        "attempt_id": attempt_id,
        "worker_id": worker_id,
        "context_digest": context_result["context_digest"],
        "context_bundle": bundle,
        "data_classification": context["data_classification"],
        "contains_source_code": True,
        "estimated_cost_microusd": estimated_cost_microusd,
        "cost_cap_microusd": cost_cap_microusd,
    }

    def experiment_allowlist(record: dict[str, Any]) -> bool:
        return (
            record.get("provider_id") == "google-gemini"
            and record.get("model_id") == DEMO_MODEL_ID
            and record.get("qualification_digest") == EXPERIMENT_QUALIFICATION_DIGEST
        )

    route = resource_aware_route(
        host,
        task_requirements,
        [candidate],
        qualification_verifier=experiment_allowlist,
        egress_request=egress_request,
        broker=ModelEgressBroker(),
        database_path=database_path,
        remote_approval_id=approval_id,
        egress_limits=dict(DEMO_EGRESS_LIMITS),
    )
    if route.get("decision") != "allow" or route.get("route") != "remote":
        raise GeminiExperimentError(
            f"Resource-Aware Inference denied Gemini invocation: {route.get('reason_code', 'unknown')}"
        )

    source = bundle["sources"][0]["content"]
    work_item = bundle["work_item"]
    full_task = (
        f"WorkItem: {work_item['title']}\n"
        f"Description: {work_item['description']}\n"
        f"Acceptance criteria: {'; '.join(work_item['acceptance_criteria'])}\n"
        f"Requested change: {task}"
    )
    model_result = adapter.invoke({
        "authorization": route["authorization"],
        "context_digest": context_result["context_digest"],
        "task": full_task,
        "source": source,
    })
    if not isinstance(model_result, dict) or not isinstance(model_result.get("content"), str):
        raise GeminiExperimentError("Gemini adapter returned an invalid result")
    staged = stage_demo_patch(
        artifact_store,
        original=source.encode("utf-8"),
        replacement=model_result["content"],
    )
    return {
        "decision": "patch_staged",
        "runtime": "not_executed",
        "route": {
            "provider_id": route["provider_id"],
            "model_id": route["model_id"],
            "qualification_digest": route["qualification_digest"],
            "approval_consumed": route["approval_consumed"],
            "context_digest": route["context_digest"],
        },
        "model": {
            "provider_id": model_result.get("provider_id", provider.provider_id),
            "model_id": model_result.get("model_id", DEMO_MODEL_ID),
            "usage": model_result.get("usage", {}),
            "approval_id": model_result.get("approval_id", approval_id),
        },
        "patch": staged,
    }


def _validated_context(context_result: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(context_result, dict) or not {
        "context", "context_digest", "work_item_id", "project_id",
        "data_classification", "contains_source_code",
    }.issubset(context_result):
        raise GeminiExperimentError("a complete Context Builder result is required")
    context = context_result["context"]
    if not isinstance(context, dict):
        raise GeminiExperimentError("context is outside the fixed demo project/source boundary")
    work_item = context.get("work_item")
    sources = context.get("sources")
    if (
        context_result["project_id"] != DEMO_PROJECT_ID
        or context.get("schema_version") != 1
        or context.get("contains_source_code") is not True
        or context.get("data_classification") != "internal"
        or context_result["contains_source_code"] is not True
        or context_result["data_classification"] != "internal"
        or not isinstance(work_item, dict)
        or context_result["work_item_id"] != work_item.get("work_item_id")
        or work_item.get("project_id") != DEMO_PROJECT_ID
        or not isinstance(sources, list)
        or len(sources) != 1
        or not isinstance(sources[0], dict)
        or sources[0].get("source_id") != DEMO_SOURCE_ID
        or sources[0].get("project_id", DEMO_PROJECT_ID) != DEMO_PROJECT_ID
        or sources[0].get("contains_source_code") is not True
        or sources[0].get("classification") != "internal"
        or not isinstance(sources[0].get("content"), str)
        or not isinstance(sources[0].get("digest"), str)
        or hashlib.sha256(sources[0]["content"].encode("utf-8")).hexdigest() != sources[0]["digest"]
        or not isinstance(context_result.get("context_digest"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", context_result["context_digest"])
        or hashlib.sha256(json.dumps(
            context, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest() != context_result["context_digest"]
        or type(context_result.get("budget_bytes_used")) is not int
        or context_result["budget_bytes_used"] < 1
    ):
        raise GeminiExperimentError("context is outside the fixed demo project/source boundary")
    return context
