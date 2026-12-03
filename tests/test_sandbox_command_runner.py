from __future__ import annotations

import base64
import json

import pytest

from software_factory import sandbox_command_runner as runner


def _payload(argv):
    return {
        "argv": argv,
        "allowed_argv": [argv],
        "limits": {
            "wall_seconds": 30,
            "cpu_seconds": 20,
            "memory_mb": 512,
            "max_output_bytes": 65536,
        },
        "max_processes": 4,
        "workspace": str(runner._WORKSPACE),
    }


def test_runner_rejects_shell_interpreters_even_if_listed_as_allowed():
    with pytest.raises(runner.RunnerInputError, match="shell interpreters"):
        runner._validate_payload(_payload(["bash", "-lc", "echo unsafe"]))


def test_runner_rejects_inline_code_interpreter_flags_even_if_listed_as_allowed():
    with pytest.raises(runner.RunnerInputError, match="inline-code"):
        runner._validate_payload(_payload(["python", "-c", "print('unsafe')"]))


def test_runner_rejects_argv_not_exactly_present_in_allowlist():
    payload = _payload(["python", "-V"])
    payload["allowed_argv"] = [["python", "--version"]]
    with pytest.raises(runner.RunnerInputError, match="not exactly authorized"):
        runner._validate_payload(payload)


def test_runner_payload_decoder_rejects_unknown_fields():
    payload = _payload(["python", "-V"])
    payload["unexpected"] = True
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    with pytest.raises(runner.RunnerInputError, match="invalid schema"):
        runner._decode_payload(encoded)


def test_runner_payload_decoder_accepts_exact_bounded_schema():
    payload = _payload(["python", "-V"])
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")

    assert runner._decode_payload(encoded) == payload
