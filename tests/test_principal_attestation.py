from __future__ import annotations
import base64, hashlib, json
from datetime import datetime, timedelta, timezone
import pytest
pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from software_factory.principal_attestation import *

def setup_gate(tmp_path, signer="identity-authority"):
    key=Ed25519PrivateKey.generate(); public=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
    path=tmp_path/"trust.json"
    path.write_text(json.dumps({"schema_version":2,"trusted_signers":{signer:{"algorithm":"Ed25519","public_key":base64.b64encode(public).decode(),"status":"active","not_before":"2020-01-01T00:00:00Z","not_after":"2099-01-01T00:00:00Z"}}}))
    path.chmod(0o600)
    gate=TrustedPrincipalAttestationGate(trust_store_path=path,independent_signers={signer:hashlib.sha256(public).hexdigest()},owner_signer_ids={"factory-owner"},allowed_issuers={"https://identity.example"},allowed_authn_contexts={"mfa"})
    return key,gate,public

def signed(key, signer="identity-authority", assurance="high", subject="reviewer-42", issued=None, expires=None):
    now=datetime.now(timezone.utc); issued=issued or now; expires=expires or now+timedelta(minutes=5)
    doc=build_principal_attestation(issuer="https://identity.example",subject_id=subject,roles=["reviewer"],authn_context="mfa",assurance_level=assurance,signer_id=signer,issued_at=issued.isoformat(),expires_at=expires.isoformat())
    return finalize_principal_attestation(doc,signature=key.sign(principal_attestation_signing_payload(doc)))

def test_accepts_independently_signed_high_assurance_reviewer(tmp_path):
    key,gate,_=setup_gate(tmp_path); result=gate.verify(signed(key),expected_subject_id="reviewer-42",required_role="reviewer")
    assert result["identity_kind"]=="externally_attested" and result["subject_id"]=="reviewer-42" and len(result["claims_digest"])==64
    assert "signature" not in result

def test_rejects_wrong_subject_role_issuer_and_authn_context(tmp_path):
    key,gate,_=setup_gate(tmp_path); doc=signed(key)
    with pytest.raises(PrincipalAttestationError,match="subject"): gate.verify(doc,expected_subject_id="other",required_role="reviewer")
    with pytest.raises(PrincipalAttestationError,match="role"): gate.verify(doc,expected_subject_id="reviewer-42",required_role="owner")
    with pytest.raises(PrincipalAttestationError,match="issuer"): gate.verify(dict(doc,issuer="https://bad.example"),expected_subject_id="reviewer-42",required_role="reviewer")
    with pytest.raises(PrincipalAttestationError,match="authentication context"): gate.verify(dict(doc,authn_context="password"),expected_subject_id="reviewer-42",required_role="reviewer")

def test_rejects_expired_and_low_assurance_assertions(tmp_path):
    key,gate,_=setup_gate(tmp_path); now=datetime.now(timezone.utc)
    expired=signed(key,issued=now-timedelta(minutes=10),expires=now-timedelta(minutes=1))
    with pytest.raises(PrincipalAttestationError): gate.verify(expired,expected_subject_id="reviewer-42",required_role="reviewer")
    low=signed(key,assurance="substantial")
    with pytest.raises(PrincipalAttestationError,match="assurance"): gate.verify(low,expected_subject_id="reviewer-42",required_role="reviewer")

def test_rejects_tampered_claim_and_bad_signature(tmp_path):
    key,gate,_=setup_gate(tmp_path); doc=signed(key)
    with pytest.raises(PrincipalAttestationError): gate.verify(dict(doc,subject_id="attacker"),expected_subject_id="attacker",required_role="reviewer")
    forged=dict(doc); forged["attestation"]=dict(doc["attestation"],signature=base64.b64encode(b"x"*64).decode(),signature_digest=hashlib.sha256(b"x"*64).hexdigest())
    unsigned=dict(forged); unsigned.pop("report_digest")
    forged["report_digest"]=hashlib.sha256(json.dumps(unsigned,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    with pytest.raises(PrincipalAttestationError): gate.verify(forged,expected_subject_id="reviewer-42",required_role="reviewer")

def test_owner_signer_is_not_independent_even_when_trusted(tmp_path):
    key=Ed25519PrivateKey.generate()
    public=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
    path=tmp_path/"owner.json"
    path.write_text(json.dumps({"schema_version":2,"trusted_signers":{"factory-owner":{"algorithm":"Ed25519","public_key":base64.b64encode(public).decode(),"status":"active","not_before":"2020-01-01T00:00:00Z","not_after":"2099-01-01T00:00:00Z"}}}))
    path.chmod(0o600)
    gate=TrustedPrincipalAttestationGate(
        trust_store_path=path,
        independent_signers={"independent-reviewer":"0"*64},
        owner_signer_ids={"factory-owner"},
        allowed_issuers={"https://identity.example"},
        allowed_authn_contexts={"mfa"},
    )
    with pytest.raises(PrincipalAttestationError,match="independently pinned"):
        gate.verify(signed(key,signer="factory-owner"),expected_subject_id="reviewer-42",required_role="reviewer")

def test_builder_rejects_duplicate_roles_and_long_validity():
    now=datetime.now(timezone.utc)
    args=dict(issuer="https://identity.example",subject_id="reviewer-42",authn_context="mfa",assurance_level="high",signer_id="authority",issued_at=now.isoformat())
    with pytest.raises(PrincipalAttestationError,match="unique"): build_principal_attestation(roles=["reviewer","reviewer"],expires_at=(now+timedelta(minutes=5)).isoformat(),**args)
    with pytest.raises(PrincipalAttestationError,match="1 hour"): build_principal_attestation(roles=["reviewer"],expires_at=(now+timedelta(hours=2)).isoformat(),**args)


def test_revoked_signing_key_is_rejected_even_with_valid_signature(tmp_path):
    key, gate, public = setup_gate(tmp_path)
    doc = signed(key)
    store = {
        "schema_version": 2,
        "trusted_signers": {
            "identity-authority": {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(public).decode(),
                "status": "revoked",
                "not_before": "2020-01-01T00:00:00Z",
                "not_after": "2099-01-01T00:00:00Z",
            }
        },
    }
    gate.path.write_text(json.dumps(store))
    with pytest.raises(PrincipalAttestationError, match="trust verification"):
        gate.verify(doc, expected_subject_id="reviewer-42", required_role="reviewer")


def test_signing_key_outside_validity_window_is_not_accepted(tmp_path):
    key, gate, public = setup_gate(tmp_path)
    doc = signed(key)
    store = {
        "schema_version": 2,
        "trusted_signers": {
            "identity-authority": {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(public).decode(),
                "status": "active",
                "not_before": "2090-01-01T00:00:00Z",
                "not_after": "2091-01-01T00:00:00Z",
            }
        },
    }
    gate.path.write_text(json.dumps(store))
    with pytest.raises(PrincipalAttestationError, match="trust verification"):
        gate.verify(doc, expected_subject_id="reviewer-42", required_role="reviewer")


def test_legacy_principal_trust_store_schema_is_rejected(tmp_path):
    key, gate, public = setup_gate(tmp_path)
    doc = signed(key)
    gate.path.write_text(json.dumps({
        "schema_version": 1,
        "trusted_signers": {
            "identity-authority": {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(public).decode(),
            }
        },
    }))
    with pytest.raises(PrincipalAttestationError, match="trust verification"):
        gate.verify(doc, expected_subject_id="reviewer-42", required_role="reviewer")


def test_key_rotation_accepts_new_key_and_rejects_revoked_old_key(tmp_path):
    old_key, gate, old_public = setup_gate(tmp_path)
    new_key = Ed25519PrivateKey.generate()
    new_public = new_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    gate.signers["identity-authority-v2"] = hashlib.sha256(new_public).hexdigest()
    store = {
        "schema_version": 2,
        "trusted_signers": {
            "identity-authority": {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(old_public).decode(),
                "status": "revoked",
                "not_before": "2020-01-01T00:00:00Z",
                "not_after": "2099-01-01T00:00:00Z",
            },
            "identity-authority-v2": {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(new_public).decode(),
                "status": "active",
                "not_before": "2020-01-01T00:00:00Z",
                "not_after": "2099-01-01T00:00:00Z",
            },
        },
    }
    gate.path.write_text(json.dumps(store))
    new_doc = signed(new_key, signer="identity-authority-v2")
    result = gate.verify(new_doc, expected_subject_id="reviewer-42", required_role="reviewer")
    assert result["signer_id"] == "identity-authority-v2"
    with pytest.raises(PrincipalAttestationError, match="trust verification"):
        gate.verify(signed(old_key), expected_subject_id="reviewer-42", required_role="reviewer")
