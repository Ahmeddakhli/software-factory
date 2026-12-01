"""Strict, dependency-free validation for declarative project manifests.

Manifest data is descriptive only. This module never executes declared commands.
"""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

_SCHEMA_VERSION = 1
_PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
_REPOSITORY_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
_ALLOWED_TOP_LEVEL = {
    "schema_version",
    "project_id",
    "name",
    "repository",
    "workspace",
    "stack",
    "commands",
    "policy",
    "discovery",
}
_COMMAND_NAMES = {"build", "test", "lint"}
_ALLOWED_POLICY = {"network", "secrets", "protected_paths"}
_ALLOWED_DISCOVERY = {"source_state", "notes"}


class ManifestError(ValueError):
    """Raised when a project manifest is malformed or unsafe."""


def validate_manifest(data: Any) -> dict[str, Any]:
    """Validate a manifest and return a detached normalized dictionary."""
    if not isinstance(data, dict):
        raise ManifestError("manifest must be a JSON object")

    _reject_unknown(data, _ALLOWED_TOP_LEVEL, "manifest")
    required = _ALLOWED_TOP_LEVEL
    missing = required - data.keys()
    if missing:
        raise ManifestError(f"missing manifest fields: {', '.join(sorted(missing))}")

    if type(data["schema_version"]) is not int or data["schema_version"] != _SCHEMA_VERSION:
        raise ManifestError(f"unsupported schema_version: {data['schema_version']!r}")

    project_id = _string(data["project_id"], "project_id")
    if not _PROJECT_ID.fullmatch(project_id):
        raise ManifestError("project_id must be a lowercase slug (letters, digits, ., _, -)")
    name = _string(data["name"], "name")

    repository = data["repository"]
    if not isinstance(repository, dict):
        raise ManifestError("repository must be an object")
    _reject_unknown(repository, {"provider", "owner", "name", "default_branch", "visibility"}, "repository")
    if set(repository) != {"provider", "owner", "name", "default_branch", "visibility"}:
        raise ManifestError("repository must define provider, owner, name, default_branch, and visibility")
    provider = _string(repository["provider"], "repository.provider")
    if provider != "github":
        raise ManifestError("repository.provider currently supports only 'github'")
    owner = _string(repository["owner"], "repository.owner")
    repo_name = _string(repository["name"], "repository.name")
    if not _REPOSITORY_PART.fullmatch(owner) or not _REPOSITORY_PART.fullmatch(repo_name):
        raise ManifestError("repository owner and name contain unsupported characters")
    default_branch = _string(repository["default_branch"], "repository.default_branch")
    visibility = repository["visibility"]
    if not isinstance(visibility, str) or visibility not in {"public", "private", "internal", "unknown"}:
        raise ManifestError("repository.visibility must be public, private, internal, or unknown")

    workspace = data["workspace"]
    if not isinstance(workspace, dict):
        raise ManifestError("workspace must be an object")
    _reject_unknown(workspace, {"root"}, "workspace")
    if set(workspace) != {"root"}:
        raise ManifestError("workspace must define root (a relative path or null)")
    root = workspace["root"]
    if root is not None:
        root = _string(root, "workspace.root")
        _relative_path(root, "workspace.root", allow_dot=True)

    stack = data["stack"]
    if not isinstance(stack, dict):
        raise ManifestError("stack must be an object")
    _reject_unknown(stack, {"language", "runtime"}, "stack")
    if set(stack) != {"language", "runtime"}:
        raise ManifestError("stack must define language and runtime")
    language = _optional_string(stack["language"], "stack.language")
    runtime = _optional_string(stack["runtime"], "stack.runtime")

    commands = data["commands"]
    if not isinstance(commands, dict):
        raise ManifestError("commands must be an object")
    _reject_unknown(commands, _COMMAND_NAMES, "commands")
    normalized_commands: dict[str, list[list[str]]] = {}
    for command_name in sorted(_COMMAND_NAMES):
        entries = commands.get(command_name, [])
        if not isinstance(entries, list):
            raise ManifestError(f"commands.{command_name} must be an array")
        normalized_entries = []
        for index, argv in enumerate(entries):
            if not isinstance(argv, list) or not argv:
                raise ManifestError(f"commands.{command_name}[{index}] must be a non-empty argv array")
            normalized_argv = [_string(part, f"commands.{command_name}[{index}]") for part in argv]
            if any("\x00" in part for part in normalized_argv):
                raise ManifestError(f"commands.{command_name}[{index}] contains a NUL byte")
            normalized_entries.append(normalized_argv)
        normalized_commands[command_name] = normalized_entries

    policy = data["policy"]
    if not isinstance(policy, dict):
        raise ManifestError("policy must be an object")
    _reject_unknown(policy, _ALLOWED_POLICY, "policy")
    if set(policy) != _ALLOWED_POLICY:
        raise ManifestError("policy must define network, secrets, and protected_paths")
    if policy["network"] != "deny":
        raise ManifestError("policy.network must be 'deny' in schema v1")
    if policy["secrets"] != "none":
        raise ManifestError("policy.secrets must be 'none' in schema v1")
    protected_paths = policy["protected_paths"]
    if not isinstance(protected_paths, list):
        raise ManifestError("policy.protected_paths must be an array")
    normalized_protected_paths = [
        _relative_path(_string(path, "policy.protected_paths[]"), "policy.protected_paths[]")
        for path in protected_paths
    ]

    discovery = data["discovery"]
    if not isinstance(discovery, dict):
        raise ManifestError("discovery must be an object")
    _reject_unknown(discovery, _ALLOWED_DISCOVERY, "discovery")
    if set(discovery) != _ALLOWED_DISCOVERY:
        raise ManifestError("discovery must define source_state and notes")
    source_state = discovery["source_state"]
    if not isinstance(source_state, str) or source_state not in {"unknown", "empty", "populated"}:
        raise ManifestError("discovery.source_state must be unknown, empty, or populated")
    notes = _string(discovery["notes"], "discovery.notes", allow_empty=True)

    return {
        "schema_version": _SCHEMA_VERSION,
        "project_id": project_id,
        "name": name,
        "repository": {
            "provider": provider,
            "owner": owner,
            "name": repo_name,
            "default_branch": default_branch,
            "visibility": visibility,
        },
        "workspace": {"root": root},
        "stack": {"language": language, "runtime": runtime},
        "commands": normalized_commands,
        "policy": {
            "network": "deny",
            "secrets": "none",
            "protected_paths": normalized_protected_paths,
        },
        "discovery": {"source_state": source_state, "notes": notes},
    }


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Read and validate a UTF-8 JSON manifest."""
    manifest_path = Path(path).expanduser()
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ManifestError(f"manifest file not found: {manifest_path}") from error
    except json.JSONDecodeError as error:
        raise ManifestError(f"invalid JSON at line {error.lineno}, column {error.colno}") from error
    except UnicodeDecodeError as error:
        raise ManifestError("manifest must be UTF-8") from error
    return validate_manifest(data)


def _reject_unknown(data: dict[str, Any], allowed: set[str], label: str) -> None:
    unknown = set(data) - allowed
    if unknown:
        raise ManifestError(f"unknown {label} fields: {', '.join(sorted(unknown))}")


def _string(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ManifestError(f"{field} must be a string")
    cleaned = value.strip()
    if not allow_empty and not cleaned:
        raise ManifestError(f"{field} must not be empty")
    return cleaned


def _optional_string(value: Any, field: str) -> str | None:
    return None if value is None else _string(value, field)


def diagnose_manifest(data: Any) -> dict[str, Any]:
    """Return deterministic onboarding findings; never inspect or execute project code."""
    manifest = validate_manifest(data)
    findings: list[dict[str, str]] = []

    source_state = manifest["discovery"]["source_state"]
    if source_state == "empty":
        findings.append({
            "code": "repository_empty",
            "severity": "blocking",
            "message": "The repository is empty; project requirements and initial source structure must be established.",
        })
    elif source_state == "unknown":
        findings.append({
            "code": "repository_state_unknown",
            "severity": "blocking",
            "message": "Repository contents have not been inspected; source state must be established.",
        })

    if manifest["workspace"]["root"] is None:
        findings.append({
            "code": "workspace_root_unknown",
            "severity": "blocking",
            "message": "The project workspace root has not been identified.",
        })

    if manifest["stack"]["language"] is None or manifest["stack"]["runtime"] is None:
        findings.append({
            "code": "stack_incomplete",
            "severity": "warning",
            "message": "Language and runtime are not fully identified.",
        })

    if not manifest["commands"]["test"]:
        findings.append({
            "code": "test_command_unknown",
            "severity": "warning",
            "message": "No test command has been established.",
        })

    if not manifest["commands"]["build"]:
        findings.append({
            "code": "build_command_unknown",
            "severity": "info",
            "message": "No build command is registered; confirm whether this project requires one.",
        })

    status = (
        "needs_discovery"
        if any(item["severity"] == "blocking" for item in findings)
        else "ready_for_specification"
    )
    return {
        "project_id": manifest["project_id"],
        "repository": f'{manifest["repository"]["owner"]}/{manifest["repository"]["name"]}',
        "status": status,
        "findings": findings,
        "execution_performed": False,
    }


def _relative_path(value: str, field: str, *, allow_dot: bool = False) -> str:
    path = PurePosixPath(value)
    if value == "." and allow_dot:
        return "."
    if path.is_absolute() or value in {"", "."} or ".." in path.parts:
        raise ManifestError(f"{field} must be a safe, non-empty relative path")
    if "\\" in value or ":" in path.parts[0]:
        raise ManifestError(f"{field} must use a relative POSIX path")
    return path.as_posix()
