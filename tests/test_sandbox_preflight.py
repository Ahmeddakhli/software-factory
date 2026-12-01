from __future__ import annotations

import subprocess

from scripts.diagnostics import sandbox_preflight


def test_non_linux_host_does_not_attempt_namespace_probe(monkeypatch):
    monkeypatch.setattr(sandbox_preflight.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        sandbox_preflight.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not run")),
    )

    result = sandbox_preflight.build_preflight()

    assert result["platform_supported"] is False
    assert result["qualification_status"] == "not_qualified"
    assert result["probes"] == {}


def test_missing_unshare_reports_unavailable_without_execution(monkeypatch):
    monkeypatch.setattr(sandbox_preflight.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sandbox_preflight.shutil, "which", lambda _: None)
    monkeypatch.setattr(
        sandbox_preflight.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not run")),
    )

    result = sandbox_preflight.build_preflight()

    assert result["unshare_available"] is False
    assert all(
        probe["reason"] == "unshare_unavailable"
        for probe in result["probes"].values()
    )


def test_successful_probe_uses_fixed_command_without_shell(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(sandbox_preflight.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sandbox_preflight.shutil, "which", lambda _: "/usr/bin/unshare")
    monkeypatch.setattr(sandbox_preflight.subprocess, "run", fake_run)

    result = sandbox_preflight.build_preflight()

    assert len(calls) == 3
    assert all("shell" not in call[1] or call[1]["shell"] is False for call in calls)
    assert all(call[1]["timeout"] == sandbox_preflight.TIMEOUT_SECONDS for call in calls)
    assert all(call[1]["env"] == {"PATH": sandbox_preflight.os.defpath} for call in calls)
    assert all(call[0][-1] == "/bin/true" for call in calls)
    assert all(probe["available"] for probe in result["probes"].values())
    assert result["qualification_status"] == "not_qualified"


def test_permission_failure_is_classified_without_leaking_stderr(monkeypatch):
    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "unshare: Operation not permitted")

    monkeypatch.setattr(sandbox_preflight.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sandbox_preflight.shutil, "which", lambda _: "/usr/bin/unshare")
    monkeypatch.setattr(sandbox_preflight.subprocess, "run", fake_run)

    result = sandbox_preflight.build_preflight()

    assert all(
        probe == {"available": False, "reason": "permission_denied"}
        for probe in result["probes"].values()
    )
    assert "Operation not permitted" not in str(result)
