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
