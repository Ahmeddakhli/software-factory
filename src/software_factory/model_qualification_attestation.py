"""Independent Ed25519 qualification of one model for the model gateway.

A reviewer signs the exact qualification record the router will present
(model, provider, qualification digest, task types, classifications, limits,
estimated cost) bound to one adapter digest. Owner keys never qualify a model.
No keys are generated here and nothing is invoked.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from software_factory.provider_adapter_attestation import (
    _HEX,
    ProviderAdapterAttestationGate,
    ProviderAdapterQualificationError,
    _parse_timestamp,
    _decode_signature,
)
from software_factory.review_package import verify_review_package
from software_factory.sandbox import SandboxProofError, attestation_signing_payload, load_attestation_trust_store

_MANIFEST_KEYS = {
    "schema_version", "adapter_digest", "package_digest", "model_version", "claim", "issued_at", "expires_at", "attestation", "report_digest",
}
_CLAIM_KEYS = {
    "model_id", "provider_id", "is_local", "qualification_digest", "host_fingerprint",
    "supported_task_types", "quality_score", "max_context_tokens", "min_cpu_cores", "min_ram_mb",
    "min_vram_mb", "required_accelerator", "estimated_latency_ms", "eligible_classifications",
    "supports_source_code", "estimated_cost_microusd",
}
_SIGNER = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _normalize_claim(claim: Any) -> dict[str, Any]:
    if not isinstance(claim, dict) or set(claim) != _CLAIM_KEYS:
        raise ValueError("model qualification claim must contain exactly the router record keys")
    out = dict(claim)
    for key in ("supported_task_types", "eligible_classifications"):
        if not isinstance(out[key], (list, tuple)) or not out[key]:
            raise ValueError(f"{key} must be a non-empty list")
        out[key] = sorted(out[key])
    if not isinstance(out["qualification_digest"], str) or not _HEX.fullmatch(out["qualification_digest"]):
        raise ValueError("qualification_digest must be a lowercase SHA-256 digest")
    return out


def build_model_qualification_manifest(
    *, adapter_digest: str, package_digest: str, model_version: str, claim: dict[str, Any], signer_id: str, issued_at: str, expires_at: str
) -> dict[str, Any]:
    """Build an unsigned manifest for an independent reviewer to sign."""
    if not isinstance(adapter_digest, str) or not _HEX.fullmatch(adapter_digest):
        raise ValueError("adapter_digest must be a lowercase SHA-256 digest")
    if not isinstance(package_digest, str) or not _HEX.fullmatch(package_digest):
        raise ValueError("package_digest must be the SHA-256 of the reviewed SHA256SUMS file")
    if not isinstance(model_version, str) or not _SIGNER.fullmatch(model_version):
        raise ValueError("model_version must be the exact provider-reported version string")
    if not isinstance(signer_id, str) or not _SIGNER.fullmatch(signer_id):
        raise ValueError("signer_id must be a safe identifier")
    issued, expires = _parse_timestamp(issued_at), _parse_timestamp(expires_at)
    if expires <= issued or expires - issued > timedelta(days=90):
        raise ValueError("manifest validity must be positive and no longer than 90 days")
    return {
        "schema_version": 1,
        "adapter_digest": adapter_digest,
        "package_digest": package_digest,
        "model_version": model_version,
        "claim": _normalize_claim(claim),
        "issued_at": issued_at,
        "expires_at": expires_at,
        "attestation": {
            "status": "approved", "signer_id": signer_id, "algorithm": "Ed25519",
            "signature": "", "signature_digest": hashlib.sha256(b"").hexdigest(),
        },
        "report_digest": "0" * 64,
    }


def model_qualification_signing_payload(manifest: dict[str, Any]) -> bytes:
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
        raise ValueError("model qualification manifest schema is invalid")
    return attestation_signing_payload(manifest)


def finalize_model_qualification_manifest(manifest: dict[str, Any], *, signature: bytes) -> dict[str, Any]:
    if not isinstance(signature, bytes) or len(signature) != 64:
        raise ValueError("Ed25519 signature must contain exactly 64 bytes")
    model_qualification_signing_payload(manifest)
    done = dict(manifest)
    done["attestation"] = {**manifest["attestation"],
                           "signature": base64.b64encode(signature).decode("ascii"),
                           "signature_digest": hashlib.sha256(signature).hexdigest()}
    unsigned = dict(done)
    unsigned.pop("report_digest", None)
    done["report_digest"] = hashlib.sha256(_canonical(unsigned)).hexdigest()
    return done


class ModelQualificationAttestationGate(ProviderAdapterAttestationGate):
    """`qualification_verifier` for the router: True only for an exact, fresh, independently signed record."""

    def __init__(self, *, adapter_digest: str, model_version: str, maximum_manifest_age_days: int = 30,
                 **kwargs: Any) -> None:
        if not isinstance(model_version, str) or not _SIGNER.fullmatch(model_version):
            raise ValueError("model_version must be configured by the owner")
        self.model_version = model_version
        if not isinstance(adapter_digest, str) or not _HEX.fullmatch(adapter_digest):
            raise ValueError("adapter_digest must be a lowercase SHA-256 digest")
        super().__init__(maximum_manifest_age_days=maximum_manifest_age_days, **kwargs)
        self.adapter_digest = adapter_digest

    def __call__(self, record: dict[str, Any]) -> bool:
        try:
            if not isinstance(record, dict) or set(record) != _CLAIM_KEYS:
                return False
            manifest = self._load_manifest(_MANIFEST_KEYS)
            self._validate(manifest, _normalize_claim(record))
            trust = load_attestation_trust_store(self.trust_store_path)
            if not self._signer_is_independent(trust, manifest["attestation"]["signer_id"]):
                return False
            verify_review_package(
                self.package, package_digest=manifest["package_digest"], adapter_digest=self.adapter_digest
            )
            return trust(manifest) is True
        except (OSError, ValueError, TypeError, KeyError, SandboxProofError):
            return False

    def _validate(self, manifest: dict[str, Any], record: dict[str, Any]) -> None:
        if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
            raise ProviderAdapterQualificationError("unsupported manifest version")
        if not isinstance(manifest["package_digest"], str) or not _HEX.fullmatch(manifest["package_digest"]):
            raise ProviderAdapterQualificationError("package_digest is invalid")
        if manifest["model_version"] != self.model_version:
            raise ProviderAdapterQualificationError("manifest is bound to a different model version")
        if manifest["adapter_digest"] != self.adapter_digest:
            raise ProviderAdapterQualificationError("manifest is bound to a different adapter digest")
        if _normalize_claim(manifest["claim"]) != record or record["is_local"] is not False:
            raise ProviderAdapterQualificationError("manifest does not match the exact model record")
        att = manifest["attestation"]
        if (
            not isinstance(att, dict) or set(att) != {"status", "signer_id", "algorithm", "signature", "signature_digest"}
            or att["status"] != "approved" or att["algorithm"] != "Ed25519"
            or not isinstance(att["signer_id"], str) or not _SIGNER.fullmatch(att["signer_id"])
            or not isinstance(att["signature_digest"], str)
            or hashlib.sha256(_decode_signature(att["signature"])).hexdigest() != att["signature_digest"]
        ):
            raise ProviderAdapterQualificationError("attestation metadata is invalid")
        unsigned = dict(manifest)
        digest = unsigned.pop("report_digest")
        if not isinstance(digest, str) or hashlib.sha256(_canonical(unsigned)).hexdigest() != digest:
            raise ProviderAdapterQualificationError("manifest digest mismatch")
        issued, expires = _parse_timestamp(manifest["issued_at"]), _parse_timestamp(manifest["expires_at"])
        now = datetime.now(timezone.utc)
        if (issued > now + timedelta(minutes=5) or expires <= now or expires <= issued
                or expires - issued > timedelta(days=self.maximum_manifest_age_days)):
            raise ProviderAdapterQualificationError("model qualification is expired or outside its validity window")
