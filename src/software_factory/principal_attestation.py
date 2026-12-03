"""Fail-closed verification for externally signed reviewer-principal assertions."""
from __future__ import annotations
import base64, hashlib, json, re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from software_factory.sandbox import SandboxProofError, attestation_signing_payload\nfrom software_factory.principal_trust_store import load_principal_trust_store

_HEX = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9._:@/-]{1,256}$")
_KEYS_V1 = {"schema_version","issuer","subject_id","roles","authn_context","assurance_level","issued_at","expires_at","attestation","report_digest"}
_KEYS_V2 = _KEYS_V1 | {"audience", "session_binding_digest", "assertion_id"}
_ATTEST = {"status","signer_id","algorithm","signature","signature_digest"}
_ASSURANCE = {"low":1,"substantial":2,"high":3}

class PrincipalAttestationError(ValueError):
    """Invalid, stale, or untrusted principal evidence."""

def _time(value: Any, field: str) -> datetime:
    if not isinstance(value,str) or len(value)>64:
        raise PrincipalAttestationError(f"{field} must be an ISO-8601 timestamp")
    try: result=datetime.fromisoformat(value.replace("Z","+00:00"))
    except ValueError as error: raise PrincipalAttestationError(f"{field} must be an ISO-8601 timestamp") from error
    if result.tzinfo is None: raise PrincipalAttestationError(f"{field} must include a timezone")
    return result.astimezone(timezone.utc)

def build_principal_attestation(*,issuer:str,subject_id:str,roles:list[str],authn_context:str,assurance_level:str,signer_id:str,issued_at:str,expires_at:str,audience:str|None=None,session_binding_digest:str|None=None,assertion_id:str|None=None)->dict[str,Any]:
    for field,value in (("issuer",issuer),("subject_id",subject_id),("authn_context",authn_context),("signer_id",signer_id)):
        if not isinstance(value,str) or not _ID.fullmatch(value): raise PrincipalAttestationError(f"{field} must be a safe identifier")
    if not isinstance(roles,list) or not roles or any(not isinstance(x,str) or not _ID.fullmatch(x) for x in roles) or len(roles)!=len(set(roles)):
        raise PrincipalAttestationError("roles must be a non-empty unique list of safe identifiers")
    if not isinstance(assurance_level,str) or assurance_level not in _ASSURANCE: raise PrincipalAttestationError("assurance_level must be low, substantial, or high")
    issued,expires=_time(issued_at,"issued_at"),_time(expires_at,"expires_at")
    if expires<=issued or expires-issued>timedelta(hours=1): raise PrincipalAttestationError("validity must be positive and <= 1 hour")
    session_fields = (audience, session_binding_digest, assertion_id)
    if any(value is not None for value in session_fields):
        if not all(value is not None for value in session_fields):
            raise PrincipalAttestationError("audience, session_binding_digest, and assertion_id must be supplied together")
        if not isinstance(audience, str) or not _ID.fullmatch(audience):
            raise PrincipalAttestationError("audience must be a safe identifier")
        if not isinstance(session_binding_digest, str) or not _HEX.fullmatch(session_binding_digest):
            raise PrincipalAttestationError("session_binding_digest must be a SHA-256 digest")
        if not isinstance(assertion_id, str) or not _ID.fullmatch(assertion_id):
            raise PrincipalAttestationError("assertion_id must be a safe identifier")
        schema_version = 2
    else:
        schema_version = 1
    result = {"schema_version":schema_version,"issuer":issuer,"subject_id":subject_id,"roles":sorted(roles),"authn_context":authn_context,"assurance_level":assurance_level,"issued_at":issued_at,"expires_at":expires_at,"attestation":{"status":"approved","signer_id":signer_id,"algorithm":"Ed25519","signature":"","signature_digest":hashlib.sha256(b"").hexdigest()},"report_digest":"0"*64}
    if schema_version == 2:
        result.update({"audience": audience, "session_binding_digest": session_binding_digest, "assertion_id": assertion_id})
    return result

def principal_attestation_signing_payload(manifest:dict[str,Any])->bytes:
    if not isinstance(manifest,dict) or (type(manifest.get("schema_version")) is not int) or (manifest.get("schema_version")==1 and set(manifest)!=_KEYS_V1) or (manifest.get("schema_version")==2 and set(manifest)!=_KEYS_V2) or manifest.get("schema_version") not in {1,2}: raise PrincipalAttestationError("principal attestation schema is invalid")
    att=manifest.get("attestation")
    if not isinstance(att,dict) or set(att)!=_ATTEST or att.get("status")!="approved" or att.get("algorithm")!="Ed25519" or not isinstance(att.get("signer_id"),str) or not _ID.fullmatch(att["signer_id"]):
        raise PrincipalAttestationError("principal signer metadata is invalid")
    try: return attestation_signing_payload(manifest)
    except SandboxProofError as error: raise PrincipalAttestationError("principal signing payload is invalid") from error

def finalize_principal_attestation(manifest:dict[str,Any],*,signature:bytes)->dict[str,Any]:
    if not isinstance(signature,bytes) or len(signature)!=64: raise PrincipalAttestationError("Ed25519 signature must contain 64 bytes")
    principal_attestation_signing_payload(manifest)
    result=dict(manifest); result["attestation"]=dict(manifest["attestation"])
    result["attestation"]["signature"]=base64.b64encode(signature).decode("ascii")
    result["attestation"]["signature_digest"]=hashlib.sha256(signature).hexdigest()
    unsigned=dict(result); unsigned.pop("report_digest")
    result["report_digest"]=hashlib.sha256(json.dumps(unsigned,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return result

class TrustedPrincipalAttestationGate:
    """Verify fresh claims signed by an independently pinned identity authority."""
    def __init__(self,*,trust_store_path:str|Path,independent_signers:dict[str,str],owner_signer_ids:set[str],allowed_issuers:set[str],allowed_authn_contexts:set[str],minimum_assurance:str="high",maximum_age_seconds:int=3600):
        if not isinstance(independent_signers,dict) or not independent_signers: raise ValueError("independent signers must be explicit")
        if not isinstance(owner_signer_ids,set) or not owner_signer_ids: raise ValueError("owner signer IDs must be explicit")
        if set(independent_signers)&owner_signer_ids: raise ValueError("owner keys cannot be independent signers")
        for key,fingerprint in independent_signers.items():
            if not isinstance(key,str) or not _ID.fullmatch(key) or not isinstance(fingerprint,str) or not _HEX.fullmatch(fingerprint): raise ValueError("invalid independent signer pin")
        if not isinstance(allowed_issuers,set) or not allowed_issuers or any(not isinstance(x,str) or not _ID.fullmatch(x) for x in allowed_issuers): raise ValueError("allowed issuers must be explicit safe IDs")
        if not isinstance(allowed_authn_contexts,set) or not allowed_authn_contexts or any(not isinstance(x,str) or not _ID.fullmatch(x) for x in allowed_authn_contexts): raise ValueError("allowed authentication contexts must be explicit")
        if not isinstance(minimum_assurance,str) or minimum_assurance not in _ASSURANCE: raise ValueError("invalid minimum assurance")
        if type(maximum_age_seconds)is not int or not 60<=maximum_age_seconds<=3600: raise ValueError("maximum age must be 60..3600 seconds")
        self.path=Path(trust_store_path).expanduser(); self.signers=dict(independent_signers); self.owners=set(owner_signer_ids)
        self.issuers=set(allowed_issuers); self.contexts=set(allowed_authn_contexts); self.minimum=minimum_assurance; self.max_age=maximum_age_seconds
    def verify(self,manifest:dict[str,Any],*,expected_subject_id:str,required_role:str,expected_audience:str|None=None,expected_session_binding_digest:str|None=None,now:datetime|None=None)->dict[str,Any]:
        self._validate(manifest,expected_subject_id,required_role,now or datetime.now(timezone.utc),expected_audience,expected_session_binding_digest)
        try:
            trust=load_principal_trust_store(self.path, now=now); signer=manifest["attestation"]["signer_id"]
            public=trust.public_key_for(signer); fingerprint=self.signers.get(signer)
            if signer in self.owners or fingerprint is None or public is None or hashlib.sha256(public).hexdigest()!=fingerprint or trust(manifest)is not True:
                raise PrincipalAttestationError("principal is not signed by an independently pinned key")
        except (OSError,TypeError,KeyError,SandboxProofError) as error: raise PrincipalAttestationError("principal trust verification failed closed") from error
        unsigned=dict(manifest); unsigned.pop("report_digest")
        digest=hashlib.sha256(json.dumps(unsigned,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        return {"issuer":manifest["issuer"],"subject_id":manifest["subject_id"],"roles":list(manifest["roles"]),"authn_context":manifest["authn_context"],"assurance_level":manifest["assurance_level"],"signer_id":manifest["attestation"]["signer_id"],"claims_digest":digest,"identity_kind":"externally_attested","assertion_id":manifest.get("assertion_id"),"audience":manifest.get("audience"),"session_binding_digest":manifest.get("session_binding_digest")}
    def _validate(self,m:dict[str,Any],subject:str,role:str,now:datetime,expected_audience:str|None=None,expected_session_binding_digest:str|None=None)->None:
        if not isinstance(m,dict) or type(m.get("schema_version")) is not int or (m.get("schema_version")==1 and set(m)!=_KEYS_V1) or (m.get("schema_version")==2 and set(m)!=_KEYS_V2) or m.get("schema_version") not in {1,2}: raise PrincipalAttestationError("principal schema/version invalid")
        if m["schema_version"] == 2:
            if not isinstance(m.get("audience"),str) or not _ID.fullmatch(m["audience"]): raise PrincipalAttestationError("audience invalid")
            if not isinstance(m.get("session_binding_digest"),str) or not _HEX.fullmatch(m["session_binding_digest"]): raise PrincipalAttestationError("session binding digest invalid")
            if not isinstance(m.get("assertion_id"),str) or not _ID.fullmatch(m["assertion_id"]): raise PrincipalAttestationError("assertion ID invalid")
            if expected_audience is None or m["audience"] != expected_audience: raise PrincipalAttestationError("audience mismatch")
            if expected_session_binding_digest is None or m["session_binding_digest"] != expected_session_binding_digest: raise PrincipalAttestationError("session binding mismatch")
        elif expected_audience is not None or expected_session_binding_digest is not None:
            raise PrincipalAttestationError("session-bound principal assertion required")
        for field in ("issuer","subject_id","authn_context"):
            if not isinstance(m[field],str) or not _ID.fullmatch(m[field]): raise PrincipalAttestationError(f"{field} invalid")
        if m["issuer"] not in self.issuers: raise PrincipalAttestationError("issuer not allowlisted")
        if m["subject_id"]!=subject: raise PrincipalAttestationError("subject mismatch")
        if m["authn_context"] not in self.contexts: raise PrincipalAttestationError("authentication context not allowlisted")
        roles=m["roles"]
        if not isinstance(roles,list) or not roles or any(not isinstance(x,str) or not _ID.fullmatch(x) for x in roles) or len(roles)!=len(set(roles)) or not isinstance(role,str) or role not in roles: raise PrincipalAttestationError("required reviewer role missing")
        if not isinstance(m["assurance_level"],str) or m["assurance_level"] not in _ASSURANCE or _ASSURANCE[m["assurance_level"]]<_ASSURANCE[self.minimum]: raise PrincipalAttestationError("assurance level insufficient")
        issued,expires=_time(m["issued_at"],"issued_at"),_time(m["expires_at"],"expires_at"); current=now.astimezone(timezone.utc)
        if issued>current+timedelta(seconds=30) or expires<=current: raise PrincipalAttestationError("assertion is not currently valid")
        if current-issued>timedelta(seconds=self.max_age) or expires<=issued or expires-issued>timedelta(hours=1): raise PrincipalAttestationError("assertion freshness/validity window invalid")
        att=m["attestation"]
        if not isinstance(att,dict) or set(att)!=_ATTEST or att.get("status")!="approved" or att.get("algorithm")!="Ed25519" or not isinstance(att.get("signer_id"),str) or not _ID.fullmatch(att["signer_id"]) or not isinstance(att.get("signature"),str) or not isinstance(att.get("signature_digest"),str) or not _HEX.fullmatch(att["signature_digest"]): raise PrincipalAttestationError("signature metadata invalid")
        try: signature=base64.b64decode(att["signature"],validate=True)
        except (ValueError,base64.binascii.Error) as error: raise PrincipalAttestationError("signature encoding invalid") from error
        if len(signature)!=64 or hashlib.sha256(signature).hexdigest()!=att["signature_digest"]: raise PrincipalAttestationError("signature digest mismatch")
        report=m["report_digest"]
        if not isinstance(report,str) or not _HEX.fullmatch(report): raise PrincipalAttestationError("report digest invalid")
        unsigned=dict(m); unsigned.pop("report_digest")
        expected=hashlib.sha256(json.dumps(unsigned,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        if report!=expected: raise PrincipalAttestationError("report digest mismatch")
        principal_attestation_signing_payload(m)
