from __future__ import annotations

import json

from software_factory import service
from software_factory.cli import main


def test_deployment_cli_status_and_list_are_read_only(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="cli-deployment-project",
        name="CLI deployment fixture",
        repository="owner/cli-deployment-fixture",
    )

    assert main(["deployment", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["persistent_ledger"] == "available"
    assert status["deployment_broker"] == "available"
    assert status["cloudflare_pages_adapter"] == "available"
    assert status["trusted_owner_identity"] == "local_owner_attestation_and_active_trust_store_required"
    assert status["live_deployment_enabled"] is False

    assert main([
        "--db", str(database),
        "deployment", "list",
        "--project-id", "cli-deployment-project",
    ]) == 0
    runs = json.loads(capsys.readouterr().out)
    assert runs == []


def test_deployment_cli_show_reports_unknown_run(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)

    assert main([
        "--db", str(database),
        "deployment", "show",
        "--deployment-id", "00000000-0000-4000-8000-000000000000",
    ]) == 2
    assert "deployment run not found" in capsys.readouterr().err



def test_deployment_cli_plan_is_no_network_and_emits_exact_approval_scope(tmp_path, monkeypatch, capsys):
    artifact_dir = tmp_path / "dist"
    artifact_dir.mkdir()
    (artifact_dir / "index.html").write_text("<html>plan</html>")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a" * 32)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    monkeypatch.setenv("SF_PAGES_PREVIEW_PROJECT", "factory-preview")
    monkeypatch.setenv("SF_PAGES_STAGING_PROJECT", "factory-staging")
    monkeypatch.setenv("SF_PAGES_PRODUCTION_PROJECT", "factory-production")

    assert main([
        "deployment", "plan",
        "--artifact-dir", str(artifact_dir),
        "--environment", "preview",
        "--branch", "feature/demo",
        "--commit-sha", "b" * 40,
        "--project-id", "project-1",
        "--work-item-id", "work-item-1",
    ]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["action"] == "deploy.preview"
    assert plan["subject_digest"] == plan["plan_digest"]
    assert plan["scope"]["target_id"] == "factory-preview"
    assert plan["scope"]["artifact_digest"]


def test_deployment_cli_refuses_live_deploy_when_host_is_unqualified(tmp_path, monkeypatch, capsys):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    artifact_dir = tmp_path / "dist"
    artifact_dir.mkdir()
    (artifact_dir / "index.html").write_text("<html>no deploy</html>")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a" * 32)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "non-secret-test-token")
    monkeypatch.setenv("SF_PAGES_PREVIEW_PROJECT", "factory-preview")
    monkeypatch.setenv("SF_PAGES_STAGING_PROJECT", "factory-staging")
    monkeypatch.setenv("SF_PAGES_PRODUCTION_PROJECT", "factory-production")

    assert main([
        "--db", str(database),
        "deployment", "deploy",
        "--artifact-dir", str(artifact_dir),
        "--environment", "preview",
        "--branch", "feature/demo",
        "--commit-sha", "c" * 40,
        "--project-id", "project-1",
        "--work-item-id", "work-item-1",
        "--approval-id", "87654321-4321-4321-8321-cba987654321",
    ]) == 2
    assert "sandbox environment is not qualified" in capsys.readouterr().err
