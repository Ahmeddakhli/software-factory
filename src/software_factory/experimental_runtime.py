"""Bounded experimental process runtime for ephemeral GitHub-hosted CI runners.

This is deliberately not a security sandbox. It accepts one fixed verification
command and is intended only for disposable, trusted GitHub Actions jobs.
"""
from __future__ import annotations

import os
import selectors
import signal
import subprocess
import time
import resource
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from software_factory.runtime import ExecutionResult, RuntimeNotQualified

_ALLOWED_ARGV = ("python", "-m", "pytest")
_MAX_WALL_SECONDS = 180
_MAX_CPU_SECONDS = 180
_MAX_MEMORY_MB = 4096
_MAX_OUTPUT_BYTES = 64 * 1024
_DIAGNOSTIC_RESERVE = 128


def _apply_child_limits(cpu_seconds: int, memory_bytes: int) -> None:
    """Apply inherited Linux process limits before executing the child."""
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
    resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    """Terminate the complete process group, not only its original leader."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@dataclass(frozen=True)
class ExperimentalCiRuntime:
    """Execute one fixed pytest command with enforced OS and output limits."""

    workspace: Path
    runtime_name: str = "experimental-github-actions"

    def __post_init__(self) -> None:
        object.__setattr__(self, "workspace", self.workspace.resolve())

    def assert_qualified(self) -> None:
        if os.environ.get("GITHUB_ACTIONS", "").lower() != "true":
            raise RuntimeNotQualified(
                "ExperimentalCiRuntime is restricted to GitHub Actions runners."
            )
        if not sys_platform_is_linux():
            raise RuntimeNotQualified("ExperimentalCiRuntime requires a Linux runner.")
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
        process_capability = (
            capabilities.get("process") if isinstance(capabilities, dict) else None
        )
        allowed = (
            process_capability.get("allowed_argv")
            if isinstance(process_capability, dict)
            else None
        )
        if not isinstance(allowed, list) or list(_ALLOWED_ARGV) not in allowed:
            raise ValueError("dispatch contract does not authorize the fixed pytest command")

        limits = contract.get("limits")
        limits = limits if isinstance(limits, dict) else {}
        wall = limits.get("wall_seconds")
        cpu = limits.get("cpu_seconds")
        memory_mb = limits.get("memory_mb")
        output_limit = limits.get("max_output_bytes")
        if type(wall) is not int or not 1 <= wall <= _MAX_WALL_SECONDS:
            raise ValueError(f"wall_seconds must be between 1 and {_MAX_WALL_SECONDS}")
        if type(cpu) is not int or not 1 <= cpu <= _MAX_CPU_SECONDS:
            raise ValueError(f"cpu_seconds must be between 1 and {_MAX_CPU_SECONDS}")
        if type(memory_mb) is not int or not 128 <= memory_mb <= _MAX_MEMORY_MB:
            raise ValueError(f"memory_mb must be between 128 and {_MAX_MEMORY_MB}")
        if type(output_limit) is not int or not 256 <= output_limit <= _MAX_OUTPUT_BYTES:
            raise ValueError(f"max_output_bytes must be between 256 and {_MAX_OUTPUT_BYTES}")

        env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "TMP", "TEMP", "SYSTEMROOT", "WINDIR"}
        }
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        capture_limit = output_limit - _DIAGNOSTIC_RESERVE
        stdout = bytearray()
        stderr = bytearray()
        captured = 0
        termination_reason: str | None = None
        process = subprocess.Popen(
            list(_ALLOWED_ARGV),
            cwd=self.workspace,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            close_fds=True,
            bufsize=0,
            start_new_session=True,
            preexec_fn=lambda: _apply_child_limits(cpu, memory_mb * 1024 * 1024),
        )

        try:
            with selectors.DefaultSelector() as selector:
                assert process.stdout is not None and process.stderr is not None
                for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)

                deadline = time.monotonic() + wall
                while process.poll() is None or selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        termination_reason = "experimental runtime timed out"
                        break
                    if not selector.get_map():
                        time.sleep(min(remaining, 0.05))
                        continue
                    for key, _ in selector.select(min(remaining, 0.1)):
                        remaining_capture = capture_limit - captured
                        chunk = os.read(key.fileobj.fileno(), min(8192, remaining_capture + 1))
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        if len(chunk) > remaining_capture:
                            target = stdout if key.data == "stdout" else stderr
                            if remaining_capture > 0:
                                target.extend(chunk[:remaining_capture])
                                captured += remaining_capture
                            termination_reason = "experimental runtime output limit exceeded"
                            break
                        target = stdout if key.data == "stdout" else stderr
                        target.extend(chunk)
                        captured += len(chunk)
                    if termination_reason:
                        break
        finally:
            if termination_reason:
                _terminate_process_group(process)
            else:
                try:
                    process.wait(timeout=max(0.1, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    termination_reason = "experimental runtime timed out"
                    _terminate_process_group(process)
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()

        if termination_reason:
            diagnostic = ("\n" + termination_reason).encode("utf-8")
            stderr.extend(diagnostic[: max(0, output_limit - len(stdout) - len(stderr))])
            exit_code = 124 if "timed out" in termination_reason else 125
        else:
            exit_code = process.returncode
        return ExecutionResult(
            exit_code=exit_code,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
        )


def sys_platform_is_linux() -> bool:
    # Keep the adapter explicit: RLIMIT_AS/CPU and process-group semantics are Linux-specific.
    import sys

    return sys.platform.startswith("linux")
