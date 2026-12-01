"""Fail-closed layered policy resolution for Factory operations."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

LAYERS = ("factory", "project", "role", "task", "environment", "skill")
_GRANTING_LAYERS = ("factory", "project", "role", "task", "environment")
_ACTION = re.compile(r"^[a-z][a-z0-9_.:-]{0,127}$")


class PolicyError(ValueError):
    """Raised when a policy document is malformed or unsafe."""


def normalize_policy(policy: Any) -> dict[str, dict[str, list[str]]]:
    """Validate and normalize all policy layers; absent layers grant nothing."""
    if not isinstance(policy, dict):
        raise PolicyError("policy document must be an object")
    if any(not isinstance(layer, str) for layer in policy):
        raise PolicyError("policy layer names must be strings")
    unknown_layers = set(policy) - set(LAYERS)
    if unknown_layers:
        raise PolicyError(f"unknown policy layers: {', '.join(sorted(unknown_layers))}")

    normalized: dict[str, dict[str, list[str]]] = {}
    for layer in LAYERS:
        rules = policy.get(layer, {})
        if not isinstance(rules, dict):
            raise PolicyError(f"policy layer {layer} must be an object")
        if any(not isinstance(rule, str) for rule in rules):
            raise PolicyError(f"rule names in {layer} must be strings")
        unknown_rules = set(rules) - {"allow", "deny"}
        if unknown_rules:
            raise PolicyError(
                f"unknown rules in {layer}: {', '.join(sorted(unknown_rules))}"
            )
        layer_rules: dict[str, list[str]] = {}
        for effect in ("allow", "deny"):
            values = rules.get(effect, [])
            if not isinstance(values, list):
                raise PolicyError(f"{layer}.{effect} must be an array")
            actions = []
            for value in values:
                if not isinstance(value, str):
                    raise PolicyError(f"{layer}.{effect} entries must be strings")
                action = value.strip()
                if not _ACTION.fullmatch(action):
                    raise PolicyError(f"invalid exact action in {layer}.{effect}: {value!r}")
                if action not in actions:
                    actions.append(action)
            layer_rules[effect] = sorted(actions)
        if layer == "skill" and layer_rules["allow"]:
            raise PolicyError("skills cannot grant permissions; skill.allow must be empty")
        normalized[layer] = layer_rules
    return normalized


def resolve_policy(policy: Any, action: str) -> dict[str, Any]:
    """Resolve one exact action. Explicit deny wins; all granting layers must allow."""
    if not isinstance(action, str) or not _ACTION.fullmatch(action):
        raise PolicyError("action must be a valid exact action identifier")

    normalized = normalize_policy(policy)
    denied_by = [
        layer for layer in LAYERS
        if action in normalized[layer]["deny"]
    ]
    missing_grants = [
        layer for layer in _GRANTING_LAYERS
        if action not in normalized[layer]["allow"]
    ]
    canonical = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    policy_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    if denied_by:
        decision = "deny"
        reason_code = "explicit_deny"
    elif missing_grants:
        decision = "deny"
        reason_code = "missing_grant"
    else:
        decision = "allow"
        reason_code = "all_required_layers_granted"

    return {
        "action": action,
        "decision": decision,
        "reason_code": reason_code,
        "denied_by": denied_by,
        "missing_grants": missing_grants,
        "policy_digest": policy_digest,
    }


def load_policy(path: str | Path) -> dict[str, dict[str, list[str]]]:
    """Read and validate a UTF-8 JSON policy document."""
    policy_path = Path(path).expanduser()
    try:
        document = json.loads(policy_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise PolicyError(f"policy file not found: {policy_path}") from error
    except json.JSONDecodeError as error:
        raise PolicyError(f"invalid JSON at line {error.lineno}, column {error.colno}") from error
    except UnicodeDecodeError as error:
        raise PolicyError("policy file must be UTF-8") from error
    return normalize_policy(document)
