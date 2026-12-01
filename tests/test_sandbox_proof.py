import base64
import hashlib
import json
from pathlib import Path

import pytest

from software_factory import sandbox as sandbox_module
from software_factory.sandbox import (
    REQUIRED_CHECKS,
    SandboxProofError,
    attestation_signing_payload,
    build_proof_report,
    load_attestation_trust_store,
    collect_host_fingerprint,
    inspect_sandbox_environment,
    proof_suite_digest,
    sandbox_status,
    TrustedEd25519AttestationVerifier,
    validate_proof_report,
    validate_report_file,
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
    assert status["trusted_attestation"] == "ed25519_verifier_and_explicit_owner_attestor_cli_available_no_key_auto_created"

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



def make_signed_report(host_fingerprint, signer_id="owner-approval"):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    report = report_for(host_fingerprint)
    report["qualification_status"] = "qualified"
    report["attestation"] = {
        "status": "Verified",
        "signer_id": signer_id,
        "algorithm": "Ed25519",
        "signature": None,
        "signature_digest": None,
    }
    signature = private_key.sign(attestation_signing_payload(report))
    report["attestation"]["signature"] = base64.b64encode(signature).decode("ascii")
    report["attestation"]["signature_digest"] = hashlib.sha256(signature).hexdigest()
    resign(report)
    return report, public_key


def test_trusted_ed25519_attestation_verifier_qualifies_signed_report():
    host = collect_host_fingerprint()
    report, public_key = make_signed_report(host["fingerprint"])
    verifier = TrustedEd25519AttestationVerifier({"owner-approval": public_key})

    result = validate_proof_report(
        report,
        expected_host_fingerprint=host["fingerprint"],
        attestation_verifier=verifier,
    )
    assert result["valid"] is True
    assert result["qualified"] is True
    assert result["reason"] == "verified_attestation"


def test_trusted_ed25519_verifier_rejects_unknown_signer_and_signature_tampering():
    host = collect_host_fingerprint()
    report, public_key = make_signed_report(host["fingerprint"])
    unknown = TrustedEd25519AttestationVerifier({"another-signer": public_key})
    result = validate_proof_report(
        report,
        expected_host_fingerprint=host["fingerprint"],
        attestation_verifier=unknown,
    )
    assert result["qualified"] is False
    assert result["reason"] == "trusted_attestation_missing"

    tampered = json.loads(json.dumps(report))
    tampered_signature = b"not a valid signature"
    tampered["attestation"]["signature"] = base64.b64encode(tampered_signature).decode()
    tampered["attestation"]["signature_digest"] = hashlib.sha256(tampered_signature).hexdigest()
    resign(tampered)
    verifier = TrustedEd25519AttestationVerifier({"owner-approval": public_key})
    result = validate_proof_report(
        tampered,
        expected_host_fingerprint=host["fingerprint"],
        attestation_verifier=verifier,
    )
    assert result["qualified"] is False
    assert result["reason"] == "trusted_attestation_missing"


def test_ed25519_trust_store_loads_pinned_public_key_and_cli_verifies(tmp_path, capsys):
    host = collect_host_fingerprint()
    report, public_key = make_signed_report(host["fingerprint"])
    trust_store = tmp_path / "attestors.json"
    trust_store.write_text(
        json.dumps({
            "schema_version": 1,
            "trusted_signers": {
                "owner-approval": {
                    "algorithm": "Ed25519",
                    "public_key": base64.b64encode(public_key).decode("ascii"),
                }
            },
        }),
        encoding="utf-8",
    )
    trust_store.chmod(0o600)
    report_file = tmp_path / "signed-report.json"
    report_file.write_text(json.dumps(report), encoding="utf-8")

    verifier = load_attestation_trust_store(trust_store)
    direct = validate_proof_report(
        report,
        expected_host_fingerprint=host["fingerprint"],
        attestation_verifier=verifier,
    )
    assert direct["qualified"] is True

    assert main([
        "sandbox", "validate-report",
        "--file", str(report_file),
        "--trust-store", str(trust_store),
    ]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["qualified"] is True


def test_ed25519_trust_store_rejects_world_writable_and_duplicate_key_files(tmp_path):
    from software_factory.sandbox import SandboxProofError

    world_writable = tmp_path / "world-writable.json"
    world_writable.write_text(
        json.dumps({"schema_version": 1, "trusted_signers": {}}),
        encoding="utf-8",
    )
    world_writable.chmod(0o666)
    with pytest.raises(SandboxProofError, match="not be group/world writable"):
        load_attestation_trust_store(world_writable)

    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text(
        '{"schema_version":1,"schema_version":1,"trusted_signers":{}}',
        encoding="utf-8",
    )
    duplicate.chmod(0o600)
    with pytest.raises(SandboxProofError, match="invalid JSON"):
        load_attestation_trust_store(duplicate)


def test_trust_store_symlink_is_rejected(tmp_path):
    from software_factory.sandbox import SandboxProofError

    target = tmp_path / "target.json"
    target.write_text('{"schema_version":1,"trusted_signers":{}}', encoding="utf-8")
    target.chmod(0o600)
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(SandboxProofError, match="regular file"):
        load_attestation_trust_store(link)



def test_ed25519_trust_store_rejects_boolean_schema_version(tmp_path):
    from software_factory.sandbox import SandboxProofError

    path = tmp_path / "bad-version.json"
    path.write_text(
        json.dumps({"schema_version": True, "trusted_signers": {}}),
        encoding="utf-8",
    )
    path.chmod(0o600)
    with pytest.raises(SandboxProofError, match="schema is invalid"):
        load_attestation_trust_store(path)



def owner_key_paths(tmp_path):
    root = tmp_path / "owner-home"
    return (
        root / ".software-factory" / "attestation" / "owner-ed25519.pem",
        root / ".software-factory" / "trust" / "attestors.json",
    )


def test_create_owner_attestor_writes_encrypted_private_key_and_pinned_public_key(tmp_path):
    from software_factory.sandbox import create_owner_attestor

    private_path, trust_path = owner_key_paths(tmp_path)
    result = create_owner_attestor(
        signer_id="owner-approval",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="correct horse battery staple",
    )
    assert result["signer_id"] == "owner-approval"
    assert private_path.is_file()
    assert trust_path.is_file()
    assert private_path.stat().st_mode & 0o777 == 0o600
    assert trust_path.stat().st_mode & 0o777 == 0o600
    assert private_path.parent.stat().st_mode & 0o777 == 0o700
    assert trust_path.parent.stat().st_mode & 0o777 == 0o700
    verifier = load_attestation_trust_store(trust_path)
    assert verifier.public_key_for("owner-approval") is not None
    assert "public_key_base64" not in result


def test_owner_attestor_refuses_repo_paths_short_passphrases_and_overwrite(tmp_path):
    from software_factory.sandbox import create_owner_attestor

    private_path, trust_path = owner_key_paths(tmp_path)
    with pytest.raises(SandboxProofError, match="outside every Git workspace"):
        create_owner_attestor(
            signer_id="owner",
            private_key_path=Path.cwd() / "inside-repo" / "owner.pem",
            trust_store_path=trust_path,
            passphrase="correct horse battery staple",
        )
    with pytest.raises(SandboxProofError, match="12 characters"):
        create_owner_attestor(
            signer_id="owner",
            private_key_path=private_path,
            trust_store_path=trust_path,
            passphrase="short",
        )
    create_owner_attestor(
        signer_id="owner",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="correct horse battery staple",
    )
    with pytest.raises(SandboxProofError, match="overwrite"):
        create_owner_attestor(
            signer_id="owner-two",
            private_key_path=private_path,
            trust_store_path=trust_path,
            passphrase="correct horse battery staple",
        )


def test_attest_report_file_signs_only_all_passed_report_and_cli_validates(tmp_path, monkeypatch, capsys):
    from getpass import getpass
    from software_factory.sandbox import attest_report_file, create_owner_attestor

    host = collect_host_fingerprint()
    private_path, trust_path = owner_key_paths(tmp_path)
    create_owner_attestor(
        signer_id="owner-approval",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="correct horse battery staple",
    )
    report_path = tmp_path / "qualification-report.json"
    report_path.write_text(json.dumps(report_for(host["fingerprint"])), encoding="utf-8")

    result = attest_report_file(
        report_path,
        signer_id="owner-approval",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="correct horse battery staple",
        expected_host_fingerprint=host["fingerprint"],
    )
    assert result["qualified"] is True
    verifier = load_attestation_trust_store(trust_path)
    assert validate_report_file(
        report_path,
        expected_host_fingerprint=host["fingerprint"],
        attestation_verifier=verifier,
    )["qualified"] is True

    cli_report_path = tmp_path / "cli-qualification-report.json"
    cli_report_path.write_text(json.dumps(report_for(host["fingerprint"])), encoding="utf-8")
    monkeypatch.setattr("getpass.getpass", lambda prompt: "correct horse battery staple")
    assert main([
        "sandbox", "attest-report",
        "--file", str(cli_report_path),
        "--signer-id", "owner-approval",
        "--private-key", str(private_path),
        "--trust-store", str(trust_path),
        "--reviewed",
    ]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["qualified"] is True


def test_owner_attestor_cli_initialization_prompts_twice(tmp_path, monkeypatch, capsys):
    private_path, trust_path = owner_key_paths(tmp_path)
    answers = iter(["correct horse battery staple", "correct horse battery staple"])
    monkeypatch.setattr("getpass.getpass", lambda prompt: next(answers))
    assert main([
        "sandbox", "init-attestor",
        "--signer-id", "owner-approval",
        "--private-key", str(private_path),
        "--trust-store", str(trust_path),
    ]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["signer_id"] == "owner-approval"
    assert "public_key_base64" not in output


def test_owner_attestor_cli_requires_explicit_review_flag():
    with pytest.raises(SystemExit):
        main([
            "sandbox", "attest-report",
            "--file", "report.json",
            "--signer-id", "owner-approval",
        ])


def test_attest_report_file_rejects_wrong_passphrase_and_incomplete_report(tmp_path):
    from software_factory.sandbox import attest_report_file, create_owner_attestor

    host = collect_host_fingerprint()
    private_path, trust_path = owner_key_paths(tmp_path)
    create_owner_attestor(
        signer_id="owner-approval",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="correct horse battery staple",
    )
    report_path = tmp_path / "incomplete-report.json"
    incomplete = report_for(host["fingerprint"])
    incomplete["checks"][REQUIRED_CHECKS[0]]["status"] = "NotRun"
    incomplete["checks_passed"] = False
    resign(incomplete)
    report_path.write_text(json.dumps(incomplete), encoding="utf-8")
    with pytest.raises(SandboxProofError, match="passphrase"):
        attest_report_file(
            report_path,
            signer_id="owner-approval",
            private_key_path=private_path,
            trust_store_path=trust_path,
            passphrase="wrong passphrase",
            expected_host_fingerprint=host["fingerprint"],
        )
    with pytest.raises(SandboxProofError, match="until every required"):
        attest_report_file(
            report_path,
            signer_id="owner-approval",
            private_key_path=private_path,
            trust_store_path=trust_path,
            passphrase="correct horse battery staple",
            expected_host_fingerprint=host["fingerprint"],
        )


def test_proof_report_rejects_boolean_schema_version_even_with_valid_digest():
    host = collect_host_fingerprint()
    report = report_for(host["fingerprint"])
    report["schema_version"] = True
    resign(report)

    with pytest.raises(SandboxProofError, match="unsupported proof report schema"):
        validate_proof_report(
            report,
            expected_host_fingerprint=host["fingerprint"],
        )


def test_proof_report_file_rejects_duplicate_json_keys(tmp_path):
    from software_factory.sandbox import validate_report_file

    host = collect_host_fingerprint()
    report = report_for(host["fingerprint"])
    serialized = json.dumps(report, sort_keys=True)
    serialized = serialized.replace(
        '"schema_version": 2,',
        '"schema_version": 2, "schema_version": 2,',
        1,
    )
    report_file = tmp_path / "duplicate-report.json"
    report_file.write_text(serialized, encoding="utf-8")

    with pytest.raises(SandboxProofError, match="duplicate or invalid object key"):
        validate_report_file(
            report_file,
            expected_host_fingerprint=host["fingerprint"],
        )


def test_attestation_verifier_exception_fails_closed():
    host = collect_host_fingerprint()
    report = report_for(host["fingerprint"])
    report["qualification_status"] = "qualified"
    report["attestation"] = {
        "status": "Verified",
        "signer_id": "trusted-runner",
        "algorithm": "Ed25519",
        "signature": "c2lnbmF0dXJl",
        "signature_digest": hashlib.sha256(b"signature").hexdigest(),
    }
    resign(report)

    def broken_verifier(_report):
        raise RuntimeError("trust service unavailable")

    result = validate_proof_report(
        report,
        expected_host_fingerprint=host["fingerprint"],
        attestation_verifier=broken_verifier,
    )

    assert result["valid"] is True
    assert result["qualified"] is False
    assert result["reason"] == "trusted_attestation_missing"
