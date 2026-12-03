"""Trusted in-sandbox launcher for one dispatch-authorized process.

This module is copied into a fresh, isolated ACA sandbox by the trusted host.
It never runs on the Factory host and never invokes a shell. The exact argv and
limits are supplied by the validated dispatch contract.
"""
from __future__ import annotations

import base64
import json
import os
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:
    import resource
except ImportError:  # pragma: no cover - Linux ACA images must provide resource
    resource = None

_MAX_WALL_SECONDS = 600
_MAX_CPU_SECONDS = 600
_MAX_MEMORY_MB = 8192
_MAX_PROCESSES = 128
_MAX_OUTPUT_BYTES = 1024 * 1024
_MAX_ARGV_ITEMS = 128
_MAX_ARG_CHARS = 4096
_DIAGNOSTIC_RESERVE = 128
_WORKSPACE = Path("/tmp/sf-workspace")


class RunnerInputError(ValueError):
    pass


def _decode_payload(encoded: str) -> dict[str, Any]:
    if not isinstance(encoded, str) or not encoded or len(encoded) > 256 * 1024:
        raise RunnerInputError("runner payload is missing or oversized")
    try:
        raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
        value = json.loads(raw)
    except (UnicodeEncodeError, ValueError, json.JSONDecodeError) as error:
        raise RunnerInputError("runner payload is not valid base64 JSON") from error
    if not isinstance(value, dict) or set(value) != {
        "argv", "allowed_argv", "limits", "max_processes", "workspace"
    }:
        raise RunnerInputError("runner payload has an invalid schema")
    return value


def _validate_payload(payload: dict[str, Any]) -> tuple[list[str], dict[str, int], int, Path]:
    argv = payload["argv"]
    allowed = payload["allowed_argv"]
    if (
        not isinstance(argv, list)
        or not argv
        or len(argv) > _MAX_ARGV_ITEMS
        or any(
            not isinstance(item, str)
            or not item
            or "\x00" in item
            or len(item) > _MAX_ARG_CHARS
            for item in argv
        )
        or sum(len(item) for item in argv) > 32_768
    ):
        raise RunnerInputError("argv is invalid or exceeds its bounded size")
    if (
        not isinstance(allowed, list)
        or not allowed
        or any(
            not isinstance(item, list)
            or not item
            or any(not isinstance(part, str) or not part or "\x00" in part for part in item)
            for item in allowed
        )
        or argv not in allowed
    ):
        raise RunnerInputError("argv is not exactly authorized by the dispatch contract")

    shell_names = {"sh", "bash", "dash", "zsh", "fish", "cmd", "cmd.exe", "powershell", "pwsh"}
    inline_flags = {
        "python": {"-c"},
        "python3": {"-c"},
        "node": {"-e", "--eval"},
        "ruby": {"-e"},
        "php": {"-r"},
    }
    for authorized_argv in allowed:
        executable = Path(authorized_argv[0]).name.lower()
        if executable in shell_names:
            raise RunnerInputError("shell interpreters are not permitted by dispatch schema v1")
        if any(flag in authorized_argv[1:] for flag in inline_flags.get(executable, set())):
            raise RunnerInputError("inline-code interpreter flags are not permitted by dispatch schema v1")
    limits = payload["limits"]
    required_limits = {"wall_seconds", "cpu_seconds", "memory_mb", "max_output_bytes"}
    if not isinstance(limits, dict) or set(limits) != required_limits:
        raise RunnerInputError("resource limits have an invalid schema")
    bounds = {
        "wall_seconds": (1, _MAX_WALL_SECONDS),
        "cpu_seconds": (1, _MAX_CPU_SECONDS),
        "memory_mb": (128, _MAX_MEMORY_MB),
        "max_output_bytes": (256, _MAX_OUTPUT_BYTES),
    }
    normalized: dict[str, int] = {}
    for key, (minimum, maximum) in bounds.items():
        value = limits[key]
        if type(value) is not int or not minimum <= value <= maximum:
            raise RunnerInputError(f"resource limit {key} is outside its approved range")
        normalized[key] = value
    max_processes = payload["max_processes"]
    if type(max_processes) is not int or not 1 <= max_processes <= _MAX_PROCESSES:
        raise RunnerInputError("max_processes is outside its approved range")
    workspace = payload["workspace"]
    if workspace != str(_WORKSPACE):
        raise RunnerInputError("workspace path does not match the fixed sandbox workspace")
    if os.name != "posix" or resource is None or not hasattr(os, "geteuid"):
        raise RunnerInputError("runner requires Linux resource limits and process-group support")
    if os.geteuid() == 0:
        raise RunnerInputError("project commands must run as a non-root sandbox user")
    if not _WORKSPACE.is_dir() or _WORKSPACE.is_symlink():
        raise RunnerInputError("verified workspace directory is missing or unsafe")
    return argv, normalized, max_processes, _WORKSPACE


def _apply_limits(cpu_seconds: int, memory_bytes: int, max_processes: int) -> None:
    assert resource is not None
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
    resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
    resource.setrlimit(resource.RLIMIT_NPROC, (max_processes + 1, max_processes + 1))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (100 * 1024 * 1024, 100 * 1024 * 1024))


def _terminate_group(process: subprocess.Popen[bytes]) -> None:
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


def run_command(payload: dict[str, Any]) -> dict[str, Any]:
    argv, limits, max_processes, workspace = _validate_payload(payload)
    output_limit = limits["max_output_bytes"]
    capture_limit = output_limit - _DIAGNOSTIC_RESERVE
    stdout = bytearray()
    stderr = bytearray()
    captured = 0
    termination_reason: str | None = None
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/tmp/sf-home",
        "TMPDIR": "/tmp",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "CI": "1",
    }
    Path(env["HOME"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    process = subprocess.Popen(
        argv,
        cwd=workspace,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        close_fds=True,
        bufsize=0,
        start_new_session=True,
        preexec_fn=lambda: _apply_limits(
            limits["cpu_seconds"],
            limits["memory_mb"] * 1024 * 1024,
            max_processes,
        ),
    )
    deadline = time.monotonic() + limits["wall_seconds"]
    try:
        with selectors.DefaultSelector() as selector:
            assert process.stdout is not None and process.stderr is not None
            for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, name)
            while process.poll() is None or selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    termination_reason = "command timed out"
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
                        termination_reason = "command output limit exceeded"
                        break
                    target = stdout if key.data == "stdout" else stderr
                    target.extend(chunk)
                    captured += len(chunk)
                if termination_reason:
                    break
    finally:
        if termination_reason:
            _terminate_group(process)
        else:
            try:
                process.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                termination_reason = "command timed out"
                _terminate_group(process)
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
    return {
        "exit_code": exit_code,
        "stdout": stdout.decode("utf-8", errors="replace"),
        "stderr": stderr.decode("utf-8", errors="replace"),
        "timed_out": termination_reason == "command timed out",
        "output_limited": termination_reason == "command output limit exceeded",
    }


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 2 or arguments[0] != "--payload-base64":
        print("invalid sandbox runner arguments", file=sys.stderr)
        return 2
    try:
        payload = _decode_payload(arguments[1])
        result = run_command(payload)
    except Exception as error:
        print(json.dumps({
            "exit_code": 126,
            "stdout": "",
            "stderr": f"sandbox runner rejected execution: {type(error).__name__}",
            "timed_out": False,
            "output_limited": False,
        }, sort_keys=True, separators=(",", ":")))
        return 0
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through the runtime contract
    raise SystemExit(main())
