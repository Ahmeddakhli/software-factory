import hashlib
import json

import pytest

from software_factory.context import (
    ContextBuildError,
    build_context,
    context_builder_status,
)
from software_factory.cli import main
from software_factory import service


def work_item(**overrides):
    item = {
        "work_item_id": "work-001",
        "project_id": "transitx",
        "title": "TransitX route search",
        "description": "Show routes between two cities.",
        "acceptance_criteria": ["A route can be selected"],
        "version": 4,
    }
    item.update(overrides)
    return item


def source(source_id, content="source text", **overrides):
    item = {
        "source_id": source_id,
        "project_id": "transitx",
        "revision": "rev-1",
        "content": content,
        "digest": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "kind": "specification",
        "classification": "internal",
        "trust_status": "trusted",
        "contains_source_code": False,
        "allowed_roles": ["implementer", "reviewer"],
        "priority": 0,
    }
    item.update(overrides)
    return item


def test_context_builder_filters_cross_project_and_role_before_content_validation():
    cross_project = source(
        "other-project",
        content="must not be hashed or included",
        project_id="another-tenant",
        digest="not-a-real-digest",
    )
    role_hidden = source(
        "review-only",
        content="must not be hashed for implementer",
        allowed_roles=["reviewer"],
        digest="also-not-a-real-digest",
    )

    result = build_context(
        work_item(),
        role="implementer",
        budget_bytes=10000,
        sources=[cross_project, role_hidden],
    )

    assert result["included_sources"] == []
    assert result["omitted_sources"] == [
        {"source_id": "other-project", "reason": "cross_project"},
        {"source_id": "review-only", "reason": "role_not_allowed"},
    ]
    assert result["cross_project_sources_included"] is False


def test_context_builder_binds_source_digests_and_is_deterministic():
    sources = [
        source("spec-1", "route search specification", priority=10),
        source("decision-1", "use read replicas", kind="decision", priority=5),
    ]
    first = build_context(work_item(), role="implementer", budget_bytes=10000, sources=sources)
    second = build_context(work_item(), role="implementer", budget_bytes=10000, sources=list(reversed(sources)))

    assert first["context_digest"] == second["context_digest"]
    assert first["context_text"] == second["context_text"]
    assert [item["source_id"] for item in first["included_sources"]] == ["spec-1", "decision-1"]
    assert first["budget_bytes_used"] <= first["budget_bytes"]


def test_context_builder_derives_classification_and_source_code_flag():
    result = build_context(
        work_item(),
        role="implementer",
        budget_bytes=10000,
        sources=[
            source(
                "source-code-summary",
                "def find_routes(): pass",
                kind="file_summary",
                classification="confidential",
                contains_source_code=True,
            )
        ],
    )

    assert result["data_classification"] == "confidential"
    assert result["contains_source_code"] is True
    assert result["context"]["data_classification"] == "confidential"
    assert result["context"]["contains_source_code"] is True


def test_context_builder_omits_source_that_exceeds_source_limit_or_budget():
    result = build_context(
        work_item(),
        role="implementer",
        budget_bytes=10000,
        max_source_bytes=10,
        sources=[source("large", "x" * 50)],
    )
    assert result["omitted_sources"] == [
        {"source_id": "large", "reason": "source_too_large"}
    ]

    base = build_context(work_item(), role="implementer", budget_bytes=10000, sources=[])
    constrained = build_context(
        work_item(),
        role="implementer",
        budget_bytes=base["budget_bytes_used"] + 10,
        sources=[source("too-large-for-context", "a" * 100)],
    )
    assert constrained["included_sources"] == []
    assert constrained["omitted_sources"][0]["reason"] == "budget_exceeded"


def test_context_builder_rejects_bad_digest_duplicate_ids_and_bad_roles():
    with pytest.raises(ContextBuildError, match="digest mismatch"):
        build_context(
            work_item(),
            role="implementer",
            budget_bytes=10000,
            sources=[source("bad-digest", "actual", digest="0" * 64)],
        )
    with pytest.raises(ContextBuildError, match="duplicate source_id"):
        build_context(
            work_item(),
            role="implementer",
            budget_bytes=10000,
            sources=[source("same"), source("same")],
        )
    with pytest.raises(ContextBuildError, match="invalid allowed_roles"):
        build_context(
            work_item(),
            role="implementer",
            budget_bytes=10000,
            sources=[source("bad-role", allowed_roles=["admin"])],
        )


def test_context_builder_enforces_mandatory_budget_and_source_count():
    with pytest.raises(ContextBuildError, match="mandatory WorkItem context"):
        build_context(work_item(), role="implementer", budget_bytes=10, sources=[])
    with pytest.raises(ContextBuildError, match="source count"):
        build_context(
            work_item(),
            role="implementer",
            budget_bytes=10000,
            sources=[source("one"), source("two")],
            max_sources=1,
        )


def test_context_builder_status_reports_no_vector_database_or_external_retrieval():
    status = context_builder_status()
    assert status["project_isolation"] == "strict_same_project_only"
    assert status["role_filtering"] == "enabled"
    assert status["vector_database"] == "not_used"
    assert status["external_retrieval"] == "not_implemented"


def test_context_builder_cli_uses_persisted_work_item_and_sources_file(tmp_path, capsys):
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
        title="TransitX context CLI",
        description="Build project context from scoped sources",
        acceptance_criteria=["The context is isolated"],
    )
    source_file = tmp_path / "sources.json"
    source_file.write_text(
        json.dumps([source("project-spec", "Tenant-specific spec")]),
        encoding="utf-8",
    )

    assert main([
        "--db", str(database), "context", "build",
        "--work-item", item["work_item_id"],
        "--role", "implementer",
        "--budget-bytes", "10000",
        "--sources-file", str(source_file),
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["work_item_id"] == item["work_item_id"]
    assert result["included_sources"][0]["source_id"] == "project-spec"

    assert main(["context", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["cross_project_context"] == "denied"



def test_context_budget_includes_derived_classification_and_source_code_metadata():
    source_item = source(
        "sensitive-code",
        "def authenticate(): pass",
        classification="restricted",
        contains_source_code=True,
    )
    full = build_context(
        work_item(), role="implementer", budget_bytes=10000, sources=[source_item]
    )
    constrained = build_context(
        work_item(),
        role="implementer",
        budget_bytes=full["budget_bytes_used"] - 1,
        sources=[source_item],
    )
    assert constrained["included_sources"] == []
    assert constrained["data_classification"] == "internal"
    assert constrained["contains_source_code"] is False
    assert constrained["omitted_sources"][0]["reason"] == "budget_exceeded"
