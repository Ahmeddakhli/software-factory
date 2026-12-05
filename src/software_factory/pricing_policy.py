"""Versioned, source-pinned worst-case price model for remote inference.

Prices come only from a policy file whose SHA-256 is pinned out of band by the owner. A caller's cost
estimate is never trusted, a missing/zero/mismatched price rejects the request, and nothing here assumes
a model or tier is free. The worst case is computed from the explicit token caps.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_HEX = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class PricingPolicyError(ValueError):
    """Raised when a price cannot be established from the pinned policy."""


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise PricingPolicyError(f"duplicate JSON key: {key}")
        out[key] = value
    return out


_LOAD_TOKEN = object()


class PricingPolicy:
    """Only ``PricingPolicy.load`` can construct one, so the out-of-band pinned digest is always checked."""

    def __init__(self, document: dict[str, Any], sha256: str, *, now: datetime | None = None,
                 max_age_days: int = 90, _token: object = None) -> None:
        if _token is not _LOAD_TOKEN:
            raise PricingPolicyError("construct a PricingPolicy only with PricingPolicy.load(path, expected_sha256=...)")
        if set(document) != {"schema_version", "policy_version", "provider_id", "currency", "source", "models"}:
            raise PricingPolicyError("pricing policy schema is invalid")
        if document["schema_version"] != 1 or document["currency"] != "USD":
            raise PricingPolicyError("unsupported pricing policy schema or currency")
        for key in ("policy_version", "provider_id"):
            if not isinstance(document[key], str) or not _ID.fullmatch(document[key]):
                raise PricingPolicyError(f"{key} is invalid")
        source = document["source"]
        if (
            not isinstance(source, dict) or set(source) != {"url", "retrieved_at", "document_sha256"}
            or not isinstance(source["url"], str) or not source["url"].startswith("https://")
            or not isinstance(source["document_sha256"], str) or not _HEX.fullmatch(source["document_sha256"])
        ):
            raise PricingPolicyError("pricing policy must pin its https source, retrieval time and document digest")
        try:
            retrieved = datetime.fromisoformat(source["retrieved_at"])
        except (TypeError, ValueError) as error:
            raise PricingPolicyError("source retrieved_at is invalid") from error
        if retrieved.tzinfo is None:
            raise PricingPolicyError("source retrieved_at needs a timezone")
        current = now or datetime.now(timezone.utc)
        self._retrieved, self._max_age = retrieved, timedelta(days=max_age_days)
        self._check_fresh(current)
        models = document["models"]
        if not isinstance(models, dict) or not models:
            raise PricingPolicyError("pricing policy has no models")
        rate_keys = ("input_microusd_per_million_tokens", "output_microusd_per_million_tokens")
        for model_id, entry in models.items():
            base = {"model_version", *rate_keys}
            if not _ID.fullmatch(model_id) or not isinstance(entry, dict):
                raise PricingPolicyError(f"price entry for {model_id!r} is invalid")
            tier = entry.get("tier", "paid")
            if tier == "paid":
                valid = set(entry) == base and all(type(entry[k]) is int and entry[k] > 0 for k in rate_keys)
            elif tier == "free_declared":
                # A zero price is never inferred: it needs an explicit, dated owner declaration that is pinned
                # (and bound into the approval) with the rest of the policy.
                declaration = entry.get("declaration")
                valid = (
                    set(entry) == base | {"tier", "declaration"}
                    and all(type(entry[k]) is int and entry[k] == 0 for k in rate_keys)
                    and isinstance(declaration, dict)
                    and set(declaration) == {"declared_by", "declared_at", "statement"}
                    and all(isinstance(v, str) and v.strip() for v in declaration.values())
                )
            else:
                valid = False
            if not valid or not isinstance(entry.get("model_version"), str) or not _ID.fullmatch(entry["model_version"]):
                raise PricingPolicyError(
                    f"price entry for {model_id!r} is invalid (paid: positive integer rates; "
                    "free_declared: zero rates plus an owner declaration)")
        self._doc, self.sha256 = document, sha256
        self.policy_version, self.provider_id = document["policy_version"], document["provider_id"]

    def _check_fresh(self, current: datetime) -> None:
        if self._retrieved > current + timedelta(minutes=5) or current - self._retrieved > self._max_age:
            raise PricingPolicyError("pricing policy is stale or from the future")

    @classmethod
    def load(cls, path: str | Path, *, expected_sha256: str, **kwargs: Any) -> "PricingPolicy":
        if not isinstance(expected_sha256, str) or not _HEX.fullmatch(expected_sha256):
            raise PricingPolicyError("expected_sha256 must be pinned out of band")
        target = Path(path).expanduser()
        try:
            descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError as error:
            raise PricingPolicyError("pricing policy could not be opened safely") from error
        try:
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024 or stat.S_IMODE(info.st_mode) & 0o022
                    or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())):
                raise PricingPolicyError("pricing policy must be a private regular file <=64 KiB owned by this user")
            raw = os.read(descriptor, 64 * 1024 + 1)
        finally:
            os.close(descriptor)
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise PricingPolicyError("pricing policy digest differs from the pinned digest")
        try:
            document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise PricingPolicyError("pricing policy is not valid JSON") from error
        if not isinstance(document, dict):
            raise PricingPolicyError("pricing policy must be an object")
        return cls(document, expected_sha256, _token=_LOAD_TOKEN, **kwargs)

    def tier_for(self, model_id: str) -> str:
        entry = self._doc["models"].get(model_id)
        if entry is None:
            raise PricingPolicyError(f"no price for model {model_id!r}")
        return entry.get("tier", "paid")

    def worst_case_microusd(self, *, provider_id: str, model_id: str, model_version: str,
                            policy_version: str, max_input_tokens: int, max_output_tokens: int) -> int:
        """Ceil((in*rate_in + out*rate_out)/1e6); rejects any missing or mismatched identity."""
        if provider_id != self.provider_id or policy_version != self.policy_version:
            raise PricingPolicyError("pricing policy provider or version does not match the request")
        self._check_fresh(datetime.now(timezone.utc))  # freshness is re-checked on every price lookup
        entry = self._doc["models"].get(model_id)
        if entry is None:
            raise PricingPolicyError(f"no price for model {model_id!r}")
        if entry["model_version"] != model_version:
            raise PricingPolicyError("priced model version does not match the requested model version")
        if any(type(v) is not int or v < 1 for v in (max_input_tokens, max_output_tokens)):
            raise PricingPolicyError("token caps must be positive integers")
        total = (max_input_tokens * entry["input_microusd_per_million_tokens"]
                 + max_output_tokens * entry["output_microusd_per_million_tokens"])
        return -(-total // 1_000_000)
