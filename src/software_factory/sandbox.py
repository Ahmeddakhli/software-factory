"""Host fingerprint and fail-closed sandbox proof report validation.

This module does not execute project or Worker code. The namespace preflight only
runs fixed /bin/true probes defined in scripts/diagnostics/sandbox_preflight.py.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import platform
import re
import shutil
import stat
from pathlib import Path
from typing import Any, Callable

from scripts.diagnostics.sandbox_preflight import build_preflight

SCHEMA_VERSION = 2
PROOF_SUITE_VERSION = "0.2.0"
REQUIRED_CHECKS = (
    "filesystem_isolation",
    "workspace_write_boundary",
    "process_namespace",
    "resource_limits",
    "network_egress_denied",
    "policy_integrity",
    "verifier_integrity",
    "cleanup",
)
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class SandboxProofError(ValueError):
    """Raised when a sandbox proof report is malformed or inconsistent."""


def proof_suite_digest() -> str:
    material = {
        "version": PROOF_SUITE_VERSION,
        "required_checks": list(REQUIRED_CHECKS),
    }
    return hashlib.sha256(_canonical(material)).hexdigest()


def collect_host_fingerprint() -> dict[str, Any]:
    """Read coarse host capabilities without spawning commands or changing state."""
    namespaces: dict[str, bool] = {}
    if platform.system() == "Linux":
        namespace_root = Path("/proc/self/ns")
        for name in ("user", "mnt", "pid", "net", "ipc", "uts", "cgroup"):
            namespaces[name] = (namespace_root / name).exists()
    cgroup_v2 = Path("/sys/fs/cgroup/cgroup.controllers").is_file()
    seccomp_mode = None
    capabilities_present = False
    status_path = Path("/proc/self/status")
    if status_path.is_file():
        try:
            status_text = status_path.read_text(encoding="utf-8", errors="replace")
            seccomp_match = re.search(r"^Seccomp:\s*(\d+)\s*$", status_text, re.MULTILINE)
            cap_match = re.search(r"^CapEff:\s*([0-9a-fA-F]+)\s*$", status_text, re.MULTILINE)
            seccomp_mode = int(seccomp_match.group(1)) if seccomp_match else None
            capabilities_present = bool(int(cap_match.group(1), 16)) if cap_match else False
        except OSError:
            pass

    tools = {
        name: shutil.which(name) is not None
        for name in ("unshare", "bwrap", "firejail", "nsjail")
    }
    facts = {
        "os": platform.system(),
        "kernel_release": platform.release(),
        "architecture": platform.machine(),
        "python_major_minor": f"{platform.python_version_tuple()[0]}.{platform.python_version_tuple()[1]}",
        "cgroup_v2": cgroup_v2,
        "seccomp_mode": seccomp_mode,
        "effective_capabilities_present": capabilities_present,
        "namespaces": namespaces,
        "sandbox_tools_available": tools,
    }
    return {
        "facts": facts,
        "fingerprint": hashlib.sha256(_canonical(facts)).hexdigest(),
        "inspection_performed": True,
        "commands_executed": False,
        "host_settings_changed": False,
    }


def build_proof_report(
    *,
    adapter_id: str,
    host_fingerprint: str,
    checks: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if not isinstance(adapter_id, str) or not adapter_id.strip() or len(adapter_id) > 128:
        raise SandboxProofError("adapter_id must be a non-empty string of at most 128 characters")
    if not isinstance(host_fingerprint, str) or not _DIGEST.fullmatch(host_fingerprint):
        raise SandboxProofError("host_fingerprint must be a lowercase SHA-256 digest")
    if not isinstance(checks, dict) or set(checks) != set(REQUIRED_CHECKS):
        raise SandboxProofError("proof report must contain exactly the required isolation checks")

    normalized_checks: dict[str, dict[str, str]] = {}
    for name in REQUIRED_CHECKS:
        check = checks[name]
        if not isinstance(check, dict) or set(check) != {"status", "evidence_digest"}:
            raise SandboxProofError(f"check {name} must contain status and evidence_digest")
        if not isinstance(check["status"], str) or check["status"] not in {"Passed", "Failed", "NotRun"}:
            raise SandboxProofError(f"check {name} has an invalid status")
        if not isinstance(check["evidence_digest"], str) or not _DIGEST.fullmatch(check["evidence_digest"]):
            raise SandboxProofError(f"check {name} requires a lowercase SHA-256 evidence digest")
        normalized_checks[name] = {
            "status": check["status"],
            "evidence_digest": check["evidence_digest"],
        }

    checks_passed = all(item["status"] == "Passed" for item in normalized_checks.values())
    report = {
        "schema_version": SCHEMA_VERSION,
        "proof_suite_version": PROOF_SUITE_VERSION,
        "proof_suite_digest": proof_suite_digest(),
        "adapter_id": adapter_id.strip(),
        "host_fingerprint": host_fingerprint,
        "checks": normalized_checks,
        "checks_passed": checks_passed,
        "attestation": {
            "status": "missing",
            "signer_id": None,
            "algorithm": None,
            "signature": None,
            "signature_digest": None,
        },
        "qualification_status": "not_qualified",
        "untrusted_code_executed": False,
    }
    report["report_digest"] = hashlib.sha256(_canonical(report)).hexdigest()
    return report


def validate_proof_report(
    report: dict[str, Any],
    *,
    expected_host_fingerprint: str,
    attestation_verifier: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    if not isinstance(report, dict):
        raise SandboxProofError("proof report must be an object")
    expected_fields = {
        "schema_version", "proof_suite_version", "proof_suite_digest", "adapter_id",
        "host_fingerprint", "checks", "checks_passed", "attestation",
        "qualification_status", "untrusted_code_executed", "report_digest",
    }
    if set(report) != expected_fields:
        raise SandboxProofError("proof report contains missing or unknown fields")
    supplied_digest = report.get("report_digest")
    if not isinstance(supplied_digest, str) or not _DIGEST.fullmatch(supplied_digest):
        raise SandboxProofError("proof report digest is missing or invalid")
    unsigned = dict(report)
    unsigned.pop("report_digest", None)
    actual_digest = hashlib.sha256(_canonical(unsigned)).hexdigest()
    if actual_digest != supplied_digest:
        raise SandboxProofError("proof report digest mismatch")
    if type(report.get("schema_version")) is not int or report.get("schema_version") != SCHEMA_VERSION:
        raise SandboxProofError("unsupported proof report schema")
    if (
        report.get("proof_suite_version") != PROOF_SUITE_VERSION
        or report.get("proof_suite_digest") != proof_suite_digest()
    ):
        raise SandboxProofError("proof suite version or digest mismatch")
    if report.get("untrusted_code_executed") is not False:
        raise SandboxProofError("proof report cannot claim that untrusted code was executed")
    if report.get("host_fingerprint") != expected_host_fingerprint:
        return {
            "valid": False,
            "qualified": False,
            "reason": "host_fingerprint_mismatch",
            "qualification_status": "not_qualified",
        }
    adapter_id = report.get("adapter_id")
    if not isinstance(adapter_id, str) or not adapter_id.strip():
        raise SandboxProofError("proof report adapter_id is missing")
    checks = report.get("checks")
    if not isinstance(checks, dict) or set(checks) != set(REQUIRED_CHECKS):
        raise SandboxProofError("proof report is missing required checks")
    for name in REQUIRED_CHECKS:
        check = checks[name]
        if (
            not isinstance(check, dict)
            or set(check) != {"status", "evidence_digest"}
            or not isinstance(check.get("status"), str)
            or check["status"] not in {"Passed", "Failed", "NotRun"}
            or not isinstance(check.get("evidence_digest"), str)
            or not _DIGEST.fullmatch(check["evidence_digest"])
        ):
            raise SandboxProofError(f"proof report check {name} is malformed")
    checks_passed = all(checks[name]["status"] == "Passed" for name in REQUIRED_CHECKS)
    if report.get("checks_passed") is not checks_passed:
        raise SandboxProofError("proof report checks_passed summary does not match individual checks")
    if not checks_passed:
        return {
            "valid": True,
            "qualified": False,
            "reason": "one_or_more_isolation_checks_failed_or_not_run",
            "qualification_status": "not_qualified",
        }

    attestation = report.get("attestation")
    attestation_shape_valid = (
        isinstance(attestation, dict)
        and set(attestation) == {
            "status", "signer_id", "algorithm", "signature", "signature_digest"
        }
        and attestation.get("status") == "Verified"
        and isinstance(attestation.get("signer_id"), str)
        and bool(attestation["signer_id"].strip())
        and attestation.get("algorithm") == "Ed25519"
        and isinstance(attestation.get("signature"), str)
        and isinstance(attestation.get("signature_digest"), str)
        and _DIGEST.fullmatch(attestation["signature_digest"])
    )
    attested = False
    if attestation_shape_valid and attestation_verifier is not None:
        try:
            attested = attestation_verifier(report) is True
        except Exception:
            # A broken or unavailable trust service must never qualify a report.
            attested = False
    qualified = attested and report.get("qualification_status") == "qualified"
    reason = (
        "verified_attestation" if qualified
        else "report_qualification_status_mismatch" if attested
        else "trusted_attestation_missing"
    )
    return {
        "valid": True,
        "qualified": qualified,
        "reason": reason,
        "qualification_status": "qualified" if qualified else "not_qualified",
    }


def inspect_sandbox_environment() -> dict[str, Any]:
    host = collect_host_fingerprint()
    preflight = build_preflight()
    return {
        "host": host,
        "namespace_preflight": preflight,
        "qualification_status": "not_qualified",
        "worker_execution_enabled": False,
        "reason": "Namespace probes do not prove filesystem, process, resource, network, or integrity isolation.",
    }


def validate_report_file(
    report_path: str | Path,
    *,
    expected_host_fingerprint: str | None = None,
    attestation_verifier: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    path = Path(report_path).expanduser()
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise SandboxProofError("proof report must be a regular file no larger than 1 MiB")
    try:
        report = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object_pairs,
        )
    except json.JSONDecodeError as error:
        raise SandboxProofError(
            f"invalid proof report JSON at line {error.lineno}, column {error.colno}"
        ) from error
    except ValueError as error:
        raise SandboxProofError("invalid proof report JSON: duplicate or invalid object key") from error
    current_fingerprint = expected_host_fingerprint or collect_host_fingerprint()["fingerprint"]
    return validate_proof_report(
        report,
        expected_host_fingerprint=current_fingerprint,
        attestation_verifier=attestation_verifier,
    )


def sandbox_status() -> dict[str, Any]:
    return {
        "qualification_status": "not_qualified",
        "worker_execution_enabled": False,
        "required_checks": list(REQUIRED_CHECKS),
        "proof_suite_version": PROOF_SUITE_VERSION,
        "trusted_attestation": "ed25519_verifier_available_requires_out_of_band_pinned_trust_store",
        "current_codespaces_namespace_preflight": "not_qualified",
        "untrusted_project_code_executed": False,
    }


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")



def attestation_signing_payload(report: dict[str, Any]) -> bytes:
    """Return the canonical report payload an independent Ed25519 signer must sign."""
    if not isinstance(report, dict):
        raise SandboxProofError("attestation payload requires a proof report object")
    unsigned = dict(report)
    unsigned.pop("report_digest", None)
    attestation = unsigned.get("attestation")
    if not isinstance(attestation, dict):
        raise SandboxProofError("proof report attestation is missing")
    unsigned["attestation"] = {
        "status": attestation.get("status"),
        "signer_id": attestation.get("signer_id"),
        "algorithm": attestation.get("algorithm"),
    }
    return _canonical(unsigned)


class TrustedEd25519AttestationVerifier:
    """Verify proof reports against public keys pinned outside the project workspace."""

    def __init__(self, trusted_public_keys: dict[str, bytes]) -> None:
        if not isinstance(trusted_public_keys, dict) or not trusted_public_keys:
            raise ValueError("at least one trusted Ed25519 public key is required")
        normalized: dict[str, bytes] = {}
        for signer_id, public_key in trusted_public_keys.items():
            if (
                not isinstance(signer_id, str)
                or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", signer_id)
            ):
                raise ValueError("trusted signer IDs must be 1-128 safe identifier characters")
            if not isinstance(public_key, bytes) or len(public_key) != 32:
                raise ValueError(f"trusted signer {signer_id} must have a 32-byte Ed25519 public key")
            normalized[signer_id] = public_key
        self._trusted_public_keys = normalized

    def __call__(self, report: dict[str, Any]) -> bool:
        attestation = report.get("attestation")
        if not isinstance(attestation, dict):
            return False
        signer_id = attestation.get("signer_id")
        if not isinstance(signer_id, str):
            return False
        public_key_bytes = self._trusted_public_keys.get(signer_id)
        if public_key_bytes is None or attestation.get("algorithm") != "Ed25519":
            return False
        encoded_signature = attestation.get("signature")
        signature_digest = attestation.get("signature_digest")
        if not isinstance(encoded_signature, str) or not isinstance(signature_digest, str):
            return False
        try:
            signature = base64.b64decode(encoded_signature, validate=True)
        except (binascii.Error, ValueError):
            return False
        if hashlib.sha256(signature).hexdigest() != signature_digest:
            return False
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        except ImportError as error:
            raise SandboxProofError(
                "Ed25519 verification requires the optional 'security' dependency: cryptography"
            ) from error
        try:
            Ed25519PublicKey.from_public_bytes(public_key_bytes).verify(
                signature,
                attestation_signing_payload(report),
            )
        except (InvalidSignature, ValueError, SandboxProofError):
            return False
        return True


def load_attestation_trust_store(path: str | Path) -> TrustedEd25519AttestationVerifier:
    """Load a small, non-symlink, non-group/world-writable pinned public-key store."""
    trust_path = Path(path).expanduser()
    if trust_path.is_symlink() or not trust_path.is_file() or trust_path.stat().st_size > 64 * 1024:
        raise SandboxProofError("attestation trust store must be a regular file no larger than 64 KiB")
    try:
        file_stat = trust_path.stat()
        parent_stat = trust_path.parent.stat()
        mode = stat.S_IMODE(file_stat.st_mode)
        parent_mode = stat.S_IMODE(parent_stat.st_mode)
        if mode & 0o022 or parent_mode & 0o022:
            raise SandboxProofError("attestation trust store and parent directory must not be group/world writable")
        if hasattr(os, "geteuid") and file_stat.st_uid != os.geteuid():
            raise SandboxProofError("attestation trust store must be owned by the current user")
        raw = trust_path.read_text(encoding="utf-8")
        store = json.loads(raw, object_pairs_hook=_unique_object_pairs)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        if isinstance(error, SandboxProofError):
            raise
        raise SandboxProofError("attestation trust store is unreadable or invalid JSON") from error
    if (
        not isinstance(store, dict)
        or set(store) != {"schema_version", "trusted_signers"}
        or type(store.get("schema_version")) is not int
        or store.get("schema_version") != 1
        or not isinstance(store.get("trusted_signers"), dict)
    ):
        raise SandboxProofError("attestation trust store schema is invalid")
    keys: dict[str, bytes] = {}
    for signer_id, item in store["trusted_signers"].items():
        if (
            not isinstance(item, dict)
            or set(item) != {"algorithm", "public_key"}
            or item.get("algorithm") != "Ed25519"
            or not isinstance(item.get("public_key"), str)
        ):
            raise SandboxProofError(f"trusted signer entry {signer_id!r} is malformed")
        try:
            public_key = base64.b64decode(item["public_key"], validate=True)
        except (binascii.Error, ValueError) as error:
            raise SandboxProofError(f"trusted signer entry {signer_id!r} has invalid base64") from error
        if len(public_key) != 32:
            raise SandboxProofError(f"trusted signer entry {signer_id!r} must contain a 32-byte public key")
        keys[signer_id] = public_key
    try:
        return TrustedEd25519AttestationVerifier(keys)
    except ValueError as error:
        raise SandboxProofError("attestation trust store contains an invalid signer") from error


def _unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result
