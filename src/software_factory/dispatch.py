"""Strict, non-executing validation for Worker dispatch contracts."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

_SCHEMA_VERSION = 1
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SOURCE_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ROLES = {"planner", "implementer", "verifier", "reviewer"}
_TOP_LEVEL = {
    "schema_version", "dispatch_id", "attempt_id", "project_id",
    "work_item_id", "work_item_version", "worker_id", "role",
    "task_digest", "policy_digest", "approval_ids", "created_at",
    "expires_at", "capabilities", "limits", "workspace", "contract_digest",
}
_REQUIRED_TOP_LEVEL = _TOP_LEVEL - {"contract_digest", "workspace"}


class DispatchContractError(ValueError):
    """Raised when a dispatch contract is malformed or exceeds the MVP contract."""


def validate_dispatch_contract(data: Any) -> dict[str, Any]:
    """Validate and normalize a dispatch contract without executing anything."""
    if not isinstance(data, dict):
        raise DispatchContractError("dispatch contract must be a JSON object")
    _reject_unknown(data, _TOP_LEVEL, "dispatch contract")
    missing = _REQUIRED_TOP_LEVEL - data.keys()
    if missing:
        raise DispatchContractError(f"missing dispatch fields: {', '.join(sorted(missing))}")

    if type(data["schema_version"]) is not int or data["schema_version"] != _SCHEMA_VERSION:
        raise DispatchContractError(f"unsupported dispatch schema_version: {data['schema_version']!r}")

    dispatch_id = _uuid(data["dispatch_id"], "dispatch_id")
    attempt_id = _uuid(data["attempt_id"], "attempt_id")
    work_item_id = _uuid(data["work_item_id"], "work_item_id")
    project_id = _slug(data["project_id"], "project_id")
    worker_id = _slug(data["worker_id"], "worker_id")

    version = data["work_item_version"]
    if type(version) is not int or version < 0:
        raise DispatchContractError("work_item_version must be a non-negative integer")

    role = data["role"]
    if not isinstance(role, str) or role not in _ROLES:
        raise DispatchContractError(f"role must be one of: {', '.join(sorted(_ROLES))}")

    task_digest = _digest(data["task_digest"], "task_digest")
    policy_digest = _digest(data["policy_digest"], "policy_digest")

    approvals = data["approval_ids"]
    if not isinstance(approvals, list) or not approvals:
        raise DispatchContractError("approval_ids must be a non-empty array")
    approval_ids = [_uuid(value, "approval_ids[]") for value in approvals]
    if len(set(approval_ids)) != len(approval_ids):
        raise DispatchContractError("approval_ids must be unique")

    created_at = _timestamp(data["created_at"], "created_at")
    expires_at = _timestamp(data["expires_at"], "expires_at")
    if expires_at <= created_at:
        raise DispatchContractError("expires_at must be later than created_at")

    capabilities = data["capabilities"]
    if not isinstance(capabilities, dict):
        raise DispatchContractError("capabilities must be an object")
    expected_capabilities = {"filesystem", "process", "network", "model", "git", "deployment"}
    _reject_unknown(capabilities, expected_capabilities, "capabilities")
    if set(capabilities) != expected_capabilities:
        raise DispatchContractError("capabilities must define filesystem, process, network, model, git, and deployment")

    filesystem = capabilities["filesystem"]
    if not isinstance(filesystem, dict):
        raise DispatchContractError("capabilities.filesystem must be an object")
    _reject_unknown(filesystem, {"read_paths", "write_paths"}, "filesystem capabilities")
    if set(filesystem) != {"read_paths", "write_paths"}:
        raise DispatchContractError("filesystem capabilities must define read_paths and write_paths")
    read_paths = _path_list(filesystem["read_paths"], "filesystem.read_paths")
    write_paths = _path_list(filesystem["write_paths"], "filesystem.write_paths")

    process = capabilities["process"]
    if not isinstance(process, dict):
        raise DispatchContractError("capabilities.process must be an object")
    _reject_unknown(process, {"allowed_argv", "max_processes"}, "process capabilities")
    if set(process) != {"allowed_argv", "max_processes"}:
        raise DispatchContractError("process capabilities must define allowed_argv and max_processes")
    allowed_argv = _argv_list(process["allowed_argv"])
    max_processes = process["max_processes"]
    if type(max_processes) is not int or max_processes < 0:
        raise DispatchContractError("process.max_processes must be a non-negative integer")
    if bool(allowed_argv) != (max_processes > 0):
        raise DispatchContractError("max_processes must be zero exactly when allowed_argv is empty")

    for key, expected in (("network", "deny"), ("model", "none"), ("git", "none"), ("deployment", "none")):
        if capabilities[key] != expected:
            raise DispatchContractError(f"capabilities.{key} must be {expected!r} in dispatch schema v1")

    limits = data["limits"]
    if not isinstance(limits, dict):
        raise DispatchContractError("limits must be an object")
    expected_limits = {"wall_seconds", "cpu_seconds", "memory_mb", "max_output_bytes"}
    _reject_unknown(limits, expected_limits, "resource limits")
    if set(limits) != expected_limits:
        raise DispatchContractError("limits must define wall_seconds, cpu_seconds, memory_mb, and max_output_bytes")
    normalized_limits = {}
    for key in sorted(expected_limits):
        value = limits[key]
        if type(value) is not int or value <= 0:
            raise DispatchContractError(f"limits.{key} must be a positive integer")
        normalized_limits[key] = value

    normalized_workspace = _workspace_descriptor(data["workspace"]) if "workspace" in data else None

    normalized = {
        "schema_version": _SCHEMA_VERSION,
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "project_id": project_id,
        "work_item_id": work_item_id,
        "work_item_version": version,
        "worker_id": worker_id,
        "role": role,
        "task_digest": task_digest,
        "policy_digest": policy_digest,
        "approval_ids": sorted(approval_ids),
        "created_at": created_at.isoformat(),
        "expires_at": expires_at.isoformat(),
        "capabilities": {
            "filesystem": {"read_paths": read_paths, "write_paths": write_paths},
            "process": {"allowed_argv": allowed_argv, "max_processes": max_processes},
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": normalized_limits,
    }
    if normalized_workspace is not None:
        normalized["workspace"] = normalized_workspace
    canonical = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    computed_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    supplied_digest = data.get("contract_digest")
    if supplied_digest is not None and supplied_digest != computed_digest:
        raise DispatchContractError("contract_digest does not match normalized contract content")
    normalized["contract_digest"] = computed_digest
    return normalized



def _workspace_descriptor(value: Any) -> dict[str, Any]:
    """Validate an immutable source snapshot reference bound to a dispatch."""
    required = {
        "artifact_digest",
        "manifest_digest",
        "archive_size_bytes",
        "file_count",
        "uncompressed_size_bytes",
    }
    allowed = required | {"source_revision", "source_repository"}
    if not isinstance(value, dict):
        raise DispatchContractError("workspace must be an object")
    _reject_unknown(value, allowed, "workspace descriptor")
    if not required.issubset(value) or set(value) - allowed:
        raise DispatchContractError("workspace must define artifact_digest, manifest_digest, archive_size_bytes, file_count, and uncompressed_size_bytes")

    artifact_digest = _digest(value["artifact_digest"], "workspace.artifact_digest")
    manifest_digest = _digest(value["manifest_digest"], "workspace.manifest_digest")
    archive_size = value["archive_size_bytes"]
    file_count = value["file_count"]
    uncompressed_size = value["uncompressed_size_bytes"]
    source_revision = value.get("source_revision")
    if type(archive_size) is not int or not 1 <= archive_size <= 25 * 1024 * 1024:
        raise DispatchContractError("workspace.archive_size_bytes must be between 1 and 25 MiB")
    if type(file_count) is not int or not 0 <= file_count <= 20_000:
        raise DispatchContractError("workspace.file_count must be between 0 and 20000")
    if type(uncompressed_size) is not int or not 0 <= uncompressed_size <= 100 * 1024 * 1024:
        raise DispatchContractError("workspace.uncompressed_size_bytes must be between 0 and 100 MiB")
    if "source_revision" in value and (
        not isinstance(source_revision, str)
        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source_revision)
    ):
        raise DispatchContractError("workspace.source_revision must be a lowercase Git commit SHA")
    source_repository = value.get("source_repository")
    if "source_repository" in value and (
        not isinstance(source_repository, str)
        or not _SOURCE_REPOSITORY.fullmatch(source_repository)
        or any(part in {".", ".."} for part in source_repository.split("/"))
    ):
        raise DispatchContractError("workspace.source_repository must be an owner/repository identifier")
    normalized = {
        "artifact_digest": artifact_digest,
        "manifest_digest": manifest_digest,
        "archive_size_bytes": archive_size,
        "file_count": file_count,
        "uncompressed_size_bytes": uncompressed_size,
    }
    if source_revision is not None:
        normalized["source_revision"] = source_revision
    if source_repository is not None:
        normalized["source_repository"] = source_repository
    return normalized


def load_dispatch_contract(path: str | Path) -> dict[str, Any]:
    """Read and validate a UTF-8 JSON dispatch contract."""
    contract_path = Path(path).expanduser()
    try:
        data = json.loads(contract_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise DispatchContractError(f"dispatch contract file not found: {contract_path}") from error
    except json.JSONDecodeError as error:
        raise DispatchContractError(f"invalid JSON at line {error.lineno}, column {error.colno}") from error
    except UnicodeDecodeError as error:
        raise DispatchContractError("dispatch contract must be UTF-8") from error
    return validate_dispatch_contract(data)


def _reject_unknown(data: dict[str, Any], allowed: set[str], label: str) -> None:
    if any(not isinstance(key, str) for key in data):
        raise DispatchContractError(f"{label} keys must be strings")
    unknown = set(data) - allowed
    if unknown:
        raise DispatchContractError(f"unknown {label} fields: {', '.join(sorted(unknown))}")


def _uuid(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise DispatchContractError(f"{field} must be a canonical UUID")
    try:
        parsed = uuid.UUID(value)
    except ValueError as error:
        raise DispatchContractError(f"{field} must be a canonical UUID") from error
    canonical = str(parsed)
    if canonical != value:
        raise DispatchContractError(f"{field} must be a lowercase canonical UUID")
    return canonical


def _slug(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _SLUG.fullmatch(value):
        raise DispatchContractError(f"{field} must be a lowercase slug")
    return value


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise DispatchContractError(f"{field} must be a lowercase SHA-256 hex digest")
    return value


def _timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise DispatchContractError(f"{field} must be an ISO-8601 timestamp with timezone")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise DispatchContractError(f"{field} must be an ISO-8601 timestamp with timezone") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DispatchContractError(f"{field} must include a timezone offset")
    return parsed


def _path_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise DispatchContractError(f"{field} must be an array")
    paths = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise DispatchContractError(f"{field} entries must be non-empty relative paths")
        raw = item.strip()
        path = PurePosixPath(raw)
        if (
            path.is_absolute()
            or raw in {".", ""}
            or ".." in path.parts
            or "\\" in raw
            or ":" in path.parts[0]
        ):
            raise DispatchContractError(f"{field} contains an unsafe relative path: {raw!r}")
        normalized = path.as_posix()
        if normalized not in paths:
            paths.append(normalized)
    return sorted(paths)


def _argv_list(value: Any) -> list[list[str]]:
    if not isinstance(value, list):
        raise DispatchContractError("process.allowed_argv must be an array")
    result = []
    shell_names = {"sh", "bash", "dash", "zsh", "fish", "cmd", "cmd.exe", "powershell", "pwsh"}
    inline_flags = {
        "python": {"-c"},
        "python3": {"-c"},
        "node": {"-e", "--eval"},
        "ruby": {"-e"},
        "php": {"-r"},
    }
    for index, argv in enumerate(value):
        if not isinstance(argv, list) or not argv:
            raise DispatchContractError(f"process.allowed_argv[{index}] must be a non-empty argv array")
        if any(not isinstance(part, str) or not part.strip() or "\x00" in part for part in argv):
            raise DispatchContractError(f"process.allowed_argv[{index}] entries must be non-empty strings")
        executable = PurePosixPath(argv[0]).name.lower()
        if executable in shell_names:
            raise DispatchContractError("shell interpreters are not allowed in process.allowed_argv")
        if any(flag in argv[1:] for flag in inline_flags.get(executable, set())):
            raise DispatchContractError("inline-code interpreter flags are not allowed")
        result.append(list(argv))
    return result
