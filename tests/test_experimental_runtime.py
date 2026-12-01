import os
from pathlib import Path
import time

import pytest

from software_factory.experimental_runtime import ExperimentalCiRuntime
from software_factory.runtime import RuntimeNotQualified


def contract(argv=None, wall=5, cpu=5, memory_mb=512, output=65536):
    return {
        "capabilities": {
            "process": {"allowed_argv": [argv or ["python", "-m", "pytest"]]}
        },
        "limits": {
            "wall_seconds": wall,
            "cpu_seconds": cpu,
            "memory_mb": memory_mb,
            "max_output_bytes": output,
        },
    }


def runtime(tmp_path, monkeypatch, script):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / ".git").mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    python = bindir / "python"
    python.write_text("#!/bin/sh\n" + script + "\n", encoding="utf-8")
    python.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_WORKSPACE", str(workspace))
    return ExperimentalCiRuntime(workspace), workspace


def test_experimental_runtime_only_qualifies_on_exact_github_workspace(tmp_path, monkeypatch):
    runner, _ = runtime(tmp_path, monkeypatch, "exit 0")
    runner.assert_qualified()
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    with pytest.raises(RuntimeNotQualified, match="exactly match"):
        runner.assert_qualified()


def test_experimental_runtime_refuses_outside_github_actions(tmp_path, monkeypatch):
    runner, _ = runtime(tmp_path, monkeypatch, "exit 0")
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    with pytest.raises(RuntimeNotQualified, match="restricted to GitHub Actions"):
        runner.assert_qualified()


@pytest.mark.parametrize(
    "argv",
    [
        ["bash", "-c", "echo unsafe"],
        ["python", "-c", "print('unsafe')"],
        ["python", "-m", "pip", "install", "anything"],
    ],
)
def test_experimental_runtime_rejects_non_allowlisted_commands(
    tmp_path, monkeypatch, argv
):
    runner, _ = runtime(tmp_path, monkeypatch, "exit 0")
    with pytest.raises(ValueError, match="does not authorize"):
        runner.execute(contract(argv=argv))


@pytest.mark.parametrize(
    "field,value",
    [
        ("wall_seconds", 0),
        ("wall_seconds", 181),
        ("wall_seconds", True),
        ("cpu_seconds", 0),
        ("cpu_seconds", 181),
        ("cpu_seconds", True),
        ("memory_mb", 127),
        ("memory_mb", 4097),
        ("memory_mb", True),
        ("max_output_bytes", 255),
        ("max_output_bytes", 65537),
        ("max_output_bytes", True),
    ],
)
def test_experimental_runtime_rejects_invalid_limits(
    tmp_path, monkeypatch, field, value
):
    runner, _ = runtime(tmp_path, monkeypatch, "exit 0")
    payload = contract()
    payload["limits"][field] = value
    with pytest.raises(ValueError, match=field):
        runner.execute(payload)


def test_experimental_runtime_uses_fixed_command_scrubbed_environment_and_limits(
    tmp_path, monkeypatch
):
    runner, _ = runtime(
        tmp_path,
        monkeypatch,
        'printf "%s\\n" "$*"; printf "%s" "${SECRET_TOKEN-unset}" >&2',
    )
    monkeypatch.setenv("SECRET_TOKEN", "must-not-pass")
    result = runner.execute(contract())
    assert result.exit_code == 0
    assert result.stdout.strip() == "-m pytest"
    assert result.stderr == "unset"


def test_experimental_runtime_stops_and_bounds_excessive_output(tmp_path, monkeypatch):
    runner, _ = runtime(tmp_path, monkeypatch, 'while :; do printf "0123456789"; done')
    result = runner.execute(contract(output=512))
    assert result.exit_code == 125
    assert len(result.stdout.encode()) + len(result.stderr.encode()) <= 512
    assert "output limit exceeded" in result.stderr


def test_experimental_runtime_times_out_and_kills_process_group(tmp_path, monkeypatch):
    runner, _ = runtime(tmp_path, monkeypatch, "sleep 10")
    started = time.monotonic()
    result = runner.execute(contract(wall=1, cpu=5))
    elapsed = time.monotonic() - started
    assert result.exit_code == 124
    assert elapsed < 4
    assert "timed out" in result.stderr
