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
