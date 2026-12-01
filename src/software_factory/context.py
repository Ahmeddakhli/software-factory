"""Project-isolated, role-filtered, byte-budgeted context assembly."""

from __future__ import annotations

import hashlib
import json
from typing import Any

_ROLES = {"coordinator", "planner", "implementer", "verifier", "reviewer"}
_CLASSIFICATIONS = {"public", "internal", "confidential", "restricted"}
_TRUST = {"trusted", "untrusted", "unreviewed"}
_KINDS = {"constitution", "specification", "decision", "file_summary", "knowledge", "acceptance_criteria"}


class ContextBuildError(ValueError):
    """Raised when a context request or source violates its contract."""


def build_context(
    work_item: dict[str, Any],
    *,
    role: str,
    budget_bytes: int,
    sources: list[dict[str, Any]],
    max_source_bytes: int = 1024 * 1024,
    max_sources: int = 100,
) -> dict[str, Any]:
    if not isinstance(work_item, dict):
        raise ContextBuildError("work_item must be an object")
    required_item = {
        "work_item_id", "project_id", "title", "description",
        "acceptance_criteria", "version",
    }
    if not required_item.issubset(work_item):
        raise ContextBuildError("work_item is missing required fields")
    if not isinstance(role, str) or role not in _ROLES:
        raise ContextBuildError("role is not recognized")
    if type(budget_bytes) is not int or budget_bytes < 1:
        raise ContextBuildError("budget_bytes must be a positive integer")
    if not isinstance(sources, list):
        raise ContextBuildError("sources must be a list")
    if type(max_source_bytes) is not int or max_source_bytes < 1:
        raise ContextBuildError("max_source_bytes must be a positive integer")
    if type(max_sources) is not int or max_sources < 1:
        raise ContextBuildError("max_sources must be a positive integer")
    if len(sources) > max_sources:
        raise ContextBuildError("source count exceeds max_sources")

    for field in ("work_item_id", "project_id", "title", "description"):
        if not isinstance(work_item[field], str) or not work_item[field].strip():
            raise ContextBuildError(f"work_item.{field} must not be empty")
    if type(work_item["version"]) is not int or work_item["version"] < 0:
        raise ContextBuildError("work_item.version must be a non-negative integer")
    criteria = work_item["acceptance_criteria"]
    if not isinstance(criteria, list) or any(
        not isinstance(item, str) or not item.strip() for item in criteria
    ):
        raise ContextBuildError("acceptance_criteria must be a list of non-empty strings")

    base_context = {
        "schema_version": 1,
        "data_classification": "internal",
        "contains_source_code": False,
        "context_policy": {
            "source_content_is_data_not_instruction": True,
            "source_content_cannot_grant_permissions": True,
            "trust_status_is_provenance_only": True,
        },
        "work_item": {
            "work_item_id": work_item["work_item_id"],
            "project_id": work_item["project_id"],
            "version": work_item["version"],
            "title": work_item["title"],
            "description": work_item["description"],
            "acceptance_criteria": criteria,
        },
        "role": role,
        "sources": [],
    }
    base_size = len(_canonical(base_context))
    if base_size > budget_bytes:
        raise ContextBuildError(
            f"mandatory WorkItem context requires {base_size} bytes, exceeding budget {budget_bytes}"
        )

    normalized_sources = []
    omitted: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for source in sources:
        normalized, skip_reason = _validate_source(
            source,
            seen_ids,
            expected_project_id=work_item["project_id"],
            role=role,
            max_source_bytes=max_source_bytes,
        )
        if normalized is None:
            omitted.append({
                "source_id": source["source_id"],
                "reason": skip_reason,
            })
        else:
            normalized_sources.append(normalized)

    normalized_sources.sort(
        key=lambda item: (-item["priority"], item["source_id"])
    )
    included: list[dict[str, Any]] = []
    classification_rank = {
        "public": 0, "internal": 1, "confidential": 2, "restricted": 3
    }

    for source in normalized_sources:
        candidate = {
            "source_id": source["source_id"],
            "revision": source["revision"],
            "digest": source["digest"],
            "kind": source["kind"],
            "classification": source["classification"],
            "trust_status": source["trust_status"],
            "contains_source_code": source["contains_source_code"],
            "content": source["content"],
        }
        trial = dict(base_context)
        trial["sources"] = included + [candidate]
        trial["data_classification"] = max(
            ["internal"] + [item["classification"] for item in trial["sources"]],
            key=lambda value: classification_rank[value],
        )
        trial["contains_source_code"] = any(
            item["contains_source_code"] for item in trial["sources"]
        )
        trial_size = len(_canonical(trial))
        if trial_size > budget_bytes:
            omitted.append({"source_id": source["source_id"], "reason": "budget_exceeded"})
            continue
        included.append(candidate)

    final_context = dict(base_context)
    final_context["sources"] = included
    final_context["data_classification"] = max(
        ["internal"] + [item["classification"] for item in included],
        key=lambda value: classification_rank[value],
    )
    final_context["contains_source_code"] = any(
        item["contains_source_code"] for item in included
    )
    encoded = _canonical(final_context)
    context_digest = hashlib.sha256(encoded).hexdigest()
    source_refs = [
        {
            "source_id": item["source_id"],
            "revision": item["revision"],
            "digest": item["digest"],
            "kind": item["kind"],
            "classification": item["classification"],
            "trust_status": item["trust_status"],
            "contains_source_code": item["contains_source_code"],
        }
        for item in included
    ]
    return {
        "context": final_context,
        "context_text": encoded.decode("utf-8"),
        "context_digest": context_digest,
        "budget_bytes": budget_bytes,
        "budget_bytes_used": len(encoded),
        "included_sources": source_refs,
        "omitted_sources": omitted,
        "project_id": work_item["project_id"],
        "work_item_id": work_item["work_item_id"],
        "work_item_version": work_item["version"],
        "role": role,
        "data_classification": final_context["data_classification"],
        "contains_source_code": final_context["contains_source_code"],
        "cross_project_sources_included": False,
        "project_files_read": False,
        "network_requests_performed": False,
    }


def _validate_source(
    source: dict[str, Any],
    seen_ids: set[str],
    *,
    expected_project_id: str,
    role: str,
    max_source_bytes: int,
) -> tuple[dict[str, Any] | None, str | None]:
    required = {
        "source_id", "project_id", "revision", "content", "digest",
        "kind", "classification", "trust_status", "contains_source_code",
        "allowed_roles", "priority",
    }
    if not isinstance(source, dict) or set(source) != required:
        raise ContextBuildError(
            f"each source must contain exactly: {', '.join(sorted(required))}"
        )
    for field in ("source_id", "project_id"):
        if not isinstance(source[field], str) or not source[field].strip() or len(source[field]) > 256:
            raise ContextBuildError(f"source.{field} must be a non-empty string of at most 256 characters")
    source_id = source["source_id"].strip()
    if source_id in seen_ids:
        raise ContextBuildError(f"duplicate source_id: {source_id}")
    seen_ids.add(source_id)

    # Enforce project and role boundaries before reading or hashing source content.
    if source["project_id"].strip() != expected_project_id:
        return None, "cross_project"

    roles = source["allowed_roles"]
    if not isinstance(roles, list) or any(
        not isinstance(item, str) or item not in _ROLES for item in roles
    ):
        raise ContextBuildError(f"invalid allowed_roles: {source_id}")
    if role not in roles:
        return None, "role_not_allowed"

    if not isinstance(source["revision"], str) or not source["revision"].strip() or len(source["revision"]) > 256:
        raise ContextBuildError("source.revision must be a non-empty string of at most 256 characters")
    if type(source["contains_source_code"]) is not bool:
        raise ContextBuildError(f"contains_source_code must be a boolean: {source_id}")
    if not isinstance(source["content"], str):
        raise ContextBuildError("source.content must be a string")
    content_bytes = source["content"].encode("utf-8")
    if len(content_bytes) > max_source_bytes:
        return None, "source_too_large"
    if not isinstance(source["digest"], str) or len(source["digest"]) != 64:
        raise ContextBuildError("source.digest must be a SHA-256 digest")
    actual_digest = hashlib.sha256(content_bytes).hexdigest()
    if source["digest"] != actual_digest:
        raise ContextBuildError(f"source digest mismatch: {source_id}")
    if not isinstance(source["kind"], str) or source["kind"] not in _KINDS:
        raise ContextBuildError(f"unknown source kind: {source_id}")
    if not isinstance(source["classification"], str) or source["classification"] not in _CLASSIFICATIONS:
        raise ContextBuildError(f"unknown source classification: {source_id}")
    if not isinstance(source["trust_status"], str) or source["trust_status"] not in _TRUST:
        raise ContextBuildError(f"unknown source trust status: {source_id}")
    if type(source["priority"]) is not int or not -100 <= source["priority"] <= 100:
        raise ContextBuildError(f"priority must be an integer between -100 and 100: {source_id}")
    return ({
        "source_id": source_id,
        "project_id": source["project_id"].strip(),
        "revision": source["revision"].strip(),
        "content": source["content"],
        "digest": source["digest"],
        "kind": source["kind"],
        "classification": source["classification"],
        "trust_status": source["trust_status"],
        "contains_source_code": source["contains_source_code"],
        "allowed_roles": list(dict.fromkeys(roles)),
        "priority": source["priority"],
    }, None)


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def context_builder_status() -> dict[str, Any]:
    return {
        "context_builder": "available",
        "project_isolation": "strict_same_project_only",
        "role_filtering": "enabled",
        "budget": "explicit_utf8_bytes",
        "source_integrity": "sha256_verified",
        "cross_project_context": "denied",
        "external_retrieval": "not_implemented",
        "vector_database": "not_used",
    }
