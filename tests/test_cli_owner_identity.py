from __future__ import annotations

import io
import json

from software_factory import service
from software_factory import cli
from software_factory.owner_approval_identity import create_owner_identity


class TTYInput(io.StringIO):
    def isatty(self):
        return True


def _pending_deployment_approval(database):
    service.initialize(database)
    service.register_project(
        database,
        project_id="owner-cli-project",
        name="Owner identity CLI fixture",
        repository="owner/owner-identity-cli-fixture",
    )
    item = service.create_work_item(
        database,
        project_id="owner-cli-project",
        title="Approve deployment",
        description="Exercise signed approval",
        acceptance_criteria=["Require a signed owner assertion"],
    )
    request = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="deploy.preview",
        subject_digest="a" * 64,
        scope={
            "project_id": "owner-cli-project",
            "work_item_id": item["work_item_id"],
            "provider_id": "cloudflare_pages",
            "target_id": "factory-preview",
            "environment": "preview",
            "branch": "feature/demo",
            "commit_sha": "b" * 40,
            "artifact_digest": "c" * 64,
            "plan_digest": "a" * 64,
            "previous_deployment_id": "none",
        },
    )
    return item["work_item_id"], request["approval_id"]


def test_owner_identity_cli_init_and_status(tmp_path, monkeypatch, capsys):
    private_key = tmp_path / "owner-key.enc"
    trust_store = tmp_path / "owner-trust.json"
    prompts = iter(["test-owner-passphrase-long", "test-owner-passphrase-long"])
    monkeypatch.setattr(cli, "getpass", lambda _prompt: next(prompts))

    assert cli.main([
        "owner-identity", "init",
        "--owner-id", "owner-cli",
        "--private-key", str(private_key),
        "--trust-store", str(trust_store),
    ]) == 0
    created = json.loads(capsys.readouterr().out.split("Set SF_OWNER_ID")[0])
    assert created["owner_id"] == "owner-cli"
    assert private_key.exists() and trust_store.exists()

    assert cli.main([
        "owner-identity", "status",
        "--owner-id", "owner-cli",
        "--private-key", str(private_key),
        "--trust-store", str(trust_store),
    ]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["trust_store"] == "valid"
    assert status["passphrase_verification"] == "not_checked"


def test_deployment_approval_cli_requires_owner_identity_and_records_binding(tmp_path, monkeypatch, capsys):
    database = tmp_path / "factory.sqlite3"
    _, approval_id = _pending_deployment_approval(database)
    private_key = tmp_path / "owner-key.enc"
    trust_store = tmp_path / "owner-trust.json"
    create_owner_identity(
        owner_id="owner-cli",
        private_key_path=private_key,
        trust_store_path=trust_store,
        passphrase="test-owner-passphrase-long",
    )
    monkeypatch.setenv("SF_OWNER_ID", "owner-cli")
    monkeypatch.setenv("SF_OWNER_KEY_FILE", str(private_key))
    monkeypatch.setenv("SF_OWNER_TRUST_STORE", str(trust_store))
    monkeypatch.setattr(cli, "getpass", lambda _prompt: "test-owner-passphrase-long")
    monkeypatch.setattr(cli.sys, "stdin", TTYInput(approval_id + "\n"))

    assert cli.main([
        "--db", str(database),
        "approval", "approve",
        "--id", approval_id,
        "--expected-version", "0",
    ]) == 0
    capsys.readouterr()
    approvals = service.list_approvals(database, work_item_id="unused")
