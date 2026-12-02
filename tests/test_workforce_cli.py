import json

from software_factory.cli import main


def test_workforce_roles_command_lists_provider_neutral_roles(capsys):
    assert main(["workforce", "roles"]) == 0

    output = json.loads(capsys.readouterr().out)
    role_ids = {role["role_id"] for role in output}
    assert {"product_analyst", "architect", "developer", "qa_engineer", "code_reviewer"} <= role_ids


def test_workforce_plan_command_is_planning_only(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    request = {
        "work_item": {
            "work_item_id": "work-cli",
            "project_id": "transitx",
            "title": "Fix booking validation",
            "description": "Reject invalid booking input.",
            "acceptance_criteria": ["Invalid input is rejected"],
        },
        "task_type": "bugfix",
        "risk": "low",
        "requested_autonomy": "L2",
    }
    (tmp_path / "workforce.json").write_text(json.dumps(request), encoding="utf-8")

    assert main(["workforce", "plan", "--file", "workforce.json"]) == 0

    output = json.loads(capsys.readouterr().out)
    assert output["team_pattern"] == "hybrid"
    assert output["effective_autonomy"] == "L2"
    assert output["execution_enabled"] is False
    assert output["dispatch_performed"] is False
    assert output["staffing_complete"] is False


def test_workforce_plan_command_rejects_unknown_input_fields(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "workforce.json").write_text(
        json.dumps({"work_item": {}, "task_type": "bugfix", "risk": "low", "allow_execution": True}),
        encoding="utf-8",
    )

    assert main(["workforce", "plan", "--file", "workforce.json"]) == 2
    assert "Workforce plan file" in capsys.readouterr().err



def test_workforce_cli_persists_plan_and_lists_delegations(tmp_path, monkeypatch, capsys):
    from software_factory import service

    monkeypatch.chdir(tmp_path)
    db = tmp_path / "factory.sqlite3"
    service.initialize(db)
    service.register_project(db, project_id="pilot", name="Pilot", repository="owner/repo")
    item = service.create_work_item(
        db, project_id="pilot", title="Fix booking validation",
        description="Reject invalid input.",
        acceptance_criteria=["Invalid input is rejected"],
    )
    current = item
    for target in ("Clarifying", "Specified", "Planned"):
        current = service.transition_work_item(
            db, work_item_id=item["work_item_id"],
            target_status=target, expected_version=current["version"],
        )

    request = {
        "work_item": {
            "work_item_id": item["work_item_id"],
            "project_id": "pilot",
            "title": item["title"],
            "description": item["description"],
            "acceptance_criteria": item["acceptance_criteria"],
        },
        "task_type": "bugfix",
        "risk": "low",
        "requested_autonomy": "L1",
    }
    input_file = tmp_path / "workforce.json"
    input_file.write_text(json.dumps(request), encoding="utf-8")

    assert main(["--db", str(db), "workforce", "plan", "--file", str(input_file), "--persist"]) == 0
    output = json.loads(capsys.readouterr().out)
    plan_id = output["persistence"]["plan_id"]
    assert output["persistence"]["delegation_count"] == 4
    assert output["persistence"]["dispatch_performed"] is False

    assert main(["--db", str(db), "workforce", "show", "--plan-id", plan_id]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert len(shown["delegations"]) == 4

    assert main(["--db", str(db), "workforce", "plans", "--work-item", item["work_item_id"]]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1
