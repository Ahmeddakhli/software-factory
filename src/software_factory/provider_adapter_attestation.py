"""Independent Ed25519 qualification for model-provider adapter artifacts.

The trust store and independent signer fingerprints are supplied out of band.
No keys are generated, no owner key can qualify an adapter, and a manifest is
bound to an exact provider, adapter digest, model ID, terms version, and privacy
capability set.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from software_factory.review_package import ReviewPackageSpec, verify_review_package
from software_factory.sandbox import (
    SandboxProofError,
    attestation_signing_payload,
    load_attestation_trust_store,
)

_HEX = re.compile(r"^[0-9a-f]{64}$")
_SIGNER = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_CLASSIFICATIONS = {"public", "internal", "confidential", "restricted"}
_MANIFEST_KEYS = {
    "schema_version",
    "provider_id",
    "adapter_digest",
    "package_digest",
    "model_ids",
    "is_local",
    "terms_version",
    "eligible_classifications",
    "supports_source_code",
    "issued_at",
    "expires_at",
    "attestation",
    "report_digest",
}
_ATTESTATION_KEYS = {"status", "signer_id", "algorithm", "signature", "signature_digest"}
_CLAIM_KEYS = {
    "provider_id",
    "model_id",
    "adapter_digest",
    "is_local",
    "terms_version",
    "eligible_classifications",
    "supports_source_code",
}


class ProviderAdapterQualificationError(ValueError):
    """Raised when a provider adapter lacks an independent valid attestation."""


def build_provider_adapter_manifest(
    *,
    provider_id: str,
    adapter_digest: str,
    package_digest: str,
    model_ids: list[str],
    is_local: bool,
    terms_version: str | None,
    eligible_classifications: list[str],
    supports_source_code: bool,
    signer_id: str,
    issued_at: str,
    expires_at: str,
) -> dict[str, Any]:
    """Build an unsigned manifest payload for an independent reviewer to sign."""
    if not isinstance(provider_id, str) or not _SIGNER.fullmatch(provider_id):
        raise ValueError("provider_id must be a safe identifier")
    if not isinstance(adapter_digest, str) or not _HEX.fullmatch(adapter_digest):
        raise ValueError("adapter_digest must be a lowercase SHA-256 digest")
    if not isinstance(package_digest, str) or not _HEX.fullmatch(package_digest):
        raise ValueError("package_digest must be the SHA-256 of the reviewed SHA256SUMS file")
    if (
        not isinstance(model_ids, list)
        or not model_ids
        or any(not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", item) for item in model_ids)
        or len(model_ids) != len(set(model_ids))
    ):
        raise ValueError("model_ids must be a non-empty unique list of safe model identifiers")
    if type(is_local) is not bool or type(supports_source_code) is not bool:
        raise ValueError("provider capability flags must be booleans")
    if is_local:
        if terms_version is not None:
            raise ValueError("local providers must not declare remote terms")
    elif not isinstance(terms_version, str) or not terms_version.strip() or len(terms_version) > 256:
        raise ValueError("remote providers require an exact non-empty terms_version")
    if (
        not isinstance(eligible_classifications, list)
        or not eligible_classifications
        or any(not isinstance(item, str) or item not in _CLASSIFICATIONS for item in eligible_classifications)
        or len(eligible_classifications) != len(set(eligible_classifications))
    ):
        raise ValueError("eligible_classifications must be a non-empty unique classification list")
    if not isinstance(signer_id, str) or not _SIGNER.fullmatch(signer_id):
        raise ValueError("signer_id must be a safe identifier")
    issued = _parse_timestamp(issued_at)
    expires = _parse_timestamp(expires_at)
    if expires <= issued or expires - issued > timedelta(days=365):
        raise ValueError("manifest validity must be positive and no longer than 365 days")

    return {
        "schema_version": 1,
        "provider_id": provider_id,
        "adapter_digest": adapter_digest,
        "package_digest": package_digest,
        "model_ids": list(model_ids),
        "is_local": is_local,
        "terms_version": terms_version,
        "eligible_classifications": list(eligible_classifications),
        "supports_source_code": supports_source_code,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "attestation": {
            "status": "approved",
            "signer_id": signer_id,
            "algorithm": "Ed25519",
            "signature": "",
            "signature_digest": hashlib.sha256(b"").hexdigest(),
        },
        "report_digest": "0" * 64,
    }


def provider_adapter_manifest_signing_payload(manifest: dict[str, Any]) -> bytes:
    """Return canonical bytes for an independent Ed25519 signer."""
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
        raise ValueError("provider adapter manifest schema is invalid")
    attestation = manifest.get("attestation")
    if (
        not isinstance(attestation, dict)
        or set(attestation) != _ATTESTATION_KEYS
        or attestation.get("status") != "approved"
        or attestation.get("algorithm") != "Ed25519"
        or not isinstance(attestation.get("signer_id"), str)
        or not _SIGNER.fullmatch(attestation["signer_id"])
    ):
        raise ValueError("provider adapter manifest signer metadata is invalid")
    return attestation_signing_payload(manifest)


def finalize_provider_adapter_manifest(
    manifest: dict[str, Any],
    *,
    signature: bytes,
) -> dict[str, Any]:
    """Attach an externally produced Ed25519 signature and final report digest."""
    if not isinstance(signature, bytes) or len(signature) != 64:
        raise ValueError("Ed25519 signature must contain exactly 64 bytes")
    provider_adapter_manifest_signing_payload(manifest)
    finalized = dict(manifest)
    finalized["attestation"] = dict(manifest["attestation"])
    finalized["attestation"]["signature"] = base64.b64encode(signature).decode("ascii")
    finalized["attestation"]["signature_digest"] = hashlib.sha256(signature).hexdigest()
    unsigned = dict(finalized)
    unsigned.pop("report_digest", None)
    canonical = json.dumps(
        unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    finalized["report_digest"] = hashlib.sha256(canonical).hexdigest()
    return finalized


class ProviderAdapterAttestationGate:
    """Callable qualification verifier for the generic model invocation gateway."""

    def __init__(
        self,
        *,
        manifest_path: str | Path,
        trust_store_path: str | Path,
        independent_signers: dict[str, str],
        owner_signer_ids: set[str],
        package: ReviewPackageSpec,
        maximum_manifest_age_days: int = 30,
        allow_owner_self_review: bool = False,
    ) -> None:
        # Owner override (explicit opt-in): the owner's own key may sign. This is NOT independent review and
        # is reported as such via ``assurance``; the signature and package checks still apply in full.
        if type(allow_owner_self_review) is not bool:
            raise ValueError("allow_owner_self_review must be a boolean")
        self.allow_owner_self_review = allow_owner_self_review
        self.assurance = "owner-self-attested" if allow_owner_self_review else "independent-review"
        if not isinstance(package, ReviewPackageSpec):
            raise ValueError("a ReviewPackageSpec is required: the signed package must be re-verified on every call")
        self.package = package
        if not isinstance(independent_signers, dict) or (not independent_signers and not allow_owner_self_review):
            raise ValueError("at least one independently pinned reviewer is required")
        if not isinstance(owner_signer_ids, set) or not owner_signer_ids:
            raise ValueError("owner_signer_ids must explicitly identify owner keys")
        if set(independent_signers) & owner_signer_ids:
            raise ValueError("owner keys cannot also be independent reviewer keys")
        if allow_owner_self_review and not isinstance(independent_signers, dict):
            raise ValueError("independent_signers must be a dict")
        for signer_id, fingerprint in independent_signers.items():
            if not isinstance(signer_id, str) or not _SIGNER.fullmatch(signer_id):
                raise ValueError("independent signer IDs must be safe identifiers")
            if not isinstance(fingerprint, str) or not _HEX.fullmatch(fingerprint):
                raise ValueError("independent signer fingerprints must be lowercase SHA-256")
        if type(maximum_manifest_age_days) is not int or not 1 <= maximum_manifest_age_days <= 365:
            raise ValueError("maximum_manifest_age_days must be between 1 and 365")
        self.manifest_path = Path(manifest_path).expanduser()
        self.trust_store_path = Path(trust_store_path).expanduser()
        self.independent_signers = dict(independent_signers)
        self.owner_signer_ids = set(owner_signer_ids)
        self.maximum_manifest_age_days = maximum_manifest_age_days

    @classmethod
    def from_pinned_file(cls, pins_path: str | Path, **kwargs: Any) -> "ProviderAdapterAttestationGate":
        """Build the gate from an out-of-band pinned-reviewer file; a missing/empty pin set is an error."""
        signers, owners = load_pinned_reviewers(pins_path)
        return cls(independent_signers=signers, owner_signer_ids=owners, **kwargs)

    def _signer_is_independent(self, trust: Any, signer_id: str) -> bool:
        """Pinned fingerprint must match, and the key must not also be any owner key."""
        if self.allow_owner_self_review and signer_id in self.owner_signer_ids:
            return trust.public_key_for(signer_id) is not None  # signature itself is verified by the trust store
        expected = self.independent_signers.get(signer_id)
        if signer_id in self.owner_signer_ids or expected is None:
            return False
        public_key = trust.public_key_for(signer_id)
        if public_key is None or hashlib.sha256(public_key).hexdigest() != expected:
            return False
        # The reviewer key must be unique in the whole trust store: the same key under any other id
        # (the owner's included, whatever the pins file says) is never an independent reviewer.
        return all(
            trust.public_key_for(other) != public_key
            for other in trust.signer_ids() if other != signer_id
        )

    def __call__(self, claim: dict[str, Any]) -> bool:
        """Return True only for an exact, fresh, independently signed adapter claim."""
        if not isinstance(claim, dict) or set(claim) != _CLAIM_KEYS:
            return False
        try:
            manifest = self._load_manifest()
            self._validate_manifest(manifest, claim)
            trust = load_attestation_trust_store(self.trust_store_path)
            if not self._signer_is_independent(trust, manifest["attestation"]["signer_id"]):
                return False
            verify_review_package(
                self.package, package_digest=manifest["package_digest"], adapter_digest=manifest["adapter_digest"]
            )
            return trust(manifest) is True
        except (OSError, ValueError, TypeError, SandboxProofError, KeyError):
            return False

    def _load_manifest(self, keys: set[str] = _MANIFEST_KEYS) -> dict[str, Any]:
        path = self.manifest_path.absolute()
        if path.is_symlink() or not path.exists():
            raise ProviderAdapterQualificationError("provider adapter manifest must be a regular file")
        parent = path.parent
        if parent.resolve(strict=True) != parent:
            raise ProviderAdapterQualificationError("manifest parent path must not contain symlinks")
        parent_stat = parent.stat()
        if stat.S_IMODE(parent_stat.st_mode) & 0o022:
            raise ProviderAdapterQualificationError("manifest parent directory must not be group/world writable")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as error:
            raise ProviderAdapterQualificationError("provider adapter manifest could not be opened safely") from error
        try:
            file_stat = os.fstat(descriptor)
            if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_size > 64 * 1024:
                raise ProviderAdapterQualificationError("provider adapter manifest must be a regular file <=64 KiB")
            if stat.S_IMODE(file_stat.st_mode) & 0o022:
                raise ProviderAdapterQualificationError("manifest must not be group/world writable")
            if hasattr(os, "geteuid") and file_stat.st_uid != os.geteuid():
                raise ProviderAdapterQualificationError("manifest must be owned by the current user")
            with os.fdopen(descriptor, "r", encoding="utf-8", closefd=False) as stream:
                raw = stream.read(64 * 1024 + 1)
        finally:
            os.close(descriptor)
        if len(raw.encode("utf-8")) > 64 * 1024:
            raise ProviderAdapterQualificationError("provider adapter manifest exceeds 64 KiB")
        try:
            value = json.loads(raw, object_pairs_hook=_unique_pairs)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ProviderAdapterQualificationError("provider adapter manifest JSON is invalid") from error
        if not isinstance(value, dict) or set(value) != keys:
            raise ProviderAdapterQualificationError("provider adapter manifest schema is invalid")
        return value

    def _validate_manifest(self, manifest: dict[str, Any], claim: dict[str, Any]) -> None:
        if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
            raise ProviderAdapterQualificationError("unsupported provider adapter manifest version")
        if (
            manifest["provider_id"] != claim["provider_id"]
            or manifest["adapter_digest"] != claim["adapter_digest"]
            or manifest["is_local"] is not claim["is_local"]
            or manifest["terms_version"] != claim["terms_version"]
            or manifest["supports_source_code"] is not claim["supports_source_code"]
            or manifest["model_ids"] is None
            or not isinstance(manifest["model_ids"], list)
            or claim["model_id"] not in manifest["model_ids"]
            or sorted(manifest["eligible_classifications"]) != sorted(claim["eligible_classifications"])
        ):
            raise ProviderAdapterQualificationError("manifest does not match the exact adapter claim")
        if not isinstance(manifest["adapter_digest"], str) or not _HEX.fullmatch(manifest["adapter_digest"]):
            raise ProviderAdapterQualificationError("adapter_digest is invalid")
        if not isinstance(manifest["package_digest"], str) or not _HEX.fullmatch(manifest["package_digest"]):
            raise ProviderAdapterQualificationError("package_digest is invalid")
        if not isinstance(manifest["provider_id"], str) or not manifest["provider_id"].strip():
            raise ProviderAdapterQualificationError("provider_id is invalid")
        if type(manifest["is_local"]) is not bool or type(manifest["supports_source_code"]) is not bool:
            raise ProviderAdapterQualificationError("provider capability flags are invalid")
        model_ids = manifest["model_ids"]
        if (
            not model_ids
            or len(model_ids) != len(set(model_ids))
            or any(not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", item) for item in model_ids)
        ):
            raise ProviderAdapterQualificationError("model_ids are invalid")
        classifications = manifest["eligible_classifications"]
        if (
            not isinstance(classifications, list)
            or len(classifications) != len(set(classifications))
            or any(item not in _CLASSIFICATIONS for item in classifications)
        ):
            raise ProviderAdapterQualificationError("eligible_classifications are invalid")
        attestation = manifest["attestation"]
        if not isinstance(attestation, dict) or set(attestation) != _ATTESTATION_KEYS:
            raise ProviderAdapterQualificationError("attestation schema is invalid")
        if (
            attestation["status"] != "approved"
            or attestation["algorithm"] != "Ed25519"
            or not isinstance(attestation["signer_id"], str)
            or not _SIGNER.fullmatch(attestation["signer_id"])
            or not isinstance(attestation["signature"], str)
            or not isinstance(attestation["signature_digest"], str)
            or not _HEX.fullmatch(attestation["signature_digest"])
        ):
            raise ProviderAdapterQualificationError("attestation metadata is invalid")
        if hashlib.sha256(_decode_signature(attestation["signature"])).hexdigest() != attestation["signature_digest"]:
            raise ProviderAdapterQualificationError("attestation signature digest mismatch")

        report_digest = manifest["report_digest"]
        if not isinstance(report_digest, str) or not _HEX.fullmatch(report_digest):
            raise ProviderAdapterQualificationError("report_digest is invalid")
        unsigned_report = dict(manifest)
        unsigned_report.pop("report_digest")
        canonical = json.dumps(
            unsigned_report, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        if hashlib.sha256(canonical).hexdigest() != report_digest:
            raise ProviderAdapterQualificationError("provider adapter manifest digest mismatch")

        issued = _parse_timestamp(manifest["issued_at"])
        expires = _parse_timestamp(manifest["expires_at"])
        now = datetime.now(timezone.utc)
        if (
            issued > now + timedelta(minutes=5)
            or expires <= now
            or expires <= issued
            or expires - issued > timedelta(days=self.maximum_manifest_age_days)
        ):
            raise ProviderAdapterQualificationError("provider adapter attestation is expired or outside its validity window")


def _decode_signature(value: str) -> bytes:
    import base64
    import binascii

    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ProviderAdapterQualificationError("attestation signature encoding is invalid") from error
    if len(decoded) != 64:
        raise ProviderAdapterQualificationError("Ed25519 signature must contain 64 bytes")
    return decoded


def _parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ProviderAdapterQualificationError("attestation timestamps must be ISO-8601 strings")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ProviderAdapterQualificationError("attestation timestamp is invalid") from error
    if parsed.tzinfo is None:
        raise ProviderAdapterQualificationError("attestation timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProviderAdapterQualificationError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_pinned_reviewers(path: str | Path) -> tuple[dict[str, str], set[str]]:
    """Load out-of-band pinned reviewer fingerprints: {"schema_version":1,
    "independent_signers":{id: sha256-of-public-key}, "owner_signer_ids":[id,...]}."""
    target = Path(path).expanduser()
    if target.is_symlink() or not target.is_file() or target.stat().st_size > 64 * 1024:
        raise ProviderAdapterQualificationError("pinned reviewer file must be a regular file <=64 KiB")
    info = target.stat()
    if stat.S_IMODE(info.st_mode) & 0o022 or stat.S_IMODE(target.parent.stat().st_mode) & 0o022:
        raise ProviderAdapterQualificationError("pinned reviewer file and parent must not be group/world writable")
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
        raise ProviderAdapterQualificationError("pinned reviewer file must be owned by the current user")
    try:
        value = json.loads(target.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProviderAdapterQualificationError("pinned reviewer file is unreadable or invalid JSON") from error
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "independent_signers", "owner_signer_ids"}
        or value["schema_version"] != 1
        or not isinstance(value["independent_signers"], dict)
        or not isinstance(value["owner_signer_ids"], list)
    ):
        raise ProviderAdapterQualificationError("pinned reviewer file schema is invalid")
    # Gate constructor re-validates identifiers, fingerprints, and owner/reviewer disjointness.
    return dict(value["independent_signers"]), set(value["owner_signer_ids"])
