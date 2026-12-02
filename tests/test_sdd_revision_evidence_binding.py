from __future__ import annotations

import copy
import sqlite3

import pytest

from software_factory import service
from software_factory.db import connect
from test_sdd_verification_evidence import (
    analysis_report,
    evidence,
    specification,
    task_dag,
    technical_plan,
)
from software_factory.sdd_revision_registry import (
    SDDRevisionError,
    get_sdd_revision,
    list_sdd_revisions,
    register_sdd_revision,
    verify_sdd_revision_chain,
)
from test_sdd_revision_reviewer_identity import _identity


def _setup(database):
    service.initialize(database)
    service.register_project(
        database, project_id="demo", name="Evidence demo",
        repository="owner/evidence-demo",
    )
    item = service.create_work_item(
        database, project_id="demo", title="Evidence target",
        description="Bind verification evidence to an exact specification revision.",
        acceptance_criteria=["Evidence names the exact specification artifact."],
    )
    return item


def _register_inputs(database, item, tmp_path):
    spec = specification()
    spec["work_item_id"] = item["work_item_id"]
    author_gate, author_assertion = _identity(
        tmp_path, name="spec-author", subject="author-1", role="product_owner",
    )
    spec_revision = register_sdd_revision(
        database, spec, actor_id="author-1", actor_role="product_owner",
        principal_attestation=author_assertion, principal_gate=author_gate,
    )

    plan = technical_plan()
    plan["work_item_id"] = item["work_item_id"]
    plan_revision = register_sdd_revision(
        database, plan, actor_id="planner-1", actor_role="planner",
        specification=spec,
    )
    dag = task_dag()
    dag["work_item_id"] = item["work_item_id"]
    report = analysis_report()
    report["work_item_id"] = item["work_item_id"]
    report_revision = register_sdd_revision(
        database, report, actor_id="analyst-1", actor_role="analyst",
        specification=spec, technical_plan=plan, task_dag=dag,
    )
    item_evidence = evidence()
    item_evidence["work_item_id"] = item["work_item_id"]
    return {
        "spec": spec, "spec_revision": spec_revision,
        "plan": plan, "plan_revision": plan_revision,
        "dag": dag,
        "report": report, "report_revision": report_revision,
        "evidence": item_evidence,
        "author_gate": author_gate, "author_assertion": author_assertion,
    }


def _register_evidence(database, inputs, *, tmp_path, evidence_for_revision_id=None, artifact=None, name="evidence-author"):
    author_gate, author_assertion = _identity(
        tmp_path, name=name, subject="author-1", role="product_owner",
    )
    return register_sdd_revision(
        database,
        artifact if artifact is not None else inputs["evidence"],
        actor_id="author-1",
        actor_role="product_owner",
        specification=inputs["spec"],
        technical_plan=inputs["plan"],
        task_dag=inputs["dag"],
        analysis_report=inputs["report"],
        principal_attestation=author_assertion,
        principal_gate=author_gate,
        evidence_for_revision_id=evidence_for_revision_id,
    )


def _request(database, item, revision):
    scope = {
        "project_id": "demo",
        "work_item_id": item["work_item_id"],
        "revision_id": revision["revision_id"],
        "artifact_type": revision["artifact_type"],
        "artifact_id": revision["artifact_id"],
        "revision_number": str(revision["revision_number"]),
    }
    return service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="sdd.artifact.approve",
        subject_digest=revision["artifact_digest"],
        scope=scope,
        ttl_seconds=600,
        sdd_revision_id=revision["revision_id"],
    )


def test_verification_evidence_is_bound_to_exact_specification_revision(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    inputs = _register_inputs(database, item, tmp_path)
    result = _register_evidence(
        database, inputs, tmp_path=tmp_path,
        evidence_for_revision_id=inputs["spec_revision"]["revision_id"],
    )

    assert result["evidence_binding_kind"] == "explicit_revision_link"
    assert result["evidence_for_revision_id"] == inputs["spec_revision"]["revision_id"]
    assert result["specification_digest"] == inputs["spec_revision"]["artifact_digest"]
    replay = _register_evidence(
        database, inputs, tmp_path=tmp_path,
        evidence_for_revision_id=inputs["spec_revision"]["revision_id"],
        name="evidence-replay-author",
    )
    assert replay["idempotent_replay"] is True
    assert replay["revision_id"] == result["revision_id"]
    stored = get_sdd_revision(database, revision_id=result["revision_id"])
    assert stored["evidence_binding_kind"] == "explicit_revision_link"
    assert stored["evidence_for_revision_id"] == inputs["spec_revision"]["revision_id"]
    assert stored["source_revision"] == inputs["evidence"]["source_revision"]
    listed = list_sdd_revisions(
        database, work_item_id=item["work_item_id"],
        artifact_type="verification_evidence",
    )
    assert listed[0]["evidence_binding_kind"] == "explicit_revision_link"
    chain = verify_sdd_revision_chain(
        database, work_item_id=item["work_item_id"],
        artifact_type="verification_evidence", artifact_id="demo.verify.v1",
    )
    assert chain["valid"] is True


def test_evidence_binding_rejects_wrong_target_and_cannot_be_rebound(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    inputs = _register_inputs(database, item, tmp_path)
    with pytest.raises(SDDRevisionError, match="exact project, WorkItem, and artifact ID"):
        _register_evidence(
            database, inputs, tmp_path=tmp_path,
            evidence_for_revision_id=inputs["plan_revision"]["revision_id"],
            name="wrong-target-author",
        )

    bound = _register_evidence(
        database, inputs, tmp_path=tmp_path,
        evidence_for_revision_id=inputs["spec_revision"]["revision_id"],
        name="bound-author",
    )
    changed_spec = copy.deepcopy(inputs["spec"])
    changed_spec["title"] = "A later specification revision"
    later_spec = register_sdd_revision(
        database, changed_spec, actor_id="author-1", actor_role="product_owner",
    )
    with pytest.raises(SDDRevisionError, match="cannot be rebound"):
        _register_evidence(
            database, inputs, tmp_path=tmp_path,
            evidence_for_revision_id=later_spec["revision_id"],
            name="replay-author",
        )

    with connect(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                """UPDATE sdd_revision_evidence_bindings
                   SET specification_digest = ? WHERE evidence_revision_id = ?""",
                ("0" * 64, bound["revision_id"]),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "DELETE FROM sdd_revision_evidence_bindings WHERE evidence_revision_id = ?",
                (bound["revision_id"],),
            )


def test_trusted_evidence_review_requires_exact_specification_binding(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    inputs = _register_inputs(database, item, tmp_path)
    unbound = _register_evidence(
        database, inputs, tmp_path=tmp_path, name="unbound-author",
    )
    assert unbound["evidence_binding_kind"] == "unbound"
    approval = _request(database, item, unbound)
    reviewer_gate, reviewer_assertion = _identity(
        tmp_path, name="unbound-reviewer", subject="reviewer-1", role="reviewer",
    )
    with pytest.raises(ValueError, match="requires an exact specification revision binding"):
        service.decide_approval(
            database,
            approval_id=approval["approval_id"],
            decision="Approved",
            expected_version=0,
            reviewer_id="reviewer-1",
            reviewer_attestation=reviewer_assertion,
            reviewer_gate=reviewer_gate,
        )

    linked_artifact = copy.deepcopy(inputs["evidence"])
    linked_artifact["output_reference"] = "artifact://sha256/linked-output"
    linked_artifact["output_sha256"] = "d" * 64
    linked = _register_evidence(
        database, inputs, tmp_path=tmp_path,
        evidence_for_revision_id=inputs["spec_revision"]["revision_id"],
        artifact=linked_artifact, name="linked-author",
    )
    linked_approval = _request(database, item, linked)
    reviewer_gate, reviewer_assertion = _identity(
        tmp_path, name="linked-reviewer", subject="reviewer-2", role="reviewer",
    )
    result = service.decide_approval(
        database,
        approval_id=linked_approval["approval_id"],
        decision="Approved",
        expected_version=0,
        reviewer_id="reviewer-2",
        reviewer_attestation=reviewer_assertion,
        reviewer_gate=reviewer_gate,
    )
    assert result["trusted_review"] is True
    assert result["reviewer_identity_kind"] == "externally_attested"

def test_database_rejects_trusted_reviewer_binding_for_unbound_evidence(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    inputs = _register_inputs(database, item, tmp_path)
    unbound = _register_evidence(
        database, inputs, tmp_path=tmp_path, name="db-unbound-author",
    )
    approval = _request(database, item, unbound)

    with connect(database) as connection:
        connection.execute(
            "UPDATE approvals SET status = 'Approved', version = 1 WHERE approval_id = ?",
            (approval["approval_id"],),
        )
        with pytest.raises(sqlite3.IntegrityError, match="evidence link"):
            connection.execute(
                """INSERT INTO sdd_revision_approval_reviewer_bindings(
                    approval_id, decision_version, revision_id, artifact_digest,
                    decision_status, identity_kind, issuer, subject_id, roles_json,
                    authn_context, assurance_level, signer_id, claims_digest, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    approval["approval_id"], 1, unbound["revision_id"],
                    unbound["artifact_digest"], "Approved", "externally_attested",
                    "https://id.example", "reviewer-raw", '["reviewer"]',
                    "mfa", "high", "idp", "e" * 64, "2026-12-03T00:00:00Z",
                ),
            )
