import hashlib
import json

import pytest

from software_factory.workforce_context import (
    WorkforceContextError,
    build_workforce_context,
    context_role_for_workforce,
    workforce_context_status,
)


WORK_ITEM = {
    "work_item_id": "work-123",
    "project_id": "pilot",
    "title": "Improve booking validation",
    "description": "Reject invalid booking input.",
    "acceptance_criteria": ["Invalid input is rejected"],
    "version": 3,
}


@pytest.mark.parametrize(
    ("workforce_role", "context_role"),
    [
        ("product_analyst", "planner"),
        ("architect", "planner"),
        ("developer", "implementer"),
        ("docs_writer", "implementer"),
        ("qa_engineer", "verifier"),
        ("security_reviewer", "reviewer"),
        ("code_reviewer", "reviewer"),
    ],
)
def test_workforce_roles_map_to_existing_context_roles(workforce_role, context_role):
    assert context_role_for_workforce(workforce_role) == context_role


def test_workforce_context_binds_role_into_context_digest():
    result = build_workforce_context(
        WORK_ITEM,
        workforce_role="security_reviewer",
        budget_bytes=4096,
        sources=[],
    )

    assert result["role"] == "reviewer"
    assert result["context_role"] == "reviewer"
    assert result["workforce_role"] == "security_reviewer"
    assert result["context"]["workforce_role"] == "security_reviewer"
    canonical = json.dumps(
        result["context"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    assert result["context_digest"] == hashlib.sha256(canonical).hexdigest()
    assert result["cross_project_sources_included"] is False
    assert result["network_requests_performed"] is False


def test_workforce_role_binding_is_included_in_byte_budget():
    with pytest.raises(WorkforceContextError, match="exceeding budget"):
        build_workforce_context(
            WORK_ITEM,
            workforce_role="product_analyst",
            budget_bytes=1,
            sources=[],
        )


def test_unknown_workforce_role_fails_closed():
    with pytest.raises(WorkforceContextError, match="unknown Workforce role"):
        build_workforce_context(
            WORK_ITEM,
            workforce_role="root_admin",
            budget_bytes=4096,
            sources=[],
        )


def test_context_status_reports_existing_context_builder_as_authority():
    status = workforce_context_status()

    assert status["project_isolation"] == "delegated_to_existing_context_builder"
    assert status["network_requests_performed"] is False
