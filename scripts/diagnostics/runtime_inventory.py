"""Read-only, secret-safe host capability inventory.

This script never prints environment variable values, invokes external commands,
opens credential files, or makes network requests.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from pathlib import Path
from typing import Any

TOOLS = (
    "git",
    "bwrap",
    "podman",
    "docker",
    "unshare",
    "firejail",
    "nsjail",
    "uv",
    "specify",
    "opencode",
    "aider",
    "claude",
    "cursor",
    "ollama",
    "codex",
)

CREDENTIAL_ENV_NAMES = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "AZURE_CLIENT_ID",
)


def _read_text(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def _memory_info() -> dict[str, int | None]:
    values: dict[str, int | None] = {"total_bytes": None, "available_bytes": None}
    raw = _read_text("/proc/meminfo")
    if not raw:
        return values

    parsed: dict[str, int] = {}
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].rstrip(":") in {"MemTotal", "MemAvailable"}:
            try:
                parsed[parts[0].rstrip(":")] = int(parts[1]) * 1024
            except ValueError:
                continue

    values["total_bytes"] = parsed.get("MemTotal")
    values["available_bytes"] = parsed.get("MemAvailable")
    return values


def _parse_memory_limit(raw: str | None) -> int | None:
    if not raw or raw == "max":
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    # cgroup v1 commonly uses a huge sentinel for "unlimited".
    if value >= 1 << 60:
        return None
    return value if value > 0 else None


def _parse_cpu_max(raw: str | None) -> float | None:
    if not raw:
        return None
    parts = raw.split()
    if len(parts) != 2 or parts[0] == "max":
        return None
    try:
        quota, period = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if quota <= 0 or period <= 0:
        return None
    return round(quota / period, 3)


def _cgroup_limits() -> dict[str, int | float | None]:
    memory = _parse_memory_limit(_read_text("/sys/fs/cgroup/memory.max"))
    if memory is None:
        memory = _parse_memory_limit(_read_text("/sys/fs/cgroup/memory/memory.limit_in_bytes"))

    cpu = _parse_cpu_max(_read_text("/sys/fs/cgroup/cpu.max"))
    if cpu is None:
        quota_raw = _read_text("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
        period_raw = _read_text("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
        try:
            quota, period = int(quota_raw or ""), int(period_raw or "")
            if quota > 0 and period > 0:
                cpu = round(quota / period, 3)
        except ValueError:
            pass

    return {"memory_limit_bytes": memory, "cpu_quota_cores": cpu}


def build_inventory() -> dict[str, Any]:
    try:
        disk_free = shutil.disk_usage(Path.cwd()).free
    except OSError:
        disk_free = None

    return {
        "schema_version": 1,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python_version": platform.python_version(),
            "python_executable_available": bool(sys.executable),
        },
        "resources": {
            "logical_cpu_count": os.cpu_count(),
            "memory": _memory_info(),
            "cgroup": _cgroup_limits(),
            "current_filesystem_free_bytes": disk_free,
        },
        "process": {
            "is_root": bool(hasattr(os, "geteuid") and os.geteuid() == 0),
        },
        "tools_available": {name: shutil.which(name) is not None for name in TOOLS},
        "credential_environment_variable_presence": {
            name: name in os.environ for name in CREDENTIAL_ENV_NAMES
        },
        "sensitive_values_read": False,
        "network_requests_made": False,
        "external_commands_executed": False,
    }


def main() -> int:
    print(json.dumps(build_inventory(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
