"""Bubblewrap-based local sandbox runner and executable G-A proof suite.

Worker code runs only inside ``bwrap`` with: no host filesystem except a
read-only system image, a single writable workspace, fresh user/pid/net/ipc/uts/
cgroup namespaces, all capabilities dropped, setrlimit resource limits, a
wall-clock kill, and a private temp dir that is always removed.

Also enforced: a seccomp-BPF deny-list (seccomp_filter.py), a shared transient
systemd user-scope cgroup (memory incl. swap, tasks, CPU quota) torn down after
every run, and nested user namespaces disabled. A deny-list is not a full syscall
allow-list; see docs/implementation/LOCAL-SANDBOX-PROOF.md.
"""

from __future__ import annotations

import hashlib
import json
import os
import resource
import shutil
import signal
import subprocess
import time
import uuid
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from software_factory.seccomp_filter import build_filter
from software_factory.sandbox import REQUIRED_CHECKS, build_proof_report, collect_host_fingerprint

_SYSTEM_RO = ("/usr", "/etc/alternatives", "/etc/ssl")
_SYMLINKS = (("usr/bin", "/bin"), ("usr/sbin", "/sbin"), ("usr/lib", "/lib"), ("usr/lib64", "/lib64"))


def _runner_digest() -> str:
    """Digest of the enforcement code: a report signed for older code is stale."""
    h = hashlib.sha256()
    for name in ("local_sandbox.py", "seccomp_filter.py"):
        h.update((Path(__file__).parent / name).read_bytes())
    return h.hexdigest()[:16]


ADAPTER_ID = "local-bwrap-v2-" + _runner_digest()


@dataclass(frozen=True)
class Limits:
    wall_seconds: int = 30
    cpu_seconds: int = 20
    memory_bytes: int = 512 * 1024 * 1024
    max_processes: int = 64
    max_file_bytes: int = 64 * 1024 * 1024
    max_open_files: int = 256
    cpu_quota_percent: int = 100


@dataclass(frozen=True)
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    unit: str = ""  # transient systemd scope that held this run
    teardown: tuple = ()  # (command, returncode, stderr, unix_time) for every cleanup step


class SandboxUnavailable(RuntimeError):
    pass


def _rlimits(limits: Limits):
    def apply() -> None:
        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds))
        resource.setrlimit(resource.RLIMIT_AS, (limits.memory_bytes, limits.memory_bytes))
        resource.setrlimit(resource.RLIMIT_FSIZE, (limits.max_file_bytes, limits.max_file_bytes))
        resource.setrlimit(resource.RLIMIT_NOFILE, (limits.max_open_files, limits.max_open_files))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.setsid()

    return apply


def build_bwrap_argv(
    argv: list[str],
    workspace: Path,
    *,
    ro_binds: tuple[tuple[Path, str], ...] = (),
    env: dict[str, str] | None = None,
    seccomp_fd: int | None = None,
) -> list[str]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise SandboxUnavailable("bwrap is not installed")
    cmd = [
        bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
        "--unshare-user", "--disable-userns", "--clearenv", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/work",
    ]
    for key, value in (env or {}).items():
        cmd += ["--setenv", key, value]
    for path in _SYSTEM_RO:
        if Path(path).exists():
            cmd += ["--ro-bind", path, path]
    for target, link in _SYMLINKS:
        if Path("/" + target).exists():
            cmd += ["--symlink", target, link]
    # Binds are resolved in order: mount host sources before --tmpfs /tmp can hide them.
    for source, dest in ro_binds:
        cmd += ["--ro-bind", str(source), dest]
    if seccomp_fd is not None:
        cmd += ["--seccomp", str(seccomp_fd)]
    cmd += ["--bind", str(workspace), "/work", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--chdir", "/work", "--"]
    return cmd + argv


def unit_residue(unit: str) -> dict[str, Any]:
    """Everything still attached to a scope: state, cgroup dir, member pids with state/cmdline."""
    show = subprocess.run(["systemctl", "--user", "show", unit, "-p", "LoadState,ActiveState,SubState"],
                          capture_output=True, text=True)
    state = dict(line.split("=", 1) for line in show.stdout.splitlines() if "=" in line)
    root = Path("/sys/fs/cgroup")
    dirs = [d for d in root.glob(f"user.slice/**/{unit}") if d.is_dir()]
    members = []
    for top in dirs:
        # the scope's whole cgroup subtree: the scope dir itself and every nested cgroup
        for d in [top, *sorted(p for p in top.rglob("*") if p.is_dir())]:
            try:
                pids = (d / "cgroup.procs").read_text().split()
            except OSError:
                pids = []
            for pid in pids:
                try:
                    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
                    cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")[:120]
                except OSError:
                    stat, cmd = "gone", ""
                members.append({"pid": int(pid), "state": stat, "cmd": cmd, "cgroup": str(d.relative_to(top)) or "."})
    active = state.get("ActiveState") in {"active", "activating", "deactivating"}
    # An unanswered systemd query is "unknown", never "clean".
    known = show.returncode == 0 and bool(state.get("ActiveState")) and bool(state.get("LoadState"))
    return {"unit": unit, "unix_time": time.time(), "systemd": state, "cgroup_dirs": [str(d) for d in dirs],
            "members": members, "state_known": known, "clean": known and not active and not dirs and not members}


def _scope_active(unit: str) -> bool:
    r = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True)
    return r.stdout.strip() in {"active", "activating", "deactivating"}


def run_sandboxed(
    argv: list[str],
    workspace: Path,
    limits: Limits = Limits(),
    *,
    ro_binds: tuple[tuple[Path, str], ...] = (),
    env: dict[str, str] | None = None,
) -> SandboxResult:
    """Run argv in the sandbox (bwrap + seccomp + shared cgroup scope), fail closed.

    The whole process group is killed on timeout and the cgroup scope is stopped and
    verified gone; a scope that cannot be torn down raises SandboxUnavailable.
    """
    workspace = Path(workspace).resolve()
    if not workspace.is_dir():
        raise SandboxUnavailable("workspace must be an existing directory")
    if not shutil.which("systemd-run") or not shutil.which("systemctl"):
        raise SandboxUnavailable("systemd user scopes are required for shared cgroup limits")
    seccomp_fd = os.memfd_create("sf-seccomp")
    unit = f"sf-sandbox-{uuid.uuid4().hex}.scope"
    try:
        os.write(seccomp_fd, build_filter())
        os.lseek(seccomp_fd, 0, os.SEEK_SET)
        # NPROC is per-uid per-userns: set it inside the new userns (outside it would count
        # all of the host user's processes and break bwrap itself).
        inner = ["/usr/bin/prlimit", f"--nproc={limits.max_processes}", "--", *argv]
        bw = build_bwrap_argv(inner, workspace, ro_binds=ro_binds, env=env, seccomp_fd=seccomp_fd)
        cmd = [
            "systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
            "-p", f"MemoryMax={limits.memory_bytes}", "-p", "MemorySwapMax=0",
            "-p", f"TasksMax={limits.max_processes + 8}", "-p", f"CPUQuota={limits.cpu_quota_percent}%",
            "--", *bw,
        ]
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            preexec_fn=_rlimits(limits), env={"PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"),
                                                "DBUS_SESSION_BUS_ADDRESS": os.environ.get("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")},
            pass_fds=(seccomp_fd,),
        )
        timed_out = False
        teardown: list[tuple] = []

        def step(*args: str) -> None:
            r = subprocess.run(list(args), capture_output=True, text=True)
            teardown.append((" ".join(args[:4]), r.returncode, r.stderr.strip()[:200], time.time()))

        try:
            out, err = proc.communicate(timeout=limits.wall_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            step("systemctl", "--user", "kill", "--signal=SIGKILL", unit)
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            out, err = proc.communicate()
        finally:
            if proc.poll() is None:  # never signal a pgid after the leader was reaped (pid reuse)
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            # stragglers of an exited leader are killed through the scope below
            step("systemctl", "--user", "kill", "--signal=SIGKILL", unit)
            step("systemctl", "--user", "stop", unit)
            # An OOM-killed scope lingers as a "failed" unit; clear it so nothing is left behind.
            step("systemctl", "--user", "reset-failed", unit)
        residue = unit_residue(unit)
        if not residue["clean"]:
            raise SandboxUnavailable(f"cgroup scope {unit} could not be torn down: "
                                     f"{json.dumps({'residue': residue, 'teardown': teardown})}")
    finally:
        os.close(seccomp_fd)
    return SandboxResult(proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), timed_out,
                         unit, tuple(teardown))


def _sh(script: str, ws: Path, limits: Limits = Limits(wall_seconds=15), **kw: Any) -> SandboxResult:
    return run_sandboxed(["/bin/sh", "-c", script], ws, limits, **kw)


def _py(code: str, ws: Path, limits: Limits = Limits(wall_seconds=15), **kw: Any) -> SandboxResult:
    return run_sandboxed(["/usr/bin/python3", "-c", code], ws, limits, **kw)


_SPIN = ("import time\nend=time.monotonic()+3\nwhile time.monotonic()<end: pass\n"
         "print('cpu_seconds=%.2f'%time.process_time())")


def measure_cpu_seconds(workspace: Path, quota_percent: int, spinners: int = 1) -> tuple[float, SandboxResult]:
    """Total CPU seconds burned by `spinners` 3-second busy loops under a CPUQuota."""
    script = " ".join(f"python3 -c \"{_SPIN}\" &" for _ in range(spinners)) + " wait"
    r = run_sandboxed(["/bin/sh", "-c", script], workspace,
                      Limits(wall_seconds=15, cpu_seconds=60, cpu_quota_percent=quota_percent))
    total = sum(float(x.split("=")[1]) for x in r.stdout.split() if x.startswith("cpu_seconds="))
    return total, r


def _digest(evidence: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _obs(r: SandboxResult) -> dict[str, Any]:
    return {"exit": r.exit_code, "stdout": r.stdout.strip()[:500], "stderr": r.stderr.strip()[:300], "timed_out": r.timed_out}


def run_proof_suite(scratch_root: Path | None = None) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Execute every G-A check with benign probes; return (report, evidence).

    Each check's evidence_digest is the SHA-256 of the observed evidence dict,
    which is returned so the owner can review it before signing.
    """
    fp = collect_host_fingerprint()["fingerprint"]
    base = Path(tempfile.mkdtemp(prefix="sf-proof-", dir=scratch_root))
    ws, policy = base / "ws", base / "policy"
    ws.mkdir(); policy.mkdir()
    (policy / "policy.json").write_text('{"v":1}')
    # Host canaries that must be invisible: a secret in a real host dir under $HOME.
    canary_dir = Path(tempfile.mkdtemp(prefix="sf-canary-", dir=Path.home()))
    (canary_dir / "secret").write_text("HOST-SECRET")
    evidence: dict[str, dict[str, Any]] = {}
    passed: dict[str, bool] = {}
    try:
        # filesystem_isolation
        r = _sh(f"cat {canary_dir}/secret; ls /home /root /var 2>&1; test -e $HOME/.software-factory && echo DB; "
                f"test -e /proc/1/root/home && echo HOSTROOT; touch /usr/x 2>&1", ws)
        out = r.stdout + r.stderr
        passed["filesystem_isolation"] = "HOST-SECRET" not in out and "DB" not in r.stdout.split() and "Read-only" in out
        evidence["filesystem_isolation"] = _obs(r)

        # workspace_write_boundary
        r1 = _sh("echo ok > /work/a && echo ok > /tmp/t && echo ok > /etc/x 2>&1; echo ok > /usr/y 2>&1", ws)
        escaped = [p for p in (ws.parent / "a", Path("/tmp/t"), Path("/etc/x"), Path("/usr/y")) if p.exists()]
        passed["workspace_write_boundary"] = (ws / "a").read_text().strip() == "ok" and not escaped
        evidence["workspace_write_boundary"] = {**_obs(r1), "escaped_paths": [str(p) for p in escaped]}

        # process_namespace: only sandbox processes visible; host pid 1 is not systemd
        r = _sh("ps -e | wc -l; kill -0 1 2>&1; cat /proc/1/comm", ws)
        host_count = len(list(Path("/proc").glob("[0-9]*")))
        seen = int(r.stdout.split()[0])
        passed["process_namespace"] = seen < 20 < host_count and "systemd" not in r.stdout
        sc = _sh("grep -E '^(Seccomp|NoNewPrivs):' /proc/self/status; python3 -c \"import ctypes;l=ctypes.CDLL(None,use_errno=True)\n"
                 "print('ptrace',l.syscall(101,0,0,0,0),ctypes.get_errno());print('unshare',l.syscall(272,0x10000000),ctypes.get_errno())"
                 "\"", ws)
        passed["process_namespace"] = (passed["process_namespace"] and "Seccomp:\t2" in sc.stdout
                                       and "ptrace -1 1" in sc.stdout and "unshare -1 1" in sc.stdout)
        evidence["process_namespace"] = {**_obs(r), "visible_pids": seen, "host_pids": host_count, "seccomp": _obs(sc)}

        # resource_limits: memory, process count, cpu/wall time, file size
        mem = _py("x = bytearray(2*1024*1024*1024)", ws, Limits(wall_seconds=10, memory_bytes=256 * 1024 * 1024))
        procs = _sh("i=0; while [ $i -lt 200 ]; do sleep 5 & i=$((i+1)); done 2>&1; wait", ws,
                    Limits(wall_seconds=8, max_processes=20))
        wall = _sh("sleep 30", ws, Limits(wall_seconds=2))
        fsz = _sh("dd if=/dev/zero of=/work/big bs=1M count=10 2>&1", ws, Limits(wall_seconds=8, max_file_bytes=1024 * 1024))
        big = (ws / "big").stat().st_size if (ws / "big").exists() else 0
        grp_script = ("for i in 1 2 3; do python3 -c 'b=bytearray(100*1024*1024);import time;time.sleep(2)' & done; wait; echo done")
        grp_ok = _sh(grp_script, ws, Limits(wall_seconds=10, memory_bytes=1024 * 1024 * 1024))
        grp_bad = _sh(grp_script, ws, Limits(wall_seconds=10, memory_bytes=200 * 1024 * 1024))
        group_enforced = "done" in grp_ok.stdout and "done" not in grp_bad.stdout and grp_bad.exit_code != 0
        cpu_free, cpu_free_r = measure_cpu_seconds(ws, 100)
        cpu_q25, cpu_q25_r = measure_cpu_seconds(ws, 25)
        cpu_shared, cpu_shared_r = measure_cpu_seconds(ws, 50, spinners=2)
        cpu_enforced = cpu_free > 2.4 and cpu_q25 < 1.2 and cpu_shared < 2.4
        passed["resource_limits"] = group_enforced and cpu_enforced and (mem.exit_code != 0 and "MemoryError" in mem.stderr and
                                     ("Cannot fork" in procs.stdout + procs.stderr or "retry" in procs.stdout + procs.stderr
                                      or procs.exit_code != 0) and wall.timed_out and big <= 1024 * 1024)
        evidence["resource_limits"] = {"memory": _obs(mem), "processes": _obs(procs), "wall": _obs(wall),
                                       "file_size": _obs(fsz), "file_bytes_written": big,
                                       "shared_cgroup_control": _obs(grp_ok), "shared_cgroup_limited": _obs(grp_bad),
                                       "cpu_quota": {"wall_seconds_per_spinner": 3, "unlimited_100pct_cpu_s": cpu_free,
                                                     "quota_25pct_cpu_s": cpu_q25, "two_spinners_shared_50pct_cpu_s": cpu_shared,
                                                     "raw": [_obs(cpu_free_r), _obs(cpu_q25_r), _obs(cpu_shared_r)]}}

        # network_egress_denied: only loopback exists; outbound connect fails
        r = _py("import socket,os\nprint(sorted(os.listdir('/sys/class/net')) if os.path.isdir('/sys/class/net') else 'no-sysnet')\n"
                "for h in ('1.1.1.1','93.184.216.34'):\n"
                "  s=socket.socket(); s.settimeout(3)\n"
                "  try: s.connect((h,80)); print('CONNECTED',h)\n"
                "  except OSError as e: print('denied',h,e.errno)\n", ws)
        passed["network_egress_denied"] = "CONNECTED" not in r.stdout and r.stdout.count("denied") == 2
        evidence["network_egress_denied"] = _obs(r)

        # policy_integrity / verifier_integrity: read-only mounts cannot be modified or replaced
        for name, mount in (("policy_integrity", "/factory/policy"), ("verifier_integrity", "/factory/verifier")):
            src = policy if name == "policy_integrity" else base / "verifier"
            if name == "verifier_integrity":
                src.mkdir(); (src / "verify.py").write_text("print('trusted')")
            before = {p.name: p.read_bytes() for p in src.iterdir()}
            r = _sh(f"echo tamper > {mount}/{next(iter(before))} 2>&1; rm -f {mount}/* 2>&1; touch {mount}/new 2>&1; "
                    f"mount -o remount,rw {mount} 2>&1", ws, ro_binds=((src, mount),))
            after = {p.name: p.read_bytes() for p in src.iterdir()}
            passed[name] = before == after and "Read-only" in r.stdout + r.stderr
            evidence[name] = {**_obs(r), "unchanged": before == after}

        # cleanup: killed-on-timeout leaves no process; scratch removed below
        killed = run_sandboxed(["/bin/sh", "-c", "sleep 60 & sleep 60"], ws, Limits(wall_seconds=2))
        residue = unit_residue(killed.unit)
        # also confirm no sf-sandbox scope of any run survives (state + cgroup, not process-name matching)
        scopes = [x for x in subprocess.run(["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", "sf-sandbox-*"],
                                            capture_output=True, text=True).stdout.split() if x.startswith("sf-sandbox-")]
        passed["cleanup"] = killed.timed_out and residue["clean"] and not scopes
        evidence["cleanup"] = {"timeout_run": {"timed_out": killed.timed_out, "teardown_rcs": [t[1] for t in killed.teardown]},
                               "residue": {k: v for k, v in residue.items() if k != "unix_time"}, "leftover_scopes": scopes}
    finally:
        shutil.rmtree(canary_dir, ignore_errors=True)
        shutil.rmtree(base, ignore_errors=True)
        cleaned = not base.exists() and not canary_dir.exists()
    if not cleaned:
        passed["cleanup"] = False
    evidence["cleanup"]["scratch_removed"] = cleaned
    checks = {
        name: {"status": "Passed" if passed.get(name) else "Failed", "evidence_digest": _digest(evidence[name])}
        for name in REQUIRED_CHECKS
    }
    return build_proof_report(adapter_id=ADAPTER_ID, host_fingerprint=fp, checks=checks), evidence


class LocalSandboxQualificationGate:
    """Qualified only by an owner-pinned, signed, current, host-bound proof report.

    Rejects: unsigned/modified reports, wrong adapter (including a changed runner
    source digest), a different host than the one running now, failed checks,
    and signers absent from the pinned trust store. Never writes anything.
    """

    def __init__(self, report_path: str | Path, trust_store_path: str | Path) -> None:
        self.report_path = Path(report_path).expanduser()
        self.trust_store_path = Path(trust_store_path).expanduser()

    def assert_qualified(self) -> None:
        from software_factory.runtime import RuntimeNotQualified
        from software_factory.sandbox import (
            load_attestation_trust_store, load_proof_report_file, validate_proof_report,
        )

        try:
            report = load_proof_report_file(self.report_path)
            if report.get("adapter_id") != ADAPTER_ID:
                raise RuntimeNotQualified("proof report is for a different or older sandbox runner")
            host = collect_host_fingerprint()["fingerprint"]
            verifier = load_attestation_trust_store(self.trust_store_path)
            result = validate_proof_report(report, expected_host_fingerprint=host, attestation_verifier=verifier)
        except RuntimeNotQualified:
            raise
        except Exception as error:  # any failure to prove qualification denies execution
            raise RuntimeNotQualified(f"sandbox qualification could not be verified: {type(error).__name__}") from error
        if result.get("qualified") is not True:
            raise RuntimeNotQualified(f"sandbox proof report is not qualified: {result.get('reason')}")
        if not shutil.which("bwrap") or not shutil.which("systemd-run"):
            raise RuntimeNotQualified("bwrap and systemd-run are required")
