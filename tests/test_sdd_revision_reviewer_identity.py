from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from software_factory import service
from software_factory.db import connect
from software_factory.principal_attestation import (
    TrustedPrincipalAttestationGate,
    build_principal_attestation,
    finalize_principal_attestation,
    principal_attestation_signing_payload,
)
from software_factory.sdd_revision_registry import register_sdd_revision
from test_sdd_revision_approval import _setup, _spec, _request


def _identity(tmp_path, *, name, subject, role, session_binding=None):
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    trust = tmp_path / f"{name}-trust.json"
    trust.write_text(json.dumps({
        "schema_version": 2,
        "trusted_signers": {
            "idp": {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(public).decode(),
                "status": "active",
                "not_before": "2020-01-01T00:00:00Z",
                "not_after": "2099-01-01T00:00:00Z",
            }
        },
    }))
    trust.chmod(0o600)
    gate = TrustedPrincipalAttestationGate(
        trust_store_path=trust,
        independent_signers={"idp": hashlib.sha256(public).hexdigest()},
        owner_signer_ids={"owner"},
        allowed_issuers={"https://id.example"},
        allowed_authn_contexts={"mfa"},
    )
    now = datetime.now(timezone.utc)
    manifest = build_principal_attestation(
        issuer="https://id.example",
        subject_id=subject,
        roles=[role],
        authn_context="mfa",
        assurance_level="high",
        signer_id="idp",
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=5)).isoformat(),
        **({
            "audience": session_binding["audience"],
            "session_binding_digest": session_binding["session_binding_digest"],
            "assertion_id": f"{name}-assertion",
        } if session_binding is not None else {}),
    )
    manifest = finalize_principal_attestation(
        manifest,
        signature=key.sign(principal_attestation_signing_payload(manifest)),
    )
    return gate, manifest


def _attested_revision(database, item, tmp_path, *, author_id="author-1", title="Attested review specification"):
    gate, assertion = _identity(
        tmp_path, name="author", subject=author_id, role="product_owner",
    )
    revision = register_sdd_revision(
        database, _spec(item["work_item_id"], title=title),
        actor_id=author_id, actor_role="product_owner",
        principal_attestation=assertion, principal_gate=gate,
    )
    return revision


def test_independent_attested_reviewer_is_bound_to_exact_approval_decision(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = _attested_revision(database, item, tmp_path)
    approval = _request(database, item, revision)
    reviewer_gate, reviewer_assertion = _identity(
        tmp_path, name="reviewer", subject="reviewer-1", role="reviewer",
    )

    result = service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
        reviewer_id="reviewer-1",
        reviewer_attestation=reviewer_assertion,
        reviewer_gate=reviewer_gate,
    )

    assert result["status"] == "Approved"
    assert result["reviewer_identity_kind"] == "externally_attested"
    assert result["trusted_review"] is True
    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["reviewer_identity_kind"] == "externally_attested"
    assert record["reviewer_subject_id"] == "reviewer-1"
    assert record["author_subject_id"] == "author-1"
    assert record["trusted_review"] is True
    with connect(database) as connection:
        binding = connection.execute(
            """SELECT revision_id, artifact_digest, decision_status, identity_kind,
                      subject_id, claims_digest
               FROM sdd_revision_approval_reviewer_bindings
               WHERE approval_id = ? AND decision_version = 1""",
            (approval["approval_id"],),
        ).fetchone()
        event = connection.execute(
            """SELECT payload_json FROM events
               WHERE aggregate_type = 'Approval' AND aggregate_id = ?
                 AND event_type = 'ApprovalApproved'""",
            (approval["approval_id"],),
        ).fetchone()
    assert binding["revision_id"] == revision["revision_id"]
    assert binding["artifact_digest"] == revision["artifact_digest"]
    assert binding["decision_status"] == "Approved"
    assert binding["identity_kind"] == "externally_attested"
    assert binding["subject_id"] == "reviewer-1"
    assert len(binding["claims_digest"]) == 64
    payload = json.loads(event["payload_json"])
    assert payload["reviewer_identity_kind"] == "externally_attested"
    assert payload["trusted_review"] is True
    assert payload["reviewer_claims_digest"] == binding["claims_digest"]


def test_author_cannot_review_own_revision_even_with_reviewer_role(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = _attested_revision(database, item, tmp_path)
    approval = _request(database, item, revision)
    reviewer_gate, reviewer_assertion = _identity(
        tmp_path, name="self-review", subject="author-1", role="reviewer",
    )

    with pytest.raises(ValueError, match="cannot review their own revision"):
        service.decide_approval(
            database,
            approval_id=approval["approval_id"],
            decision="Approved",
            expected_version=0,
            reviewer_id="author-1",
            reviewer_attestation=reviewer_assertion,
            reviewer_gate=reviewer_gate,
        )
    assert service.list_approvals(database, work_item_id=item["work_item_id"])[0]["status"] == "Pending"
    with connect(database) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM sdd_revision_approval_reviewer_bindings"
        ).fetchone()[0] == 0


def test_reviewer_attestation_requires_attested_author_and_reviewer_role(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    legacy_revision = register_sdd_revision(
        database, _spec(item["work_item_id"]),
        actor_id="legacy-author", actor_role="product_owner",
    )
    legacy_approval = _request(database, item, legacy_revision)
    reviewer_gate, reviewer_assertion = _identity(
        tmp_path, name="reviewer-legacy", subject="reviewer-1", role="reviewer",
    )
    with pytest.raises(ValueError, match="requires an externally attested revision author"):
        service.decide_approval(
            database,
            approval_id=legacy_approval["approval_id"],
            decision="Approved",
            expected_version=0,
            reviewer_id="reviewer-1",
            reviewer_attestation=reviewer_assertion,
            reviewer_gate=reviewer_gate,
        )

    external_revision = _attested_revision(database, item, tmp_path, author_id="author-2", title="External author specification")
    external_approval = _request(database, item, external_revision)
    wrong_role_gate, wrong_role_assertion = _identity(
        tmp_path, name="wrong-role", subject="reviewer-2", role="product_owner",
    )
    with pytest.raises(ValueError, match="required reviewer role missing"):
        service.decide_approval(
            database,
            approval_id=external_approval["approval_id"],
            decision="Approved",
            expected_version=0,
            reviewer_id="reviewer-2",
            reviewer_attestation=wrong_role_assertion,
            reviewer_gate=wrong_role_gate,
        )


def test_legacy_sdd_decision_remains_explicitly_untrusted(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = register_sdd_revision(
        database, _spec(item["work_item_id"]),
        actor_id="legacy-author", actor_role="product_owner",
    )
    approval = _request(database, item, revision)
    result = service.decide_approval(
        database, approval_id=approval["approval_id"],
        decision="Approved", expected_version=0,
    )
    assert result["reviewer_identity_kind"] == "caller_asserted"
    assert result["trusted_review"] is False
    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["reviewer_identity_kind"] == "caller_asserted"
    assert record["trusted_review"] is False


def test_reviewer_binding_is_append_only_and_decision_event_is_atomic(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = _attested_revision(database, item, tmp_path)
    approval = _request(database, item, revision)
    reviewer_gate, reviewer_assertion = _identity(
        tmp_path, name="reviewer-atomic", subject="reviewer-1", role="reviewer",
    )

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated approval event failure")

    monkeypatch.setattr(service, "_append_event", fail_event)
    with pytest.raises(RuntimeError, match="simulated approval event failure"):
        service.decide_approval(
            database,
            approval_id=approval["approval_id"],
            decision="Approved",
            expected_version=0,
            reviewer_id="reviewer-1",
            reviewer_attestation=reviewer_assertion,
            reviewer_gate=reviewer_gate,
        )
    with connect(database) as connection:
        row = connection.execute(
            "SELECT status, version FROM approvals WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
        assert tuple(row) == ("Pending", 0)
        assert connection.execute(
            "SELECT COUNT(*) FROM sdd_revision_approval_reviewer_bindings"
        ).fetchone()[0] == 0

    monkeypatch.undo()
    reviewer_gate, reviewer_assertion = _identity(
        tmp_path, name="reviewer-final", subject="reviewer-2", role="reviewer",
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
        reviewer_id="reviewer-2",
        reviewer_attestation=reviewer_assertion,
        reviewer_gate=reviewer_gate,
    )
    revoke_gate, revoke_assertion = _identity(
        tmp_path, name="reviewer-revoke", subject="reviewer-3", role="reviewer",
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Revoked",
        expected_version=1,
        reviewer_id="reviewer-3",
        reviewer_attestation=revoke_assertion,
        reviewer_gate=revoke_gate,
    )
    with connect(database) as connection:
        history = connection.execute(
            """SELECT decision_version, decision_status
               FROM sdd_revision_approval_reviewer_bindings
               WHERE approval_id = ? ORDER BY decision_version""",
            (approval["approval_id"],),
        ).fetchall()
        assert [(row["decision_version"], row["decision_status"]) for row in history] == [
            (1, "Approved"), (2, "Revoked"),
        ]
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                """UPDATE sdd_revision_approval_reviewer_bindings
                   SET artifact_digest = ? WHERE approval_id = ?""",
                ("0" * 64, approval["approval_id"]),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "DELETE FROM sdd_revision_approval_reviewer_bindings WHERE approval_id = ?",
                (approval["approval_id"],),
            )



def test_session_bound_reviewer_assertion_cannot_approve_two_revisions(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    first_revision = _attested_revision(database, item, tmp_path, title="First revision")
    second_revision = _attested_revision(database, item, tmp_path, author_id="author-2", title="Second revision")
    first_approval = _request(database, item, first_revision)
    second_approval = _request(database, item, second_revision)
    binding = {
        "audience": (
            f"software-factory:sdd-approval:{first_approval['approval_id']}:Approved:1"
        ),
        "session_binding_digest": "d" * 64,
    }
    reviewer_gate, reviewer_assertion = _identity(
        tmp_path, name="one-shot-reviewer", subject="reviewer-one-shot",
        role="reviewer", session_binding=binding,
    )
    decision = {
        "decision": "Approved",
        "reviewer_id": "reviewer-one-shot",
        "reviewer_attestation": reviewer_assertion,
        "reviewer_gate": reviewer_gate,
        "reviewer_expected_audience": binding["audience"],
        "reviewer_session_binding_digest": binding["session_binding_digest"],
    }
    service.decide_approval(
        database, approval_id=first_approval["approval_id"],
        expected_version=0, **decision,
    )

    with pytest.raises(ValueError, match="audience must bind the exact approval"):
        service.decide_approval(
            database, approval_id=second_approval["approval_id"],
            expected_version=0, **decision,
        )

    with connect(database) as connection:
        rows = connection.execute(
            """SELECT assertion_id, operation_kind, operation_id
               FROM principal_assertion_consumptions"""
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["operation_kind"] == "sdd.approval.decide"
    assert rows[0]["operation_id"] == f"{first_approval['approval_id']}:1"
    with connect(database) as connection:
        pending = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (second_approval["approval_id"],),
        ).fetchone()
    assert pending["status"] == "Pending"


def test_session_bound_sdd_reviewer_requires_exact_decision_audience(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    revision = _attested_revision(database, item, tmp_path)
    approval = _request(database, item, revision)
    binding = {
        "audience": "software-factory",
        "session_binding_digest": "f" * 64,
    }
    gate, assertion = _identity(
        tmp_path,
        name="wrong-sdd-review-audience",
        subject="reviewer-wrong-audience",
        role="reviewer",
        session_binding=binding,
    )

    with pytest.raises(ValueError, match="audience must bind the exact approval"):
        service.decide_approval(
            database,
            approval_id=approval["approval_id"],
            decision="Approved",
            expected_version=0,
            reviewer_id="reviewer-wrong-audience",
            reviewer_attestation=assertion,
            reviewer_gate=gate,
            reviewer_expected_audience=binding["audience"],
            reviewer_session_binding_digest=binding["session_binding_digest"],
        )
    assert service.list_approvals(database, work_item_id=item["work_item_id"])[0]["status"] == "Pending"
