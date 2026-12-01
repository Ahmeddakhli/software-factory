import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from software_factory.experimental_runtime import ExperimentalCiRuntime
from software_factory.runtime import RuntimeNotQualified


def contract(argv=None, wall=60):
    return {
        "capabilities": {"process": {"allowed_argv": [argv or ["python", "-m", "pytest"]]}},
        "limits": {"wall_seconds": wall},
    }


def runtime(tmp_path, monkeypatch):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / ".git").mkdir()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_WORKSPACE", str(workspace))
    return ExperimentalCiRuntime(workspace), workspace


def test_experimental_runtime_only_qualifies_on_exact_github_workspace(tmp_path, monkeypatch):
    runner, workspace = runtime(tmp_path, monkeypatch)
    runner.assert_qualified()
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    with pytest.raises(RuntimeNotQualified, match="exactly match"):
        runner.assert_qualified()


def test_experimental_runtime_refuses_outside_github_actions(tmp_path, monkeypatch):
    runner, _ = runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    with pytest.raises(RuntimeNotQualified, match="restricted to GitHub Actions"):
        runner.assert_qualified()


@pytest.mark.parametrize("argv", [
    ["bash", "-c", "echo unsafe"],
    ["python", "-c", "print('unsafe')"],
    ["python", "-m", "pip", "install", "anything"],
])
def test_experimental_runtime_rejects_non_allowlisted_commands(tmp_path, monkeypatch, argv):
    runner, _ = runtime(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="does not authorize"):
        runner.execute(contract(argv), fixture_id=None)


@pytest.mark.parametrize("wall", [0, 181, True, "60"])
def test_experimental_runtime_rejects_invalid_wall_limit(tmp_path, monkeypatch, wall):
    runner, _ = runtime(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="wall_seconds"):
        runner.execute(contract(wall=wall))


def test_experimental_runtime_uses_shell_false_and_scrubbed_environment(tmp_path, monkeypatch):
    runner, workspace = runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("SECRET_TOKEN", "must-not-pass")
    completed = subprocess.CompletedProcess(
        args=["python", "-m", "pytest"], returncode=0,
        stdout="270 passed", stderr="",
    )
    with patch("software_factory.experimental_runtime.subprocess.run", return_value=completed) as run:
        result = runner.execute(contract())
    kwargs = run.call_args.kwargs
    assert run.call_args.args[0] == ["python", "-m", "pytest"]
    assert kwargs["shell"] is False
    assert kwargs["cwd"] == workspace
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert "SECRET_TOKEN" not in kwargs["env"]
    assert kwargs["env"]["PYTHONNOUSERSITE"] == "1"
    assert result.exit_code == 0
    assert result.stdout == "270 passed"


def test_experimental_runtime_returns_timeout_as_failure(tmp_path, monkeypatch):
    runner, _ = runtime(tmp_path, monkeypatch)
    error = subprocess.TimeoutExpired(["python", "-m", "pytest"], 60, output="partial")
    with patch("software_factory.experimental_runtime.subprocess.run", side_effect=error):
        result = runner.execute(contract())
    assert result.exit_code == 124
    assert "timed out" in result.stderr
