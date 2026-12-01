"""Host fingerprint and fail-closed sandbox proof report validation.

This module does not execute project or Worker code. The namespace preflight only
runs fixed /bin/true probes defined in scripts/diagnostics/sandbox_preflight.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
from pathlib import Path
from typing import Any, Callable

from scripts.diagnostics.sandbox_preflight import build_preflight

SCHEMA_VERSION = 1
PROOF_SUITE_VERSION = "0.1.0"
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
    if report.get("schema_version") != SCHEMA_VERSION:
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
        and set(attestation) == {"status", "signer_id", "signature_digest"}
        and attestation.get("status") == "Verified"
        and isinstance(attestation.get("signer_id"), str)
        and bool(attestation["signer_id"].strip())
        and isinstance(attestation.get("signature_digest"), str)
        and _DIGEST.fullmatch(attestation["signature_digest"])
    )
    attested = (
        attestation_shape_valid
        and attestation_verifier is not None
        and attestation_verifier(report) is True
    )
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
) -> dict[str, Any]:
    path = Path(report_path).expanduser()
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise SandboxProofError("proof report must be a regular file no larger than 1 MiB")
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise SandboxProofError(
            f"invalid proof report JSON at line {error.lineno}, column {error.colno}"
        ) from error
    current_fingerprint = expected_host_fingerprint or collect_host_fingerprint()["fingerprint"]
    return validate_proof_report(
        report,
        expected_host_fingerprint=current_fingerprint,
        attestation_verifier=None,
    )


def sandbox_status() -> dict[str, Any]:
    return {
        "qualification_status": "not_qualified",
        "worker_execution_enabled": False,
        "required_checks": list(REQUIRED_CHECKS),
        "proof_suite_version": PROOF_SUITE_VERSION,
        "trusted_attestation": "not_implemented",
        "current_codespaces_namespace_preflight": "not_qualified",
        "untrusted_project_code_executed": False,
    }


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
