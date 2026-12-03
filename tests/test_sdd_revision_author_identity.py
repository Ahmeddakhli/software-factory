from __future__ import annotations
import base64, hashlib, json
from datetime import datetime, timedelta, timezone
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from software_factory import service
from software_factory.db import connect
from software_factory.principal_attestation import (
    TrustedPrincipalAttestationGate, build_principal_attestation,
    finalize_principal_attestation, principal_attestation_signing_payload,
)
from software_factory.sdd_revision_registry import (
    SDDRevisionError, get_sdd_revision, list_sdd_revisions, register_sdd_revision,
)

def _setup(tmp_path):
    db=tmp_path/"factory.sqlite3"
    service.initialize(db)
    service.register_project(db,project_id="p",name="Project",repository="owner/project")
    item=service.create_work_item(db,project_id="p",title="Task",description="Bounded",acceptance_criteria=["review"])
    return db,item["work_item_id"]

def _artifact(work_item_id):
    return {
        "schema_version":1,"artifact_type":"specification","artifact_id":"spec",
        "project_id":"p","work_item_id":work_item_id,"title":"Spec",
        "problem_statement":"A bounded problem.","goals":["Review."],"non_goals":[],
        "requirements":[{"id":"REQ-001","statement":"Review is bound.","kind":"functional","priority":"P1"}],
        "acceptance_criteria":[{"id":"AC-001","requirement_ids":["REQ-001"],"given":"A revision exists.","when":"Reviewed.","then":"Identity is proven.","verification_method":"Unit test"}],
        "success_criteria":[{"id":"SC-001","metric":"Review","target":"Bound","measurement":"Test"}],
        "assumptions":[],"dependencies":[],"unresolved_questions":[],
    }

def _identity(tmp_path, subject="author-1", role="product_owner", session_binding=None):
    key=Ed25519PrivateKey.generate()
    public=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
    trust=tmp_path/"identity-trust.json"
    trust.write_text(json.dumps({"schema_version":2,"trusted_signers":{"idp":{"algorithm":"Ed25519","public_key":base64.b64encode(public).decode(),"status":"active","not_before":"2020-01-01T00:00:00Z","not_after":"2099-01-01T00:00:00Z"}}}))
    trust.chmod(0o600)
    gate=TrustedPrincipalAttestationGate(
        trust_store_path=trust,independent_signers={"idp":hashlib.sha256(public).hexdigest()},
        owner_signer_ids={"owner"},allowed_issuers={"https://id.example"},
        allowed_authn_contexts={"mfa"},
    )
    now=datetime.now(timezone.utc)
    manifest=build_principal_attestation(
        issuer="https://id.example",subject_id=subject,roles=[role],
        authn_context="mfa",assurance_level="high",signer_id="idp",
        issued_at=now.isoformat(),expires_at=(now+timedelta(minutes=5)).isoformat(),
        **({
            "audience": session_binding["audience"],
            "session_binding_digest": session_binding["session_binding_digest"],
            "assertion_id": "test-assertion-" + subject,
        } if session_binding is not None else {}),
    )
    manifest=finalize_principal_attestation(manifest,signature=key.sign(principal_attestation_signing_payload(manifest)))
    return gate,manifest

def test_registers_revision_with_externally_attested_author(tmp_path):
    db,work_item_id=_setup(tmp_path)
    gate,manifest=_identity(tmp_path)
    result=register_sdd_revision(
        db,_artifact(work_item_id),actor_id="author-1",actor_role="product_owner",
        principal_attestation=manifest,principal_gate=gate,
    )
    assert result["actor_identity_kind"]=="externally_attested"
    assert len(result["actor_identity_claims_digest"])==64
    stored=get_sdd_revision(db,revision_id=result["revision_id"])
    assert stored["actor_identity_kind"]=="externally_attested"
    assert stored["identity_subject_id"]=="author-1"
    assert stored["identity_roles"]==["product_owner"]
    assert stored["identity_assurance_level"]=="high"
    listed=list_sdd_revisions(db,work_item_id=work_item_id)
    assert listed[0]["actor_identity_kind"]=="externally_attested"
    with connect(db) as connection:
        event=connection.execute("SELECT payload_json FROM events WHERE event_type='SDDArtifactRevisionRegistered'").fetchone()
    payload=json.loads(event["payload_json"])
    assert payload["actor_identity_kind"]=="externally_attested"
    assert payload["actor_identity_claims_digest"]==result["actor_identity_claims_digest"]
    assert "signature" not in payload

def test_rejects_attested_author_subject_mismatch_and_unpaired_gate(tmp_path):
    db,work_item_id=_setup(tmp_path)
    gate,manifest=_identity(tmp_path,subject="different-user")
    with pytest.raises(SDDRevisionError,match="subject mismatch"):
        register_sdd_revision(db,_artifact(work_item_id),actor_id="claimed-author",actor_role="product_owner",principal_attestation=manifest,principal_gate=gate)
    with pytest.raises(SDDRevisionError,match="must be supplied together"):
        register_sdd_revision(db,_artifact(work_item_id),actor_id="author-1",actor_role="product_owner",principal_attestation=manifest)

def test_legacy_registration_remains_explicitly_caller_asserted(tmp_path):
    db,work_item_id=_setup(tmp_path)
    result=register_sdd_revision(db,_artifact(work_item_id),actor_id="legacy-author",actor_role="product_owner")
    assert result["actor_identity_kind"]=="caller_asserted"
    stored=get_sdd_revision(db,revision_id=result["revision_id"])
    assert stored["actor_identity_kind"]=="caller_asserted"
    assert stored.get("identity_subject_id") is None



def test_session_bound_author_assertion_cannot_be_replayed_across_registrations(tmp_path):
    db, work_item_id = _setup(tmp_path)
    binding = {
        "audience": "software-factory",
        "session_binding_digest": "c" * 64,
    }
    gate, manifest = _identity(
        tmp_path, subject="session-author", role="product_owner",
        session_binding=binding,
    )
    kwargs = {
        "actor_id": "session-author",
        "actor_role": "product_owner",
        "principal_attestation": manifest,
        "principal_gate": gate,
        "principal_expected_audience": binding["audience"],
        "principal_session_binding_digest": binding["session_binding_digest"],
    }
    first = register_sdd_revision(db, _artifact(work_item_id), **kwargs)
    assert first["actor_identity_kind"] == "externally_attested"

    from software_factory.principal_assertion_replay import PrincipalAssertionReplayError
    with pytest.raises(PrincipalAssertionReplayError, match="already been consumed"):
        register_sdd_revision(db, _artifact(work_item_id), **kwargs)

    with connect(db) as connection:
        rows = connection.execute(
            "SELECT assertion_id, operation_kind FROM principal_assertion_consumptions"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["operation_kind"] == "sdd.revision.register"
