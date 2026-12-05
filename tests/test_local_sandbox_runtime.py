"""LocalSandboxRuntime gate + real-enforcement tests. Keys here are throwaway,
test-only, in tmp_path; no real attestation is created or signed."""
import base64
import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from software_factory import local_sandbox as ls
from software_factory.local_sandbox import Limits, LocalSandboxQualificationGate, run_proof_suite, run_sandboxed
from software_factory.runtime import ExecutionResult, LocalSandboxRuntime, RuntimeNotQualified, runtime_status
from software_factory.sandbox import (
    attestation_signing_payload, build_proof_report, collect_host_fingerprint, REQUIRED_CHECKS,
)

crypto = pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402


def _usable() -> bool:
    if not shutil.which("bwrap") or not shutil.which("systemd-run"):
        return False
    d = Path(tempfile.mkdtemp(prefix="sf-probe-"))
    try:
        return run_sandboxed(["/bin/true"], d).exit_code == 0
    except Exception:
        return False
    finally:
        shutil.rmtree(d, ignore_errors=True)


usable = pytest.mark.skipif(not _usable(), reason="bwrap/seccomp/systemd user scope unavailable")


def _signed_report(adapter_id=None, host=None, passed=True, sign=True):
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    checks = {n: {"status": "Passed" if passed else "Failed", "evidence_digest": "a" * 64} for n in REQUIRED_CHECKS}
    report = build_proof_report(
        adapter_id=adapter_id or ls.ADAPTER_ID,
        host_fingerprint=host or collect_host_fingerprint()["fingerprint"], checks=checks)
    if sign:
        report["qualification_status"] = "qualified"
        report["attestation"] = {"status": "Verified", "signer_id": "test", "algorithm": "Ed25519",
                                 "signature": None, "signature_digest": None}
        sig = key.sign(attestation_signing_payload(report))
        report["attestation"]["signature"] = base64.b64encode(sig).decode()
        report["attestation"]["signature_digest"] = hashlib.sha256(sig).hexdigest()
        report.pop("report_digest")
        from software_factory.sandbox import _canonical
        report["report_digest"] = hashlib.sha256(_canonical(report)).hexdigest()
    return report, pub


def _gate(tmp_path, report, pub, trusted=True):
    rp, tp = tmp_path / "report.json", tmp_path / "trust.json"
    rp.write_text(json.dumps(report))
    signers = {"test": {"algorithm": "Ed25519", "public_key": base64.b64encode(pub if trusted else b"x" * 32).decode()}}
    tp.write_text(json.dumps({"schema_version": 1, "trusted_signers": signers}))
    tp.chmod(0o600)
    return LocalSandboxQualificationGate(rp, tp)


def test_default_runtime_is_disabled_and_status_unchanged():
    with pytest.raises(RuntimeNotQualified):
        LocalSandboxRuntime().assert_qualified()
    with pytest.raises(RuntimeNotQualified):
        LocalSandboxRuntime().execute({})
    assert runtime_status()["local_sandbox_runtime"] == "disabled"


def test_gate_accepts_current_signed_report(tmp_path):
    report, pub = _signed_report()
    _gate(tmp_path, report, pub).assert_qualified()


@pytest.mark.parametrize("case", ["unsigned", "stale_runner", "other_host", "failed_check", "untrusted_key", "tampered", "missing"])
def test_gate_rejects_bad_reports(tmp_path, case):
    kw = {"unsigned": dict(sign=False), "stale_runner": dict(adapter_id="local-bwrap-v2-0000000000000000"),
          "other_host": dict(host="b" * 64), "failed_check": dict(passed=False)}.get(case, {})
    report, pub = _signed_report(**kw)
    if case == "tampered":
        report["checks"]["cleanup"]["evidence_digest"] = "c" * 64
    gate = _gate(tmp_path, report, pub, trusted=case != "untrusted_key")
    if case == "missing":
        gate.report_path.unlink()
    with pytest.raises(RuntimeNotQualified):
        gate.assert_qualified()


def test_unqualified_gate_prevents_any_process_start(tmp_path, monkeypatch):
    report, pub = _signed_report(sign=False)
    monkeypatch.setattr("software_factory.local_sandbox.run_sandboxed",
                        lambda *a, **k: pytest.fail("must not launch"))
    rt = LocalSandboxRuntime(qualification_gate=_gate(tmp_path, report, pub), command_provider=lambda c: ["/bin/true"],
                             workspace_root=tmp_path / "w")
    with pytest.raises(RuntimeNotQualified):
        rt.execute({"x": 1})


def _contract(argv, **over):
    c = {"capabilities": {"network": "deny", "process": {"allowed_argv": [argv], "max_processes": 16}},
         "limits": {"wall_seconds": 20, "cpu_seconds": 20, "memory_mb": 512, "max_output_bytes": 4096}}
    c.update(over)
    return c


class _OkGate:
    def assert_qualified(self):
        return None


@usable
def test_runtime_runs_in_disposable_workspace_and_cleans_up(tmp_path):
    root = tmp_path / "w"
    rt = LocalSandboxRuntime(
        qualification_gate=_OkGate(), workspace_root=root,
        command_provider=lambda c: ["/bin/sh", "-c", "echo hi > out.txt; cat out.txt; ls ~ /home 2>&1 | head -2"],
        artifact_collector=lambda ws: tuple(p.name for p in ws.iterdir()))
    res = rt.execute(_contract(["/bin/sh", "-c", "echo hi > out.txt; cat out.txt; ls ~ /home 2>&1 | head -2"]))
    assert isinstance(res, ExecutionResult) and res.exit_code == 0
    assert res.stdout.startswith("hi") and res.artifacts == ("out.txt",)
    assert list(root.iterdir()) == []  # workspace removed


@usable
def test_runtime_timeout_fails_closed_and_cleans(tmp_path):
    rt = LocalSandboxRuntime(qualification_gate=_OkGate(), workspace_root=tmp_path / "w",
                             command_provider=lambda c: ["/bin/sh", "-c", "sleep 60 & sleep 60"],
                             limits=Limits(wall_seconds=1))
    res = rt.execute(_contract(["/bin/sh", "-c", "sleep 60 & sleep 60"]))
    assert res.exit_code == 124 and "timeout" in res.stderr
    assert list((tmp_path / "w").iterdir()) == []
    out = subprocess.run(["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", "sf-sandbox-*"],
                         capture_output=True, text=True).stdout
    assert "sf-sandbox-" not in out


@usable
def test_runtime_rejects_fixture_ids_and_bad_commands(tmp_path):
    rt = LocalSandboxRuntime(qualification_gate=_OkGate(), workspace_root=tmp_path / "w",
                             command_provider=lambda c: "echo hi")
    with pytest.raises(ValueError):
        rt.execute({}, fixture_id="f")
    with pytest.raises(ValueError):
        rt.execute(_contract(["echo", "hi"]))


@usable
def test_attestor_key_and_factory_db_unreachable_from_sandbox(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir()
    r = run_sandboxed(["/bin/sh", "-c",
                       "ls ~/.software-factory /home/*/.software-factory /proc/1/root 2>&1; "
                       "find / -name '*.sqlite3' -o -name 'owner-ed25519.pem' 2>/dev/null | head"], ws)
    assert "factory.sqlite3" not in r.stdout and "owner-ed25519.pem" not in r.stdout


@usable
def test_seccomp_blocks_dangerous_syscalls_and_nested_userns(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir()
    code = ("import ctypes;l=ctypes.CDLL(None,use_errno=True)\n"
            "for n,nr in (('ptrace',101),('mount',165),('unshare',272),('setns',308),('bpf',321),('keyctl',250)):\n"
            "  print(n,l.syscall(nr,0,0,0,0,0),ctypes.get_errno())\n")
    r = run_sandboxed(["/usr/bin/python3", "-c", code], ws)
    assert r.stdout.count(" -1 1") == 6, r.stdout
    nested = run_sandboxed(["/usr/bin/unshare", "-U", "true"], ws)
    assert nested.exit_code != 0


@usable
def test_shared_cgroup_limits_whole_process_group(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir()
    script = "for i in 1 2 3; do python3 -c 'b=bytearray(100*1024*1024);import time;time.sleep(2)' & done; wait; echo done"
    ok = run_sandboxed(["/bin/sh", "-c", script], ws, Limits(wall_seconds=10, memory_bytes=1 << 30))
    bad = run_sandboxed(["/bin/sh", "-c", script], ws, Limits(wall_seconds=10, memory_bytes=200 << 20))
    assert "done" in ok.stdout and "done" not in bad.stdout and bad.exit_code != 0


@usable
def test_workspace_symlink_and_dotdot_cannot_escape(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir()
    secret = tmp_path / "secret.txt"; secret.write_text("TOPSECRET")
    r = run_sandboxed(["/bin/sh", "-c", f"ln -s {secret} l; cat l; cat ../secret.txt; cat /work/../../{secret.name}"], ws)
    assert "TOPSECRET" not in r.stdout


@usable
def test_proof_suite_passes_and_report_stays_unqualified():
    report, evidence = run_proof_suite()
    assert report["checks_passed"] and report["qualification_status"] == "not_qualified"
    assert report["adapter_id"] == ls.ADAPTER_ID
    for name, check in report["checks"].items():  # digest is computed from the evidence itself
        assert check["evidence_digest"] == ls._digest(evidence[name])


@usable
def test_cpu_quota_is_enforced_per_group(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir()
    free, _ = ls.measure_cpu_seconds(ws, 100)
    quarter, _ = ls.measure_cpu_seconds(ws, 25)
    shared, _ = ls.measure_cpu_seconds(ws, 50, spinners=2)  # 2 spinners, one shared 50% budget
    assert free > 2.4 and quarter < 1.2 and shared < 2.4, (free, quarter, shared)


def _assert_clean(unit):
    residue = ls.unit_residue(unit)
    assert residue["clean"], json.dumps(residue, indent=1)  # preserves pids, states, scope state, time


@usable
def test_cpu_measurement_leaves_no_scope_or_cgroup_members(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir()
    r = run_sandboxed(["/bin/sh", "-c", "sleep 1; echo cpu_seconds=1"], ws, Limits(cpu_quota_percent=25))
    assert r.unit.startswith("sf-sandbox-") and r.teardown
    _assert_clean(r.unit)
    ls.measure_cpu_seconds(ws, 25, spinners=2)  # also exercised through the real measurement path


@usable
def test_timeout_kills_runaway_spinner_and_records_teardown_steps(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir()
    r = run_sandboxed(["/usr/bin/python3", "-c", "while True: pass"], ws, Limits(wall_seconds=2, cpu_quota_percent=25))
    assert r.timed_out
    assert {t[0].split()[2] for t in r.teardown} >= {"kill", "stop", "reset-failed"}
    assert all(isinstance(t[1], int) and t[3] > 0 for t in r.teardown)  # return codes + timestamps kept
    _assert_clean(r.unit)


@usable
def test_cleanup_check_is_not_fooled_by_unrelated_processes_mentioning_the_marker(tmp_path):
    """Regression: the original flake was `pgrep -f cpu_seconds` matching an unrelated host
    process (the invoking shell, whose command line contained the test source). Cleanup is now
    judged by the scope's own cgroup membership, so such a bystander must not matter."""
    ws = tmp_path / "ws"; ws.mkdir()
    bystander = subprocess.Popen(["/bin/sh", "-c", "sleep 20 # cpu_seconds sf-sandbox-"])
    try:
        r = run_sandboxed(["/bin/sh", "-c", "echo cpu_seconds=0"], ws)
        _assert_clean(r.unit)
    finally:
        bystander.kill(); bystander.wait()


@usable
def test_unit_residue_detects_a_real_leftover_scope():
    unit = "sf-sandbox-residue-selftest.scope"
    holder = subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}", "sleep", "30"])
    try:
        import time
        for _ in range(50):
            residue = ls.unit_residue(unit)
            if residue["members"]:
                break
            time.sleep(0.1)
        assert residue["clean"] is False and residue["members"] and residue["members"][0]["pid"] > 0
    finally:
        subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
        holder.kill(); holder.wait()
    assert ls.unit_residue(unit)["clean"]


def test_cpu_proof_is_a_hard_requirement_of_resource_limits():
    import inspect
    assert "cpu_enforced" in inspect.getsource(ls.run_proof_suite)


@usable
def test_unit_residue_reports_members_of_nested_cgroups_and_is_not_clean():
    import time
    unit = "sf-sandbox-nested-selftest.scope"
    script = ('cg=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup); mkdir $cg/child && '
              'sh -c "echo \\$\\$ > $cg/child/cgroup.procs; sleep 20" & sleep 20')
    holder = subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                               "-p", "Delegate=yes", "sh", "-c", script])
    try:
        for _ in range(60):
            residue = ls.unit_residue(unit)
            if any(m["cgroup"] == "child" for m in residue["members"]):
                break
            time.sleep(0.1)
        assert residue["clean"] is False
        assert any(m["cgroup"] == "child" for m in residue["members"]), residue
        assert any(m["cgroup"] == "." for m in residue["members"]), residue
    finally:
        subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
        subprocess.run(["systemctl", "--user", "reset-failed", unit], capture_output=True)
        holder.kill(); holder.wait()
    assert ls.unit_residue(unit)["clean"] is True


@usable
def test_unknown_systemd_state_is_never_clean(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/nonexistent")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent")
    residue = ls.unit_residue("sf-sandbox-does-not-exist.scope")
    assert residue["state_known"] is False and residue["clean"] is False


@usable
def test_process_group_is_not_signalled_after_the_leader_was_reaped(tmp_path, monkeypatch):
    ws = tmp_path / "ws"; ws.mkdir()
    calls = []
    monkeypatch.setattr(ls.os, "killpg", lambda pgid, sig: calls.append(pgid))
    r = run_sandboxed(["/bin/true"], ws)
    assert r.exit_code == 0 and calls == []  # finished normally: no killpg on a reaped pid
    r = run_sandboxed(["/bin/sh", "-c", "sleep 30"], ws, Limits(wall_seconds=1))
    assert r.timed_out and len(calls) >= 1  # still-running leader on timeout is signalled


# ---- contract enforcement and Coordinator integration -------------------------------------------

def _runtime(tmp_path, argv, **kw):
    return LocalSandboxRuntime(qualification_gate=_OkGate(), workspace_root=tmp_path / "w",
                               command_provider=lambda c: argv, **kw)


@usable
@pytest.mark.parametrize("mutate,exc", [
    (lambda c: c["capabilities"].update(network="allow"), RuntimeNotQualified),
    (lambda c: c["capabilities"]["process"].update(allowed_argv=[["/bin/true"]]), ValueError),
    (lambda c: c["capabilities"]["process"].pop("max_processes"), ValueError),
    (lambda c: c["limits"].update(wall_seconds=0), ValueError),
    (lambda c: c["limits"].pop("max_output_bytes"), ValueError),
    (lambda c: c.pop("capabilities"), ValueError),
])
def test_contract_violations_are_refused_before_any_process_starts(tmp_path, monkeypatch, mutate, exc):
    monkeypatch.setattr("software_factory.local_sandbox.run_sandboxed", lambda *a, **k: pytest.fail("launched"))
    contract = _contract(["/bin/echo", "x"])
    mutate(contract)
    with pytest.raises(exc):
        _runtime(tmp_path, ["/bin/echo", "x"]).execute(contract)
    assert not (tmp_path / "w").exists() or list((tmp_path / "w").iterdir()) == []


@usable
def test_contract_limits_are_applied_and_output_is_capped(tmp_path):
    contract = _contract(["/bin/sh", "-c", "yes | head -c 100000"])
    contract["limits"]["max_output_bytes"] = 100
    res = _runtime(tmp_path, ["/bin/sh", "-c", "yes | head -c 100000"]).execute(contract)
    assert len(res.stdout) == 100
    contract = _contract(["/bin/sleep", "30"]); contract["limits"]["wall_seconds"] = 1
    assert _runtime(tmp_path, ["/bin/sleep", "30"]).execute(contract).exit_code == 124
    contract = _contract(["/bin/sh", "-c", "for i in 1 2 3 4 5 6; do sleep 3 & done; wait; echo ok"])
    contract["capabilities"]["process"]["max_processes"] = 3
    res = _runtime(tmp_path, contract["capabilities"]["process"]["allowed_argv"][0]).execute(contract)
    assert "ok" not in res.stdout  # process-count limit from the contract, not the runtime default


def _attempt(tmp_path):
    from test_runtime import make_attempt
    db = tmp_path / "factory.sqlite3"
    return db, make_attempt(db)


def test_coordinator_refuses_unsigned_report_before_claiming_any_lease(tmp_path):
    from software_factory import dispatch_store
    from software_factory.coordinator import build_local_sandbox_coordinator
    db, attempt = _attempt(tmp_path)
    report, pub = _signed_report(sign=False)
    gate = _gate(tmp_path, report, pub)
    coord = build_local_sandbox_coordinator(db, report_path=gate.report_path, trust_store_path=gate.trust_store_path,
                                            command_provider=lambda c: ["python", "-m", "pytest"],
                                            workspace_root=tmp_path / "w")
    with pytest.raises(RuntimeNotQualified):
        coord.run_next(worker_id="implementer-01")
    stored = dispatch_store.get_dispatch_attempt(db, attempt_id=attempt["attempt_id"])
    assert stored["status"] == "Created" and stored["fencing_token"] == 0
    assert not (tmp_path / "w").exists()


@usable
def test_coordinator_with_valid_signed_report_runs_attempt_in_sandbox_and_records_outcome(tmp_path):
    from software_factory import dispatch_store
    from software_factory.coordinator import build_local_sandbox_coordinator
    db, attempt = _attempt(tmp_path)
    report, pub = _signed_report()  # test-only ephemeral key, tmp_path trust store
    gate = _gate(tmp_path, report, pub)
    coord = build_local_sandbox_coordinator(db, report_path=gate.report_path, trust_store_path=gate.trust_store_path,
                                            command_provider=lambda c: ["python", "-m", "pytest"],
                                            workspace_root=tmp_path / "w")
    result = coord.run_next(worker_id="implementer-01")
    assert result["runtime"] == "local-sandbox" and result["status"] in {"Succeeded", "Failed"}
    assert "execution" in result  # the sandbox really ran the contract's argv
    assert dispatch_store.get_dispatch_attempt(db, attempt_id=attempt["attempt_id"])["status"] == result["status"]
    assert list((tmp_path / "w").iterdir()) == []


@usable
def test_coordinator_refuses_when_signed_report_is_for_older_runner(tmp_path):
    from software_factory.coordinator import build_local_sandbox_coordinator
    db, attempt = _attempt(tmp_path)
    report, pub = _signed_report(adapter_id="local-bwrap-v2-0000000000000000")
    gate = _gate(tmp_path, report, pub)
    coord = build_local_sandbox_coordinator(db, report_path=gate.report_path, trust_store_path=gate.trust_store_path,
                                            command_provider=lambda c: ["python", "-m", "pytest"],
                                            workspace_root=tmp_path / "w")
    with pytest.raises(RuntimeNotQualified):
        coord.run_next(worker_id="implementer-01")


def test_cli_exposes_no_local_sandbox_execution_path():
    import software_factory.cli as cli
    src = Path(cli.__file__).read_text()
    assert "LocalSandboxRuntime" not in src and "build_local_sandbox_coordinator" not in src
