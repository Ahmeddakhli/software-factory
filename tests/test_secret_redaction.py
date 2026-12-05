"""Offline tests with SYNTHETIC fake secrets only (never a real credential)."""
import ast
import json
import pathlib
import re
import subprocess
import sys
import traceback

import pytest

from software_factory import experimental_full_flow as ff
from software_factory import secret_redaction as sr
from software_factory.gemini_text_adapter import GeminiHttpsTransport, GeminiTextAdapterError, GeminiTextModelAdapter
from test_gemini_text_adapter import descriptor, request

# Synthetic, clearly fake values in several shapes. None is a real credential.
FAKE_AIZA = "AIza" + "FakeFakeFake0123456789abcdefXYZ"
FAKE_AQ = "AQ." + "FakeFakeFake0123456789abcdefXYZ"
FAKE_UNKNOWN = "zz9Fake" + "Unknown0123456789ABCDEFghijkl"  # no known prefix at all
ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in sr.CREDENTIAL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("secret", [FAKE_AIZA, FAKE_AQ, FAKE_UNKNOWN])
@pytest.mark.parametrize("template", [
    "plain {s} text", "x-goog-api-key: {s}", "Authorization: Bearer {s}", "api_key={s}",
    "https://example.invalid/v1?key={s}&alt=json", '{{"apiKey": "{s}"}}', "GEMINI_API_KEY='{s}'",
])
def test_known_shapes_and_assignments_are_redacted(secret, template):
    assert secret not in sr.redact(template.format(s=secret))


def test_aq_prefixed_credentials_are_covered_without_relying_on_a_fixed_prefix():
    assert FAKE_AQ not in ff.redact(f"stderr: failed with {FAKE_AQ}")
    assert FAKE_UNKNOWN not in sr.redact(f"leaked {FAKE_UNKNOWN} here")  # generic mixed-token rule


def test_exact_configured_value_is_redacted_whatever_its_format(monkeypatch):
    odd = "only-lowercase-and-dashes-secret"  # no prefix, not mixed-case: only the exact-value rule can catch it
    monkeypatch.setenv("GEMINI_API_KEY", odd)
    assert odd not in sr.redact(f"value was {odd}!")
    assert odd not in ff.redact(f"value was {odd}!")
    assert sr.redact(f"value was {odd}!").count(sr.PLACEHOLDER) == 1


def test_hex_digests_and_ordinary_text_are_preserved():
    digest = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    text = f"stdout_sha256 {digest} Ran 3 tests in 0.001s OK"
    assert sr.redact(text) == text


def test_looks_like_secret_distinguishes_digests_and_words():
    assert sr.looks_like_secret(FAKE_AIZA) and sr.looks_like_secret(FAKE_UNKNOWN)
    assert not sr.looks_like_secret("a" * 64) and not sr.looks_like_secret("slugify") and not sr.looks_like_secret("two words")


@pytest.mark.parametrize("argv", [
    ["--api-key", "x"], ["--api-key=whatever"], ["--token", "x"], ["--password=x"], ["--secret", "x"], ["-key", "x"],
    [FAKE_AIZA], [FAKE_AQ], [FAKE_UNKNOWN],
])
def test_credentials_on_the_command_line_are_rejected_without_echo(argv, capsys):
    with pytest.raises(SystemExit) as stop:
        sr.reject_secret_args(argv)
    assert stop.value.code == 2
    seen = capsys.readouterr()
    for secret in (FAKE_AIZA, FAKE_AQ, FAKE_UNKNOWN):
        assert secret not in seen.out + seen.err


def test_exact_environment_value_in_argv_is_rejected(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "plain-env-secret-value")
    with pytest.raises(SystemExit):
        sr.reject_secret_args(["--idea", "prefix plain-env-secret-value suffix"])


def test_normal_operator_arguments_are_accepted():
    sr.reject_secret_args(["run", "--pricing-sha256", "a" * 64, "--owner-self-review", "--i-approve-one-live-call",
                           "--idea", "Write a function that adds two numbers together"])
    assert sr.require_model_id("gemini-3.5-flash-lite") == "gemini-3.5-flash-lite"
    for bad in (FAKE_AQ, "has space", "../x", ""):
        with pytest.raises(SystemExit):
            sr.require_model_id(bad)


def test_traceback_formatting_and_excepthook_redact(monkeypatch, capsys):
    try:
        raise RuntimeError(f"boom {FAKE_AQ}")
    except RuntimeError as error:
        assert FAKE_AQ not in sr.format_redacted_traceback(error)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    sr.install_script_guards([])
    try:
        raise RuntimeError(f"boom {FAKE_AIZA}")
    except RuntimeError as error:
        sys.excepthook(type(error), error, error.__traceback__)
    assert FAKE_AIZA not in capsys.readouterr().err


class _Boom:
    def __init__(self, error):
        self.error = error

    def post_json(self, *args, **kwargs):
        raise self.error


def _adapter(transport, key):
    return GeminiTextModelAdapter(descriptor=descriptor(), model_id="gemini-3.5-flash-lite", api_key=key, transport=transport)


@pytest.mark.parametrize("secret", [FAKE_AQ, FAKE_UNKNOWN])
def test_adapter_failures_never_expose_the_credential_or_chain_it(secret):
    err = RuntimeError(f"transport blew up with x-goog-api-key: {secret}")
    adapter = _adapter(_Boom(err), secret)
    with pytest.raises(GeminiTextAdapterError) as caught:
        adapter.invoke(request())
    error = caught.value
    rendered = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    assert secret not in str(error) and secret not in repr(error) and secret not in rendered
    assert error.__cause__ is None and error.__context__ is None  # the original exception is not chained
    assert secret not in repr(adapter) and secret not in str(adapter)


def test_default_https_transport_failures_carry_no_credential_or_header(monkeypatch):
    import urllib.error

    class Opener:
        def open(self, req, timeout=None):
            raise urllib.error.URLError(f"unreachable {req.get_header('X-goog-api-key')}")

    transport = GeminiHttpsTransport()
    transport._opener = Opener()
    adapter = _adapter(transport, FAKE_AQ)
    with pytest.raises(GeminiTextAdapterError) as caught:
        adapter.invoke(request())
    rendered = "".join(traceback.format_exception(type(caught.value), caught.value, caught.value.__traceback__))
    assert FAKE_AQ not in rendered


def test_operator_scripts_do_not_define_credential_arguments():
    forbidden = re.compile(r"(?i)(api|secret|pass|cred|auth|token|(^|-)key)")
    names = []
    for path in sorted(ROOT.glob("scripts/fullflow_*.py")) + [ROOT / "scripts/gemini_model_version.py"]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument":
                names += [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
    assert names, "expected to find the scripts' arguments"
    assert not [n for n in names if n.startswith("-") and forbidden.search(n.lstrip("-"))]


def test_operator_scripts_install_the_guards():
    for name in ("fullflow_live.py", "fullflow_setup.py", "fullflow_site.py", "fullflow_run.py",
                 "fullflow_live_save.py", "gemini_model_version.py"):
        assert "install_script_guards" in (ROOT / "scripts" / name).read_text(), name


def test_a_script_refuses_a_credential_argument_before_doing_anything():
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/fullflow_live.py"), "prepare", "--pricing-sha256", FAKE_AQ],
        capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"},
    )
    assert result.returncode == 2
    assert FAKE_AQ not in result.stdout + result.stderr and "never accepted" in result.stderr
