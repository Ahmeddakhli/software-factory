"""Central, offline credential redaction and command-line guards.

Redaction never relies on a fixed key prefix: it removes (1) the exact values of the credentials configured in
this process's environment, whatever their format, (2) known credential shapes (``AIza``, ``AQ.``, OAuth, bearer,
JWT, ...), (3) ``name=value`` / header / URL-parameter assignments for credential-like names, and (4) any long
mixed-case-and-digit token that looks like a secret. Hex digests are deliberately left alone.
Over-redaction is the accepted failure mode. Nothing here reads files or uses the network.
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from typing import Iterable

PLACEHOLDER = "[REDACTED]"
CREDENTIAL_ENV_NAMES = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_API_KEY")
_MIN_SECRET_LENGTH = 8

_PREFIXED = re.compile(
    r"AIza[0-9A-Za-z_\-]{16,}"
    r"|AQ\.[0-9A-Za-z_\-.]{16,}"
    r"|ya29\.[0-9A-Za-z_\-.]{16,}"
    r"|sk-[0-9A-Za-z_\-]{16,}"
    r"|gh[pousr]_[0-9A-Za-z]{30,}"
    r"|eyJ[0-9A-Za-z_\-]{8,}\.[0-9A-Za-z_\-]{8,}\.[0-9A-Za-z_\-]{8,}"
)
_ASSIGNMENT = re.compile(
    r"(?i)(?<![A-Za-z0-9])((?:x-goog-api-key|api[_-]?key|apikey|authorization|access[_-]?token|secret|passw(?:or)?d|"
    r"credential|token|key)\s*[:=]\s*(?:bearer\s+|basic\s+)?)(['\"]?)[^\s'\",;&]+"
)
_URL_PARAMETER = re.compile(r"(?i)([?&](?:key|api_key|apikey|access_token|token)=)[^&\s'\"]+")
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-.]{30,}")
_HEX_ONLY = re.compile(r"^[0-9a-fA-F]+$")

_SECRET_FLAG = re.compile(
    r"(?i)^--?(?:api[-_]?key|apikey|key|token|access[-_]?token|secret|passw(?:or)?d|credential|auth(?:orization)?)(?:=|$)"
)
_MODEL_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _classes(token: str) -> int:
    return sum((any(c.islower() for c in token), any(c.isupper() for c in token), any(c.isdigit() for c in token)))


def looks_like_secret(value: object) -> bool:
    """True for a credential-shaped string (known prefix, or a long mixed token that is not a hex digest)."""
    if not isinstance(value, str) or any(ch.isspace() for ch in value.strip()):
        return False
    text = value.strip()
    if _PREFIXED.search(text):
        return True
    return bool(len(text) >= 30 and re.fullmatch(r"[A-Za-z0-9_\-.]+", text) and not _HEX_ONLY.match(text) and _classes(text) >= 3)


def configured_secrets(extra: Iterable[str] = ()) -> list[str]:
    """Exact credential values known to this process (environment plus ``extra``), longest first."""
    values = {os.environ.get(name, "").strip() for name in CREDENTIAL_ENV_NAMES}
    values.update(v.strip() for v in extra if isinstance(v, str))
    return sorted((v for v in values if len(v) >= _MIN_SECRET_LENGTH), key=len, reverse=True)


def redact(text: object, secrets: Iterable[str] = ()) -> str:
    """Return ``text`` with every credential removed; never raises on odd input."""
    value = text if isinstance(text, str) else str(text)
    for secret in configured_secrets(secrets):
        value = value.replace(secret, PLACEHOLDER)
    value = _PREFIXED.sub(PLACEHOLDER, value)
    value = _URL_PARAMETER.sub(lambda m: m.group(1) + PLACEHOLDER, value)
    value = _ASSIGNMENT.sub(lambda m: m.group(1) + PLACEHOLDER, value)

    def long_token(match: re.Match[str]) -> str:
        token = match.group(0)
        if _HEX_ONLY.match(token) or _classes(token) < 3:
            return token
        return PLACEHOLDER

    return _LONG_TOKEN.sub(long_token, value)


def reject_secret_args(argv: Iterable[str]) -> None:
    """Exit (code 2) if a credential is passed on the command line. Never echoes the offending argument."""
    for argument in list(argv):
        if not isinstance(argument, str):
            continue
        env_values = configured_secrets()
        if (
            _SECRET_FLAG.match(argument)
            or looks_like_secret(argument)
            or any(secret in argument for secret in env_values)
        ):
            sys.stderr.write(
                "REFUSED: credentials are never accepted as command-line arguments (they leak into shell history "
                "and process listings). Use the GEMINI_API_KEY environment variable or a hidden prompt. If this was a "
                "real key, treat it as exposed and rotate it.\n"
            )
            raise SystemExit(2)


def require_model_id(value: str) -> str:
    """Validate a model-id argument so a pasted credential can never pass as one."""
    if not isinstance(value, str) or not _MODEL_ID.fullmatch(value) or looks_like_secret(value):
        sys.stderr.write("REFUSED: invalid model id argument\n")
        raise SystemExit(2)
    return value


def format_redacted_traceback(error: BaseException) -> str:
    return redact("".join(traceback.format_exception(type(error), error, error.__traceback__)))


def install_script_guards(argv: Iterable[str] | None = None) -> None:
    """For operator scripts: refuse credential arguments and redact every uncaught traceback."""
    reject_secret_args(sys.argv[1:] if argv is None else argv)

    def hook(exc_type, exc, tb):  # noqa: ANN001
        sys.stderr.write(redact("".join(traceback.format_exception(exc_type, exc, tb))))

    sys.excepthook = hook
