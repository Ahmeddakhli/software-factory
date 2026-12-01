import hashlib
import json

import pytest

from software_factory import sandbox as sandbox_module
from software_factory.sandbox import (
    REQUIRED_CHECKS,
    SandboxProofError,
    build_proof_report,
    collect_host_fingerprint,
    inspect_sandbox_environment,
    proof_suite_digest,
    sandbox_status,
    validate_proof_report,
)
from software_factory.cli import main


def passing_checks():
    return {
        name: {
            "status": "Passed",
            "evidence_digest": hashlib.sha256(name.encode("utf-8")).hexdigest(),
        }
        for name in REQUIRED_CHECKS
    }


def report_for(host_fingerprint):
    return build_proof_report(
        adapter_id="candidate-bwrap",
        host_fingerprint=host_fingerprint,
        checks=passing_checks(),
    )


def resign(report):
    payload = dict(report)
    payload.pop("report_digest", None)
    report["report_digest"] = hashlib.sha256(
        json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    return report


def test_host_fingerprint_is_stable_and_inspection_does_not_spawn_commands(monkeypatch):
    monkeypatch.setattr(
        sandbox_module.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name == "unshare" else None,
    )
    first = collect_host_fingerprint()
    second = collect_host_fingerprint()

    assert first["fingerprint"] == second["fingerprint"]
    assert first["commands_executed"] is False
    assert first["host_settings_changed"] is False
    assert set(first["facts"]["sandbox_tools_available"]) == {
        "unshare", "bwrap", "firejail", "nsjail"
    }


def test_namespace_preflight_does_not_qualify_a_sandbox(monkeypatch):
    monkeypatch.setattr(
        sandbox_module,
        "build_preflight",
        lambda: {
            "qualification_status": "not_qualified",
            "probes": {
                "user_and_mount_namespaces": {"available": True, "reason": None},
                "network_namespace": {"available": True, "reason": None},
                "pid_namespace": {"available": True, "reason": None},
            },
        },
    )
    result = inspect_sandbox_environment()
    assert result["namespace_preflight"]["probes"]["network_namespace"]["available"] is True
    assert result["qualification_status"] == "not_qualified"
    assert result["worker_execution_enabled"] is False


def test_all_passed_checks_without_trusted_attestation_are_not_qualified():
    host = collect_host_fingerprint()
    report = report_for(host["fingerprint"])

    result = validate_proof_report(
        report,
        expected_host_fingerprint=host["fingerprint"],
    )

    assert report["checks_passed"] is True
    assert report["attestation"]["status"] == "missing"
    assert result["valid"] is True
    assert result["qualified"] is False
    assert result["reason"] == "trusted_attestation_missing"


def test_failed_or_not_run_check_keeps_report_unqualified():
    host = collect_host_fingerprint()
    checks = passing_checks()
    checks["network_egress_denied"]["status"] = "NotRun"
    report = build_proof_report(
        adapter_id="candidate-bwrap",
        host_fingerprint=host["fingerprint"],
        checks=checks,
    )

    result = validate_proof_report(
        report,
        expected_host_fingerprint=host["fingerprint"],
    )
    assert report["checks_passed"] is False
    assert result["qualified"] is False
    assert result["reason"] == "one_or_more_isolation_checks_failed_or_not_run"


def test_report_digest_tampering_is_rejected():
    host = collect_host_fingerprint()
    report = report_for(host["fingerprint"])
    report["checks"]["filesystem_isolation"]["status"] = "Failed"

    with pytest.raises(SandboxProofError, match="report digest mismatch"):
        validate_proof_report(
            report,
            expected_host_fingerprint=host["fingerprint"],
        )


def test_host_fingerprint_mismatch_is_not_qualified():
    report = report_for("a" * 64)
    result = validate_proof_report(
        report,
        expected_host_fingerprint="b" * 64,
    )
    assert result["valid"] is False
    assert result["qualified"] is False
    assert result["reason"] == "host_fingerprint_mismatch"


def test_verified_attestation_requires_a_trusted_verifier_callback():
    host = collect_host_fingerprint()
    report = report_for(host["fingerprint"])
    report["attestation"] = {
        "status": "Verified",
        "signer_id": "trusted-runner",
        "algorithm": "Ed25519",
        "signature": "c2lnbmF0dXJl",
        "signature_digest": hashlib.sha256(b"signature").hexdigest(),
    }
    report["qualification_status"] = "qualified"
    resign(report)

    without_verifier = validate_proof_report(
        report,
        expected_host_fingerprint=host["fingerprint"],
    )
    with_verifier = validate_proof_report(
        report,
        expected_host_fingerprint=host["fingerprint"],
        attestation_verifier=lambda _: True,
    )

    assert without_verifier["qualified"] is False
    assert with_verifier["qualified"] is True


def test_proof_report_requires_exact_required_checks_and_evidence_digests():
    host = collect_host_fingerprint()
    checks = passing_checks()
    checks.pop("cleanup")
    with pytest.raises(SandboxProofError, match="exactly the required"):
        build_proof_report(
            adapter_id="candidate-bwrap",
            host_fingerprint=host["fingerprint"],
            checks=checks,
        )


def test_sandbox_status_and_cli_keep_worker_execution_disabled(capsys):
    status = sandbox_status()
    assert status["qualification_status"] == "not_qualified"
    assert status["worker_execution_enabled"] is False
    assert status["trusted_attestation"] == "ed25519_verifier_available_requires_out_of_band_pinned_trust_store"

    assert main(["sandbox", "status"]) == 0
    cli_status = json.loads(capsys.readouterr().out)
    assert cli_status["worker_execution_enabled"] is False



def test_sandbox_validate_report_cli_never_qualifies_without_attestation(tmp_path, capsys):
    host = collect_host_fingerprint()
    report = report_for(host["fingerprint"])
    report_file = tmp_path / "sandbox-proof.json"
    report_file.write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )

    assert main(["sandbox", "validate-report", "--file", str(report_file)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["valid"] is True
    assert result["qualified"] is False
    assert result["reason"] == "trusted_attestation_missing"


def test_proof_report_rejects_unknown_top_level_fields():
    host = collect_host_fingerprint()
    report = report_for(host["fingerprint"])
    report["execution_enabled"] = True
    resign(report)

    with pytest.raises(SandboxProofError, match="missing or unknown fields"):
        validate_proof_report(
            report,
            expected_host_fingerprint=host["fingerprint"],
        )
