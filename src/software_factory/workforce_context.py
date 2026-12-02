"""Workforce role mapping into the existing project-isolated Context Builder."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from software_factory.context import ContextBuildError, build_context


_WORKFORCE_TO_CONTEXT_ROLE = {
    "product_analyst": "planner",
    "architect": "planner",
    "developer": "implementer",
    "docs_writer": "implementer",
    "qa_engineer": "verifier",
    "security_reviewer": "reviewer",
    "code_reviewer": "reviewer",
}


class WorkforceContextError(ValueError):
    """Raised when a Workforce role cannot receive a bounded Factory context."""


def context_role_for_workforce(workforce_role: str) -> str:
    if not isinstance(workforce_role, str) or workforce_role not in _WORKFORCE_TO_CONTEXT_ROLE:
        raise WorkforceContextError(f"unknown Workforce role: {workforce_role!r}")
    return _WORKFORCE_TO_CONTEXT_ROLE[workforce_role]


def build_workforce_context(
    work_item: dict[str, Any],
    *,
    workforce_role: str,
    budget_bytes: int,
    sources: list[dict[str, Any]],
    max_source_bytes: int = 1024 * 1024,
    max_sources: int = 100,
) -> dict[str, Any]:
    """Build role-filtered project context and bind the Workforce role into its digest."""
    context_role = context_role_for_workforce(workforce_role)
    try:
        result = build_context(
            work_item,
            role=context_role,
            budget_bytes=budget_bytes,
            sources=sources,
            max_source_bytes=max_source_bytes,
            max_sources=max_sources,
        )
    except ContextBuildError as error:
        raise WorkforceContextError(str(error)) from error
    context = dict(result["context"])
    context["workforce_role"] = workforce_role
    encoded = json.dumps(
        context, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(encoded) > budget_bytes:
        raise WorkforceContextError(
            f"Workforce role binding requires {len(encoded)} bytes, exceeding budget {budget_bytes}"
        )
    digest = hashlib.sha256(encoded).hexdigest()
    return {
        **result,
        "context": context,
        "context_text": encoded.decode("utf-8"),
        "context_digest": digest,
        "budget_bytes_used": len(encoded),
        "workforce_role": workforce_role,
        "context_role": context_role,
    }


def workforce_context_status() -> dict[str, Any]:
    return {
        "role_mapping": dict(sorted(_WORKFORCE_TO_CONTEXT_ROLE.items())),
        "project_isolation": "delegated_to_existing_context_builder",
        "role_filtering": "mapped_to_existing_factory_roles",
        "context_digest": "binds_workforce_role_and_context",
        "network_requests_performed": False,
        "project_files_read": False,
    }
