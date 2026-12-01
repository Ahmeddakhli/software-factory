"""Bounded experimental process runtime for ephemeral GitHub-hosted CI runners.

This is deliberately not a security sandbox. It accepts one fixed verification
command, runs only on GitHub Actions, and is intended for disposable CI runners.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from software_factory.runtime import ExecutionResult, RuntimeNotQualified

_ALLOWED_ARGV = ("python", "-m", "pytest")
_MAX_WALL_SECONDS = 180
_MAX_OUTPUT_BYTES = 64 * 1024


@dataclass(frozen=True)
class ExperimentalCiRuntime:
    """Execute the repository's fixed pytest command on an ephemeral CI runner."""

    workspace: Path
    runtime_name: str = "experimental-github-actions"

    def __post_init__(self) -> None:
        object.__setattr__(self, "workspace", self.workspace.resolve())

    def assert_qualified(self) -> None:
        if os.environ.get("GITHUB_ACTIONS", "").lower() != "true":
            raise RuntimeNotQualified(
                "ExperimentalCiRuntime is restricted to GitHub Actions runners."
            )
        configured = os.environ.get("GITHUB_WORKSPACE")
        if not configured or Path(configured).resolve() != self.workspace:
            raise RuntimeNotQualified(
                "workspace must exactly match the GitHub Actions checkout."
            )
        if not (self.workspace / ".git").exists():
            raise RuntimeNotQualified("workspace must be a checked-out Git repository.")

    def execute(
        self, contract: dict[str, Any], *, fixture_id: str | None = None
    ) -> ExecutionResult:
        self.assert_qualified()
        capabilities = contract.get("capabilities")
        process = capabilities.get("process") if isinstance(capabilities, dict) else None
        allowed = process.get("allowed_argv") if isinstance(process, dict) else None
        if not isinstance(allowed, list) or list(_ALLOWED_ARGV) not in allowed:
            raise ValueError("dispatch contract does not authorize the fixed pytest command")
        limits = contract.get("limits")
        wall = limits.get("wall_seconds") if isinstance(limits, dict) else None
        if type(wall) is not int or not 1 <= wall <= _MAX_WALL_SECONDS:
            raise ValueError(f"wall_seconds must be between 1 and {_MAX_WALL_SECONDS}")

        env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "TMP", "TEMP", "SYSTEMROOT", "WINDIR"}
        }
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            completed = subprocess.run(
                list(_ALLOWED_ARGV),
                cwd=self.workspace,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                timeout=wall,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as error:
            stdout = error.stdout or ""
            stderr = error.stderr or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            return ExecutionResult(
                exit_code=124,
                stdout=stdout[-_MAX_OUTPUT_BYTES:],
                stderr=(stderr + "\nexperimental runtime timed out")[-_MAX_OUTPUT_BYTES:],
            )
        return ExecutionResult(
            exit_code=completed.returncode,
            stdout=completed.stdout[-_MAX_OUTPUT_BYTES:],
            stderr=completed.stderr[-_MAX_OUTPUT_BYTES:],
        )
