"""Real bwrap enforcement tests (skipped where bwrap/userns are unavailable)."""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from software_factory.local_sandbox import Limits, run_proof_suite, run_sandboxed
from software_factory.sandbox import REQUIRED_CHECKS, validate_proof_report

def _bwrap_usable() -> bool:
    if not shutil.which("bwrap"):
        return False
    from software_factory.local_sandbox import build_bwrap_argv
    probe = Path(tempfile.mkdtemp(prefix="sf-probe-"))
    try:
        return subprocess.run(build_bwrap_argv(["/bin/true"], probe), capture_output=True).returncode == 0
    finally:
        shutil.rmtree(probe, ignore_errors=True)


if not _bwrap_usable():
    pytest.skip("bwrap with user namespaces unavailable", allow_module_level=True)


@pytest.fixture()
def ws():
    d = Path(tempfile.mkdtemp(prefix="sf-test-ws-"))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_host_home_and_factory_db_invisible(ws):
    r = run_sandboxed(["/bin/sh", "-c", "ls /home; test -e ~/.software-factory; echo rc=$?; ls ~/.ssh 2>&1"], ws)
    assert "rc=1" in r.stdout and "dakhli" not in r.stdout


def test_network_denied(ws):
    r = run_sandboxed(["/usr/bin/python3", "-c",
                       "import socket;s=socket.socket();s.settimeout(2);s.connect(('1.1.1.1',80))"], ws)
    assert r.exit_code != 0 and "OSError" in r.stderr


def test_timeout_kills_tree_and_returns(ws):
    r = run_sandboxed(["/bin/sh", "-c", "sleep 60 & sleep 60"], ws, Limits(wall_seconds=1))
    assert r.timed_out


def test_missing_workspace_rejected():
    with pytest.raises(Exception):
        run_sandboxed(["/bin/true"], Path("/nonexistent-ws"))


def test_proof_suite_all_passed_and_report_valid():
    report, evidence = run_proof_suite()
    assert set(report["checks"]) == set(REQUIRED_CHECKS) == set(evidence)
    assert report["checks_passed"], {k: v["status"] for k, v in report["checks"].items()}
    # unsigned reports must stay not_qualified
    assert report["qualification_status"] == "not_qualified"
    json.dumps(evidence)
