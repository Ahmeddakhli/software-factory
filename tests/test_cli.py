from datetime import date
from pathlib import Path

import io
import json
import sys

import pytest

from software_factory.cli import build_parser, main


class _TTYInput(io.StringIO):
    def isatty(self):
        return True


def test_init_creates_factory_database(tmp_path, capsys):
    database = tmp_path / "factory" / "factory.sqlite3"

    assert main(["--db", str(database), "init"]) == 0

    assert database.exists()
    assert "Factory initialized" in capsys.readouterr().out


def test_project_can_be_registered_and_listed(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])

    assert main([
        "--db", str(database), "project", "add",
        "--id", "transitx",
        "--name", "TransitX",
        "--repository", "Ahmeddakhli/TransitX",
    ]) == 0
    assert main(["--db", str(database), "project", "list"]) == 0

    output = capsys.readouterr().out
    assert "TransitX" in output
    assert "transitx" in output


def test_work_item_requires_registered_project_and_acceptance_criteria(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])

    assert main([
        "--db", str(database), "project", "add",
        "--id", "transitx", "--name", "TransitX",
        "--repository", "Ahmeddakhli/TransitX",
    ]) == 0

    assert main([
        "--db", str(database), "work", "create",
        "--project", "transitx",
        "--title", "Document the current booking flow",
        "--description", "Read-only discovery task",
        "--acceptance-criteria", "The flow is documented with source references",
    ]) == 0

    assert main(["--db", str(database), "work", "list", "--project", "transitx"]) == 0
    output = capsys.readouterr().out
    assert "Document the current booking flow" in output
    assert "Created" in output


def test_work_item_for_unknown_project_is_rejected(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])

    result = main([
        "--db", str(database), "work", "create",
        "--project", "missing",
        "--title", "Should not be accepted",
        "--description", "No project exists",
        "--acceptance-criteria", "Reject unknown project",
    ])

    assert result == 2
    assert "Unknown project" in capsys.readouterr().err


def test_work_item_without_acceptance_criteria_is_rejected(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])
    main([
        "--db", str(database), "project", "add",
        "--id", "transitx", "--name", "TransitX",
        "--repository", "Ahmeddakhli/TransitX",
    ])

    result = main([
        "--db", str(database), "work", "create",
        "--project", "transitx",
        "--title", "Unspecified work",
        "--description", "No acceptance criteria",
    ])

    assert result == 2
    assert "acceptance criterion" in capsys.readouterr().err.lower()



def test_project_manifest_can_be_validated(tmp_path, capsys):
    manifest = tmp_path / "project.json"
    manifest.write_text(
        """{
          "schema_version": 1,
          "project_id": "transitx",
          "name": "TransitX",
          "repository": {
            "provider": "github",
            "owner": "Ahmeddakhli",
            "name": "TransitX",
            "default_branch": "main",
            "visibility": "public"
          },
          "workspace": {"root": null},
          "stack": {"language": null, "runtime": null},
          "commands": {"build": [], "test": [], "lint": []},
          "policy": {
            "network": "deny",
            "secrets": "none",
            "protected_paths": [".git"]
          },
          "discovery": {"source_state": "empty", "notes": "No source files yet."}
        }""",
        encoding="utf-8",
    )

    assert main(["project", "validate-manifest", "--file", str(manifest)]) == 0
    assert "Manifest valid: transitx (Ahmeddakhli/TransitX)" in capsys.readouterr().out


def test_project_manifest_validation_reports_invalid_file(tmp_path, capsys):
    manifest = tmp_path / "project.json"
    manifest.write_text("{}", encoding="utf-8")

    assert main(["project", "validate-manifest", "--file", str(manifest)]) == 2
    assert "missing manifest fields" in capsys.readouterr().err



def test_project_diagnose_prints_json_report_for_transitx(tmp_path, capsys):
    manifest = tmp_path / "project.json"
    manifest.write_text(
        """{
          "schema_version": 1,
          "project_id": "transitx",
          "name": "TransitX",
          "repository": {
            "provider": "github",
            "owner": "Ahmeddakhli",
            "name": "TransitX",
            "default_branch": "main",
            "visibility": "public"
          },
          "workspace": {"root": null},
          "stack": {"language": null, "runtime": null},
          "commands": {"build": [], "test": [], "lint": []},
          "policy": {
            "network": "deny",
            "secrets": "none",
            "protected_paths": [".git"]
          },
          "discovery": {"source_state": "empty", "notes": "Repository is empty."}
        }""",
        encoding="utf-8",
    )

    assert main(["project", "diagnose", "--file", str(manifest)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "needs_discovery"
    assert report["execution_performed"] is False
    assert "repository_empty" in {item["code"] for item in report["findings"]}



def test_work_item_transition_cli(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])
    main([
        "--db", str(database), "project", "add",
        "--id", "transitx", "--name", "TransitX",
        "--repository", "Ahmeddakhli/TransitX",
    ])
    main([
        "--db", str(database), "work", "create",
        "--project", "transitx",
        "--title", "Clarify route discovery",
        "--description", "Collect requirements",
        "--acceptance-criteria", "Routes and actors are identified",
    ])
    created_output = capsys.readouterr().out
    work_item_id = created_output.split("Created WorkItem: ", 1)[1].split()[0]

    assert main([
        "--db", str(database), "work", "transition",
        "--id", work_item_id,
        "--to", "Clarifying",
        "--expected-version", "0",
        "--reason", "Requirements are incomplete",
    ]) == 0

    transition_output = capsys.readouterr().out
    assert "Created -> Clarifying" in transition_output
    assert "version 1" in transition_output



def test_approval_cli_request_approve_and_consume(tmp_path, monkeypatch, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])
    main([
        "--db", str(database), "project", "add",
        "--id", "transitx", "--name", "TransitX",
        "--repository", "Ahmeddakhli/TransitX",
    ])
    main([
        "--db", str(database), "work", "create",
        "--project", "transitx",
        "--title", "Worker attempt",
        "--description", "A bounded experimental worker attempt",
        "--acceptance-criteria", "The attempt is tied to one digest",
    ])
    created_output = capsys.readouterr().out
    work_item_id = created_output.split("Created WorkItem: ", 1)[1].split()[0]

    assert main([
        "--db", str(database), "approval", "request",
        "--work-item", work_item_id,
        "--action", "worker.execute",
        "--digest", "a" * 64,
        "--scope", "project_id=transitx",
        "--scope", f"work_item_id={work_item_id}",
        "--scope", "operation=worker-attempt-1",
        "--ttl-seconds", "600",
    ]) == 0
    approval_output = capsys.readouterr().out
    approval_id = approval_output.split("Approval requested: ", 1)[1].split()[0]

    monkeypatch.setattr(sys, "stdin", _TTYInput(f"{approval_id}\n"))
    assert main([
        "--db", str(database), "approval", "approve",
        "--id", approval_id,
        "--expected-version", "0",
        "--allow-caller-asserted-local",
    ]) == 0
    assert "Approved" in capsys.readouterr().out

    assert main([
        "--db", str(database), "approval", "consume",
        "--id", approval_id,
        "--action", "worker.execute",
        "--digest", "a" * 64,
        "--scope", "project_id=transitx",
        "--scope", f"work_item_id={work_item_id}",
        "--scope", "operation=worker-attempt-1",
    ]) == 0
    assert "consumed=True" in capsys.readouterr().out



def test_approval_revoke_cli(tmp_path, monkeypatch, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])
    main([
        "--db", str(database), "project", "add",
        "--id", "transitx", "--name", "TransitX",
        "--repository", "Ahmeddakhli/TransitX",
    ])
    main([
        "--db", str(database), "work", "create",
        "--project", "transitx",
        "--title", "Revocation target",
        "--description", "Test revocation",
        "--acceptance-criteria", "Approval can be revoked",
    ])
    work_item_id = capsys.readouterr().out.split("Created WorkItem: ", 1)[1].split()[0]

    main([
        "--db", str(database), "approval", "request",
        "--work-item", work_item_id,
        "--action", "worker.execute",
        "--digest", "c" * 64,
        "--scope", "project_id=transitx",
        "--scope", f"work_item_id={work_item_id}",
        "--scope", "attempt_id=revocation-test",
    ])
    approval_id = capsys.readouterr().out.split("Approval requested: ", 1)[1].split()[0]

    monkeypatch.setattr(sys, "stdin", _TTYInput(f"{approval_id}\n"))
    main([
        "--db", str(database), "approval", "approve",
        "--id", approval_id, "--expected-version", "0",
        "--allow-caller-asserted-local",
    ])
    capsys.readouterr()

    monkeypatch.setattr(sys, "stdin", _TTYInput(f"{approval_id}\n"))
    assert main([
        "--db", str(database), "approval", "revoke",
        "--id", approval_id, "--expected-version", "1",
        "--allow-caller-asserted-local",
    ]) == 0
    assert "Revoked" in capsys.readouterr().out



def test_policy_resolve_cli_reports_default_deny(tmp_path, capsys):
    policy = tmp_path / "policy.json"
    policy.write_text(
        """{
          "factory": {"allow": [], "deny": []},
          "project": {"allow": [], "deny": []},
          "role": {"allow": [], "deny": []},
          "task": {"allow": [], "deny": []},
          "environment": {"allow": [], "deny": []},
          "skill": {"allow": [], "deny": []}
        }""",
        encoding="utf-8",
    )

    assert main([
        "policy", "resolve", "--file", str(policy), "--action", "worker.execute"
    ]) == 0
    import json

    report = json.loads(capsys.readouterr().out)
    assert report["decision"] == "deny"
    assert report["reason_code"] == "missing_grant"
    assert "factory" in report["missing_grants"]



def test_dispatch_validate_cli_is_non_executing(tmp_path, capsys):
    import json
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / "templates/dispatch/contract.example.json"
    assert main(["dispatch", "validate", "--file", str(example)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is True
    assert report["execution_performed"] is False
    assert len(report["contract_digest"]) == 64



def test_runtime_status_cli_reports_fixture_only_mode(tmp_path, capsys):
    import json

    assert main(["runtime", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["fixture_runtime"] == "available"
    assert status["local_sandbox_runtime"] == "disabled"
    assert status["local_sandbox_qualification"] == "not_qualified"
    assert status["execution_performed"] is False


def test_sandbox_plan_aca_is_a_side_effect_free_cost_gated_plan(capsys):
    import json

    digest = "sha256:" + "a" * 64
    result = main([
        "sandbox", "plan-aca",
        "--region", "uaenorth",
        "--allowed-region", "uaenorth",
        "--allowed-region", "francecentral",
        "--image-reference", f"ghcr.io/example/factory-worker@{digest}",
        "--image-digest", digest,
        "--tier", "XS",
        "--max-runtime-seconds", "120",
        "--vcpu-rate", "0.00001",
        "--memory-rate", "0.000002",
        "--storage-rate", "0.10",
        "--image-storage-gib", "5",
        "--image-retention-hours", "1",
        "--max-cost-usd", "0.01",
        "--pricing-source-url", "https://azure.microsoft.com/pricing/calculator/",
        "--pricing-checked-on", date.today().isoformat(),
    ])

    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["side_effects"] is False
    assert payload["provisioning_authorized"] is False
    assert payload["region"] == "uaenorth"
    assert payload["network"]["http"]["default_action"] == "Deny"
    assert payload["network"]["http"]["traffic_inspection"] == "Full"
    assert payload["network"]["tds"]["default_action"] == "Deny"
    assert payload["network"]["transport"]["default_action"] == "Deny"


def test_sandbox_plan_aca_refuses_budget_overrun_without_azure_side_effects(capsys):
    digest = "sha256:" + "a" * 64
    result = main([
        "sandbox", "plan-aca",
        "--region", "uaenorth",
        "--allowed-region", "uaenorth",
        "--image-reference", f"ghcr.io/example/factory-worker@{digest}",
        "--image-digest", digest,
        "--tier", "M",
        "--max-runtime-seconds", "600",
        "--vcpu-rate", "0.1",
        "--memory-rate", "0.1",
        "--storage-rate", "0.1",
        "--image-storage-gib", "5",
        "--image-retention-hours", "24",
        "--max-cost-usd", "0.00001",
        "--pricing-source-url", "https://azure.microsoft.com/pricing/calculator/",
        "--pricing-checked-on", __import__("datetime").date.today().isoformat(),
    ])

    assert result == 2
    assert "exceeds approved ceiling" in capsys.readouterr().err


def test_source_snapshot_project_parser_requires_registered_project_and_immutable_commit():
    args = build_parser().parse_args([
        "source",
        "snapshot-project",
        "--project-id", "transitx",
        "--commit", "a" * 40,
        "--db", "/tmp/factory.sqlite3",
        "--artifact-store", "/tmp/factory-artifacts",
        "--workspace-root", "/tmp/factory-workspaces",
        "--allowed-repository", "Ahmeddakhli/TransitX",
    ])
    assert args.source_command == "snapshot-project"
    assert args.project_id == "transitx"
    assert args.commit == "a" * 40


def test_aca_canary_cli_requires_explicit_authorization_and_spend_acknowledgement():
    import pytest

    with pytest.raises(SystemExit):
        build_parser().parse_args([
            "sandbox", "canary-aca",
            "--plan-file", "plan.json",
            "--image-attestation", "image.json",
            "--trust-store", "trust.json",
            "--subscription-id", "sub",
            "--resource-group", "rg",
            "--sandbox-group", "group",
            "--max-approved-spend-usd", "0.01",
            "--report-output", "report.json",
            "--expected-workflow", ".github/workflows/build-worker-image.yml",
            "--authorize-live-provisioning",
        ])


def test_aca_canary_cli_accepts_both_explicit_live_gates():
    args = build_parser().parse_args([
        "sandbox", "canary-aca",
        "--plan-file", "plan.json",
        "--image-attestation", "image.json",
        "--trust-store", "trust.json",
        "--subscription-id", "sub",
        "--resource-group", "rg",
        "--sandbox-group", "group",
        "--max-approved-spend-usd", "0.01",
        "--report-output", "report.json",
        "--expected-workflow", ".github/workflows/build-worker-image.yml",
        "--authorize-live-provisioning",
        "--acknowledge-no-provider-spend-cap",
    ])
    assert args.sandbox_command == "canary-aca"
    assert args.authorize_live_provisioning is True
    assert args.acknowledge_no_provider_spend_cap is True


def test_attest_image_cli_requires_explicit_owner_review():
    import pytest

    with pytest.raises(SystemExit):
        build_parser().parse_args([
            "sandbox", "attest-image",
            "--image-reference", "ghcr.io/example/worker@sha256:" + "a" * 64,
            "--image-digest", "sha256:" + "a" * 64,
            "--workflow", ".github/workflows/build-worker-image.yml",
            "--commit-sha", "a" * 40,
            "--run-id", "123456",
            "--output", "image-attestation.json",
        ])


def test_attest_image_cli_writes_owner_reviewed_attestation(tmp_path, monkeypatch, capsys):
    import json
    import getpass
    import software_factory.cli as cli

    monkeypatch.chdir(tmp_path)
    private_key = tmp_path / "image-key.pem"
    output = Path("image-attestation.json")
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "test-passphrase")
    monkeypatch.setattr(
        cli,
        "sign_image_attestation",
        lambda **kwargs: {
            "schema_version": 1,
            "image_reference": kwargs["image_reference"],
            "image_digest": kwargs["image_digest"],
            "attestation": {"signer_id": kwargs["signer_id"]},
        },
    )
    digest = "sha256:" + "a" * 64
    result = main([
        "sandbox", "attest-image",
        "--image-reference", "ghcr.io/example/worker@" + digest,
        "--image-digest", digest,
        "--workflow", ".github/workflows/build-worker-image.yml",
        "--commit-sha", "a" * 40,
        "--run-id", "123456",
        "--private-key", str(private_key),
        "--output", str(output),
        "--reviewed",
    ])
    assert result == 0
    assert json.loads(output.read_text())["attestation"]["signer_id"] == "image-owner"
    assert "owner_review_confirmed" in capsys.readouterr().out


def test_aca_canary_cli_rejects_invalid_plan_before_azure_auth_or_side_effects(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    plan_file = Path("plan.json")
    plan_file.write_text("{}", encoding="utf-8")
    report = Path("report.json")
    result = main([
        "sandbox", "canary-aca",
        "--plan-file", str(plan_file),
        "--image-attestation", "image.json",
        "--trust-store", "trust.json",
        "--subscription-id", "sub",
        "--resource-group", "rg",
        "--sandbox-group", "group",
        "--max-approved-spend-usd", "0.01",
        "--report-output", str(report),
        "--expected-workflow", ".github/workflows/build-worker-image.yml",
        "--authorize-live-provisioning",
        "--acknowledge-no-provider-spend-cap",
    ])
    assert result == 2
    assert not report.exists()
    assert "missing or unknown fields" in capsys.readouterr().err



def test_cli_json_file_helpers_reject_traversal_and_symlinks(tmp_path, monkeypatch):
    import pytest
    import software_factory.cli as cli

    monkeypatch.chdir(tmp_path)
    outside = tmp_path.parent / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="parent-directory traversal"):
        cli._load_json_object(Path("../outside.json"))
    with pytest.raises(ValueError, match="parent-directory traversal"):
        cli._write_new_json_file(Path("../outside.json"), {"safe": True})

    link = tmp_path / "linked.json"
    link.symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic links"):
        cli._load_json_object(link)
    with pytest.raises(ValueError, match="symbolic links"):
        cli._write_new_json_file(link, {"safe": True})


def test_cli_output_path_rejects_symlinked_parent_before_creating_directories(tmp_path, monkeypatch):
    import pytest
    import software_factory.cli as cli

    monkeypatch.chdir(tmp_path)
    outside = tmp_path.parent / "outside-output"
    outside.mkdir()
    link = tmp_path / "linked-dir"
    link.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symbolic links"):
        cli._prepare_new_cli_output_path(Path("linked-dir/nested/report.json"))

    assert not (outside / "nested").exists()


def test_cli_json_file_helpers_allow_only_new_files_inside_working_directory(tmp_path, monkeypatch):
    import json
    import software_factory.cli as cli

    monkeypatch.chdir(tmp_path)
    cli._write_new_json_file(Path("nested/report.json"), {"ok": True})
    assert json.loads(Path("nested/report.json").read_text(encoding="utf-8")) == {"ok": True}
    with pytest.raises(ValueError, match="overwrite"):
        cli._write_new_json_file(Path("nested/report.json"), {"ok": False})
