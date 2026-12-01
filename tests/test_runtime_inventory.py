import json
import os
import subprocess
import sys
from pathlib import Path

from scripts.diagnostics.runtime_inventory import _parse_cpu_max, _parse_memory_limit


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "diagnostics" / "runtime_inventory.py"


def test_cgroup_memory_parser_handles_limits_and_unlimited_values():
    assert _parse_memory_limit("536870912") == 536870912
    assert _parse_memory_limit("max") is None
    assert _parse_memory_limit(str(1 << 62)) is None
    assert _parse_memory_limit("not-a-number") is None


def test_cgroup_cpu_parser_handles_quota_and_unlimited_values():
    assert _parse_cpu_max("200000 100000") == 2.0
    assert _parse_cpu_max("50000 100000") == 0.5
    assert _parse_cpu_max("max 100000") is None
    assert _parse_cpu_max("broken") is None


def test_runtime_inventory_is_json_and_never_emits_secret_values():
    secret = "do-not-print-this-test-secret"
    environment = os.environ.copy()
    environment["OPENAI_API_KEY"] = secret
    environment["ANTHROPIC_API_KEY"] = secret

    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )

    assert secret not in result.stdout
    assert secret not in result.stderr
    inventory = json.loads(result.stdout)

    assert inventory["schema_version"] == 1
    assert inventory["credential_environment_variable_presence"]["OPENAI_API_KEY"] is True
    assert inventory["credential_environment_variable_presence"]["ANTHROPIC_API_KEY"] is True
    assert inventory["sensitive_values_read"] is False
    assert inventory["network_requests_made"] is False
    assert inventory["external_commands_executed"] is False
    assert "bwrap" in inventory["tools_available"]
    assert "logical_cpu_count" in inventory["resources"]
