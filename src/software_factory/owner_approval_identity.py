"""Passphrase-protected local owner identity for high-risk approval decisions."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import stat
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from software_factory.principal_attestation import (
    PrincipalAttestationError,
    build_principal_attestation,
    finalize_principal_attestation,
    principal_attestation_signing_payload,
)
from software_factory.principal_trust_store import load_principal_trust_store
from software_factory.sandbox import SandboxProofError

_MAGIC = b"SFOWNER1"
_SALT_BYTES = 16
_NONCE_BYTES = 12
_PRIVATE_BYTES = 32
_OWNER_ID = re.compile(r"^[A-Za-z0-9._:@/-]{1,128}$")
_HEX = re.compile(r"^[0-9a-f]{64}$")
_ISSUER = "software-factory-local-owner"
_AUDIENCE = "software-factory-approval-cli"
_AUTHN_CONTEXT = "local-passphrase-protected-ed25519"
_ROLE = "approver"
_ASSURANCE = "substantial"


class OwnerApprovalIdentityError(ValueError):
    """Raised when the local owner key or its signed assertion is invalid."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as error:
        raise OwnerApprovalIdentityError(f"{field} is not a valid ISO-8601 timestamp") from error
    if parsed.tzinfo is None:
        raise OwnerApprovalIdentityError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def approval_decision_binding_digest(
    *,
    approval_id: str,
    action: str,
    subject_digest: str,
    scope: dict[str, Any],
    decision: str,
    expected_version: int,
) -> str:
    if not isinstance(approval_id, str) or not approval_id:
        raise OwnerApprovalIdentityError("approval_id is required")
    if not isinstance(action, str) or not action:
        raise OwnerApprovalIdentityError("action is required")
    if not isinstance(subject_digest, str) or not _HEX.fullmatch(subject_digest):
        raise OwnerApprovalIdentityError("subject_digest must be a lowercase SHA-256 digest")
    if not isinstance(scope, dict):
        raise OwnerApprovalIdentityError("scope must be an object")
    if decision not in {"Approved", "Denied", "Revoked"}:
        raise OwnerApprovalIdentityError("decision is invalid")
    if type(expected_version) is not int or expected_version < 0:
        raise OwnerApprovalIdentityError("expected_version must be non-negative")
    binding = {
        "approval_id": approval_id,
        "action": action,
        "subject_digest": subject_digest,
        "scope": scope,
        "decision": decision,
        "expected_version": expected_version,
        "audience": _AUDIENCE,
    }
    return hashlib.sha256(_canonical(binding)).hexdigest()


def _signer_id(owner_id: str) -> str:
    if not isinstance(owner_id, str) or not _OWNER_ID.fullmatch(owner_id):
        raise OwnerApprovalIdentityError("owner_id must be a safe identifier")
    return f"local-owner:{owner_id}"


def _derive(passphrase: str, salt: bytes) -> bytes:
    if not isinstance(passphrase, str) or len(passphrase) < 12:
        raise OwnerApprovalIdentityError("owner key passphrase must be at least 12 characters")
    return Scrypt(salt=salt, length=32, n=2**14, r=8, p=1).derive(passphrase.encode("utf-8"))


def _write_exclusive(path: Path, content: bytes, mode: int = 0o600) -> None:
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    parent_mode = stat.S_IMODE(path.parent.stat().st_mode)
    if parent_mode & 0o022:
        raise OwnerApprovalIdentityError("owner identity directory must not be group/world writable")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def create_owner_identity(
    *,
    owner_id: str,
    private_key_path: str | Path,
    trust_store_path: str | Path,
    passphrase: str,
    now: datetime | None = None,
) -> dict[str, str]:
    owner_id = owner_id.strip() if isinstance(owner_id, str) else owner_id
    signer_id = _signer_id(owner_id)
    private_path = Path(private_key_path).expanduser()
    trust_path = Path(trust_store_path).expanduser()
    if private_path == trust_path:
        raise OwnerApprovalIdentityError("private key and trust store paths must differ")
    if private_path.exists() or private_path.is_symlink() or trust_path.exists() or trust_path.is_symlink():
        raise OwnerApprovalIdentityError("refusing to overwrite an existing owner identity file")

    private_key = Ed25519PrivateKey.generate()
    private_bytes = private_key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    public_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    salt = secrets.token_bytes(_SALT_BYTES)
    nonce = secrets.token_bytes(_NONCE_BYTES)
    aad = _MAGIC + b"\0" + owner_id.encode("utf-8") + b"\0" + signer_id.encode("utf-8")
    ciphertext = AESGCM(_derive(passphrase, salt)).encrypt(nonce, private_bytes, aad)
    encrypted_key = _MAGIC + salt + nonce + ciphertext

    current = (now or _now()).astimezone(timezone.utc)
    trust_store = {
        "schema_version": 2,
        "trusted_signers": {
            signer_id: {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(public_bytes).decode("ascii"),
                "status": "active",
                "not_before": (current - timedelta(minutes=5)).isoformat(),
                "not_after": (current + timedelta(days=365)).isoformat(),
            }
        },
    }
    trust_bytes = _canonical(trust_store)
    _write_exclusive(private_path, encrypted_key, 0o600)
    try:
        _write_exclusive(trust_path, trust_bytes, 0o600)
    except Exception:
        try:
            private_path.unlink()
        except OSError:
            pass
        raise
    return {
        "owner_id": owner_id,
        "signer_id": signer_id,
        "fingerprint": hashlib.sha256(public_bytes).hexdigest(),
        "private_key_path": str(private_path),
        "trust_store_path": str(trust_path),
    }


def _load_owner_private_key(
    *,
    owner_id: str,
    private_key_path: str | Path,
    trust_store_path: str | Path,
    passphrase: str,
) -> Ed25519PrivateKey:
    signer_id = _signer_id(owner_id)
    private_path = Path(private_key_path).expanduser()
    if private_path.is_symlink() or not private_path.is_file():
        raise OwnerApprovalIdentityError("owner private key must be a regular non-symlink file")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(private_path, flags)
    except OSError as error:
        raise OwnerApprovalIdentityError("owner private key cannot be opened safely") from error
    with os.fdopen(fd, "rb") as handle:
        metadata = os.fstat(handle.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise OwnerApprovalIdentityError("owner private key must be a regular file")
        if hasattr(os, "geteuid") and metadata.st_uid != os.geteuid():
            raise OwnerApprovalIdentityError("owner private key must be owned by the current user")
        if stat.S_IMODE(metadata.st_mode) & 0o077:
            raise OwnerApprovalIdentityError("owner private key must be mode 0600")
        if metadata.st_size != len(_MAGIC) + _SALT_BYTES + _NONCE_BYTES + _PRIVATE_BYTES + 16:
            raise OwnerApprovalIdentityError("owner private key has an invalid size")
        content = handle.read()
    if not content.startswith(_MAGIC):
        raise OwnerApprovalIdentityError("owner private key format is invalid")
    offset = len(_MAGIC)
    salt = content[offset : offset + _SALT_BYTES]
    nonce_start = offset + _SALT_BYTES
    nonce = content[nonce_start : nonce_start + _NONCE_BYTES]
    ciphertext = content[nonce_start + _NONCE_BYTES :]
    aad = _MAGIC + b"\0" + owner_id.encode("utf-8") + b"\0" + signer_id.encode("utf-8")
    try:
        raw = AESGCM(_derive(passphrase, salt)).decrypt(nonce, ciphertext, aad)
    except Exception as error:
        raise OwnerApprovalIdentityError("owner private key could not be unlocked") from error
    if len(raw) != _PRIVATE_BYTES:
        raise OwnerApprovalIdentityError("owner private key payload is invalid")
    try:
        trust = load_principal_trust_store(trust_store_path)
        public = trust.public_key_for(signer_id)
    except (OSError, ValueError, KeyError, TypeError, SandboxProofError) as error:
        raise OwnerApprovalIdentityError("owner trust store is missing the expected signer") from error
    if public is None:
        raise OwnerApprovalIdentityError("owner trust store is missing the expected signer")
    private_key = Ed25519PrivateKey.from_private_bytes(raw)
    derived_public = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    if public != derived_public:
        raise OwnerApprovalIdentityError("owner private key does not match the active trust-store key")
    return private_key


def sign_approval_decision(
    *,
    owner_id: str,
    private_key_path: str | Path,
    trust_store_path: str | Path,
    passphrase: str,
    approval_id: str,
    action: str,
    subject_digest: str,
    scope: dict[str, Any],
    decision: str,
    expected_version: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    binding_digest = approval_decision_binding_digest(
        approval_id=approval_id,
        action=action,
        subject_digest=subject_digest,
        scope=scope,
        decision=decision,
        expected_version=expected_version,
    )
    private_key = _load_owner_private_key(
        owner_id=owner_id,
        private_key_path=private_key_path,
        trust_store_path=trust_store_path,
        passphrase=passphrase,
    )
    current = (now or _now()).astimezone(timezone.utc)
    issued = current.isoformat()
    expires = (current + timedelta(minutes=5)).isoformat()
    manifest = build_principal_attestation(
        issuer=_ISSUER,
        subject_id=owner_id,
        roles=[_ROLE],
        authn_context=_AUTHN_CONTEXT,
        assurance_level=_ASSURANCE,
        signer_id=_signer_id(owner_id),
        issued_at=issued,
        expires_at=expires,
        audience=_AUDIENCE,
        session_binding_digest=binding_digest,
        assertion_id=str(uuid.uuid4()),
    )
    signature = private_key.sign(principal_attestation_signing_payload(manifest))
    return finalize_principal_attestation(manifest, signature=signature)


def verify_owner_approval_assertion(
    manifest: dict[str, Any],
    *,
    owner_id: str,
    trust_store_path: str | Path,
    expected_binding_digest: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    signer_id = _signer_id(owner_id)
    if not isinstance(manifest, dict):
        raise OwnerApprovalIdentityError("owner assertion must be an object")
    attestation = manifest.get("attestation")
    if not isinstance(attestation, dict):
        raise OwnerApprovalIdentityError("owner assertion signature metadata is missing")
    if not isinstance(expected_binding_digest, str) or not _HEX.fullmatch(expected_binding_digest):
        raise OwnerApprovalIdentityError("expected approval binding digest is invalid")
    if (
        manifest.get("issuer") != _ISSUER
        or manifest.get("subject_id") != owner_id
        or manifest.get("roles") != [_ROLE]
        or manifest.get("authn_context") != _AUTHN_CONTEXT
        or manifest.get("assurance_level") != _ASSURANCE
        or manifest.get("audience") != _AUDIENCE
        or manifest.get("session_binding_digest") != expected_binding_digest
        or attestation.get("signer_id") != signer_id
    ):
        raise OwnerApprovalIdentityError("owner assertion claims do not match the approval decision")
    current = (now or _now()).astimezone(timezone.utc)
    issued = _timestamp(manifest.get("issued_at"), "issued_at")
    expires = _timestamp(manifest.get("expires_at"), "expires_at")
    if issued > current + timedelta(seconds=30) or expires <= current:
        raise OwnerApprovalIdentityError("owner assertion is not currently valid")
    if expires <= issued or expires - issued > timedelta(minutes=5):
        raise OwnerApprovalIdentityError("owner assertion validity window is invalid")
    if not isinstance(manifest.get("assertion_id"), str) or not _OWNER_ID.fullmatch(manifest["assertion_id"]):
        raise OwnerApprovalIdentityError("owner assertion ID is invalid")
    try:
        principal_attestation_signing_payload(manifest)
        signature = base64.b64decode(attestation.get("signature", ""), validate=True)
        if len(signature) != 64 or hashlib.sha256(signature).hexdigest() != attestation.get("signature_digest"):
            raise OwnerApprovalIdentityError("owner assertion signature digest is invalid")
        unsigned_manifest = dict(manifest)
        report_digest = unsigned_manifest.pop("report_digest", None)
        expected_report_digest = hashlib.sha256(_canonical(unsigned_manifest)).hexdigest()
        if report_digest != expected_report_digest:
            raise OwnerApprovalIdentityError("owner assertion report digest is invalid")
        trust = load_principal_trust_store(trust_store_path, now=current)
        if trust.public_key_for(signer_id) is None or trust(manifest) is not True:
            raise OwnerApprovalIdentityError("owner assertion signature is not trusted")
    except (OSError, TypeError, KeyError, SandboxProofError, PrincipalAttestationError) as error:
        raise OwnerApprovalIdentityError("owner assertion trust verification failed") from error
    unsigned = dict(manifest)
    unsigned.pop("report_digest", None)
    claims_digest = hashlib.sha256(_canonical(unsigned)).hexdigest()
    return {
        "issuer": _ISSUER,
        "subject_id": owner_id,
        "roles": [_ROLE],
        "authn_context": _AUTHN_CONTEXT,
        "assurance_level": _ASSURANCE,
        "signer_id": signer_id,
        "claims_digest": claims_digest,
        "identity_kind": "local_owner_attested",
        "assertion_id": manifest["assertion_id"],
        "audience": _AUDIENCE,
        "session_binding_digest": expected_binding_digest,
        "manifest": manifest,
    }



def owner_identity_status(
    *,
    owner_id: str,
    private_key_path: str | Path,
    trust_store_path: str | Path,
) -> dict[str, Any]:
    signer_id = _signer_id(owner_id)
    private_path = Path(private_key_path).expanduser()
    if private_path.is_symlink() or not private_path.is_file():
        raise OwnerApprovalIdentityError("owner private key is missing or unsafe")
    metadata = private_path.stat()
    if hasattr(os, "geteuid") and metadata.st_uid != os.geteuid():
        raise OwnerApprovalIdentityError("owner private key must be owned by the current user")
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise OwnerApprovalIdentityError("owner private key must be mode 0600")
    try:
        trust = load_principal_trust_store(trust_store_path)
        public = trust.public_key_for(signer_id)
    except (OSError, TypeError, ValueError, SandboxProofError) as error:
        raise OwnerApprovalIdentityError("owner trust store is invalid or unavailable") from error
    if public is None:
        raise OwnerApprovalIdentityError("owner trust store has no active key for this owner")
    return {
        "owner_id": owner_id,
        "signer_id": signer_id,
        "private_key_present": True,
        "private_key_mode": oct(stat.S_IMODE(metadata.st_mode)),
        "trust_store": "valid",
        "public_key_fingerprint": hashlib.sha256(public).hexdigest(),
        "passphrase_verification": "not_checked",
    }
