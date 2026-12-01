"""Bounded Linux namespace preflight; this is not a sandbox qualification.

Each probe asks the installed util-linux unshare command to start a
short-lived /bin/true process in a namespace. No shell is used, no
network traffic is generated, and no host files or settings are changed.
Only booleans and coarse failure categories are emitted.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from typing import Any

TIMEOUT_SECONDS = 5
PROBES: dict[str, tuple[str, ...]] = {
    "user_and_mount_namespaces": ("--user", "--map-root-user", "--mount"),
    "network_namespace": ("--user", "--map-root-user", "--net"),
    "pid_namespace": ("--user", "--map-root-user", "--pid"),
}


def _run_probe(unshare_path: str, flags: tuple[str, ...]) -> dict[str, Any]:
    command = [unshare_path, *flags, "--fork", "/bin/true"]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=TIMEOUT_SECONDS,
            env={"PATH": os.defpath},
        )
    except subprocess.TimeoutExpired:
        return {"available": False, "reason": "timeout"}
    except OSError:
        return {"available": False, "reason": "execution_error"}

    if result.returncode == 0:
        return {"available": True, "reason": None}

    diagnostic = f"{result.stderr}\n{result.stdout}".lower()
    if "operation not permitted" in diagnostic or "permission denied" in diagnostic:
        reason = "permission_denied"
    elif "invalid argument" in diagnostic or "unrecognized option" in diagnostic:
        reason = "unsupported"
    else:
        reason = "probe_failed"
    return {"available": False, "reason": reason}


def build_preflight() -> dict[str, Any]:
    if platform.system() != "Linux":
        return {
            "schema_version": 1,
            "platform_supported": False,
            "unshare_available": False,
            "probes": {},
            "qualification_status": "not_qualified",
            "limitations": ["Linux namespace preflight only"],
        }

    unshare_path = shutil.which("unshare")
    if not unshare_path:
        probes = {
            name: {"available": False, "reason": "unshare_unavailable"}
            for name in PROBES
        }
    else:
        probes = {
            name: _run_probe(unshare_path, flags)
            for name, flags in PROBES.items()
        }

    return {
        "schema_version": 1,
        "platform_supported": True,
        "unshare_available": unshare_path is not None,
        "probes": probes,
        "qualification_status": "not_qualified",
        "limitations": [
            "Namespace creation alone does not prove filesystem isolation.",
            "No seccomp, capability, cgroup, resource, or egress policy is tested.",
            "No worker code or project files are executed or mounted.",
            "A successful preflight is not authorization to run untrusted code.",
        ],
    }


def main() -> int:
    print(json.dumps(build_preflight(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
