from __future__ import annotations

import io
import sys

import pytest

from software_factory.cli import _confirm_approval_decision, main


class _InteractiveInput(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_approval_decision_requires_interactive_terminal(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("approval-123\n"))
    with pytest.raises(ValueError, match="interactive terminal"):
        _confirm_approval_decision("approval-123", "Approved")


def test_approval_decision_requires_exact_full_id(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _InteractiveInput("approval-1234\n"))
    with pytest.raises(ValueError, match="did not match"):
        _confirm_approval_decision("approval-123", "Approved")
    assert "changes an authorization record" in capsys.readouterr().out


def test_approval_decision_accepts_exact_full_id(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _InteractiveInput("approval-123\n"))
    _confirm_approval_decision("approval-123", "Revoked")
    assert "Type the complete approval ID" in capsys.readouterr().out


def test_noninteractive_approval_cli_never_calls_decision_service(monkeypatch, capsys):
    called = False

    def forbidden(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("approval decision service must not be called")

    monkeypatch.setattr("software_factory.cli.service.decide_approval", forbidden)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    result = main([
        "approval", "approve",
        "--id", "00000000-0000-4000-8000-000000000001",
        "--expected-version", "0",
        "--allow-caller-asserted-local",
    ])

    assert result == 2
    assert called is False
    assert "interactive terminal" in capsys.readouterr().err


def test_local_caller_asserted_approval_is_disabled_without_explicit_opt_in(monkeypatch, capsys):
    called = False

    def forbidden(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("approval decision service must not be called")

    monkeypatch.setattr("software_factory.cli.service.decide_approval", forbidden)
    monkeypatch.setattr(sys, "stdin", _InteractiveInput("approval-123\\n"))
    result = main([
        "approval", "approve",
        "--id", "approval-123",
        "--expected-version", "0",
    ])

    assert result == 2
    assert called is False
    assert "caller-asserted local approval decisions are disabled by default" in capsys.readouterr().err


def test_explicit_local_approval_opt_in_still_requires_exact_interactive_confirmation(monkeypatch, capsys):
    called = False

    def forbidden(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("wrong confirmation must not call decision service")

    monkeypatch.setattr("software_factory.cli.service.decide_approval", forbidden)
    monkeypatch.setattr(sys, "stdin", _InteractiveInput("different-approval\\n"))
    result = main([
        "approval", "approve",
        "--id", "approval-123",
        "--expected-version", "0",
        "--allow-caller-asserted-local",
    ])

    assert result == 2
    assert called is False
    assert "did not match" in capsys.readouterr().err
