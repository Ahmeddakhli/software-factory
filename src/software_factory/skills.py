"""Read-only inventory and digest verification for local skill directories."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DISCOVERY_ROOTS = ("skills", ".agents/skills", ".claude/skills", ".codex/skills")
DEFAULT_MAX_FILES = 200
DEFAULT_MAX_BYTES = 5 * 1024 * 1024


class SkillInventoryError(ValueError):
    """Raised when a skill directory or inventory manifest is unsafe or invalid."""


def scan_skills(
    project_root: str | Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> dict[str, Any]:
    if type(max_files) is not int or max_files < 1:
        raise SkillInventoryError("max_files must be a positive integer")
    if type(max_bytes) is not int or max_bytes < 1:
        raise SkillInventoryError("max_bytes must be a positive integer")
    root = Path(project_root).expanduser().resolve()
    if not root.is_dir():
        raise SkillInventoryError("project_root must be an existing directory")

    skills: list[dict[str, Any]] = []
    findings: list[dict[str, str]] = []
    for relative_root in DISCOVERY_ROOTS:
        directory = root / relative_root
        if not directory.exists() and not directory.is_symlink():
            continue
        if directory.is_symlink():
            raise SkillInventoryError(f"skill discovery root must not be a symlink: {relative_root}")
        if not directory.is_dir():
            findings.append({
                "code": "invalid_discovery_root",
                "path": relative_root,
                "message": "Discovery root exists but is not a directory.",
            })
            continue

        for skill_dir in sorted(directory.iterdir(), key=lambda item: item.name.casefold()):
            if skill_dir.is_symlink():
                raise SkillInventoryError(
                    f"skill entry must not be a symlink: {skill_dir.relative_to(root).as_posix()}"
                )
            if not skill_dir.is_dir():
                continue
            relative_path = skill_dir.relative_to(root).as_posix()
            skill_file = skill_dir / "SKILL.md"
            if skill_file.is_symlink():
                raise SkillInventoryError(f"SKILL.md must not be a symlink: {relative_path}")
            if not skill_file.is_file():
                findings.append({
                    "code": "missing_skill_md",
                    "path": relative_path,
                    "message": "Directory was skipped because SKILL.md is missing.",
                })
                continue

            file_entries: list[dict[str, Any]] = []
            total_bytes = 0
            for candidate in sorted(skill_dir.rglob("*"), key=lambda item: item.as_posix().casefold()):
                if candidate.is_symlink():
                    raise SkillInventoryError(
                        f"skill package contains a symlink: {candidate.relative_to(root).as_posix()}"
                    )
                if candidate.is_dir():
                    continue
                if not candidate.is_file():
                    raise SkillInventoryError(
                        f"skill package contains a non-regular file: {candidate.relative_to(root).as_posix()}"
                    )
                relative_file = candidate.relative_to(skill_dir).as_posix()
                content_size = candidate.stat().st_size
                total_bytes += content_size
                if len(file_entries) + 1 > max_files:
                    raise SkillInventoryError(f"skill exceeds max_files: {relative_path}")
                if total_bytes > max_bytes:
                    raise SkillInventoryError(f"skill exceeds max_bytes: {relative_path}")
                content_hash = hashlib.sha256(candidate.read_bytes()).hexdigest()
                file_entries.append({
                    "path": relative_file,
                    "size_bytes": content_size,
                    "sha256": content_hash,
                })

            canonical = json.dumps(
                file_entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            digest = hashlib.sha256(canonical).hexdigest()
            skill_id = hashlib.sha256(relative_path.encode("utf-8")).hexdigest()[:24]
            skills.append({
                "skill_id": skill_id,
                "name": skill_dir.name,
                "relative_path": relative_path,
                "digest": digest,
                "file_count": len(file_entries),
                "size_bytes": total_bytes,
                "trust_status": "Unreviewed",
                "permission_grants": [],
                "execution_enabled": False,
            })

    return {
        "schema_version": SCHEMA_VERSION,
        "project_root_name": root.name,
        "discovery_roots": list(DISCOVERY_ROOTS),
        "status": "skills_found" if skills else (
            "no_skills_found" if not findings else "invalid_skill_directories"
        ),
        "skill_count": len(skills),
        "skills": skills,
        "findings": findings,
        "execution_performed": False,
    }


def write_inventory(
    project_root: str | Path,
    output_path: str | Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve()
    output = Path(output_path).expanduser()
    if output.is_symlink():
        raise SkillInventoryError("inventory output must not be a symlink")
    output_resolved = output.resolve()
    if output_resolved == root or root in output_resolved.parents:
        raise SkillInventoryError("inventory output must be outside the scanned project root")

    manifest = scan_skills(root, max_files=max_files, max_bytes=max_bytes)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=".skill-inventory-",
            dir=output.parent, delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(manifest, temporary, ensure_ascii=False, sort_keys=True, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        if output.is_symlink():
            raise SkillInventoryError("inventory output must not be a symlink")
        os.replace(temporary_path, output)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return {
        "output": str(output_resolved),
        "status": manifest["status"],
        "skill_count": manifest["skill_count"],
        "execution_performed": False,
    }


def verify_inventory(
    project_root: str | Path,
    manifest_path: str | Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> dict[str, Any]:
    path = Path(manifest_path).expanduser()
    if path.is_symlink():
        raise SkillInventoryError("inventory manifest must not be a symlink")
    if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise SkillInventoryError("inventory manifest must be a regular file no larger than 2 MiB")
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise SkillInventoryError(f"inventory manifest not found: {path}") from error
    except json.JSONDecodeError as error:
        raise SkillInventoryError(
            f"invalid inventory JSON at line {error.lineno}, column {error.colno}"
        ) from error
    if not isinstance(stored, dict) or stored.get("schema_version") != SCHEMA_VERSION:
        raise SkillInventoryError("unsupported skill inventory manifest")
    current = scan_skills(project_root, max_files=max_files, max_bytes=max_bytes)
    fields = ("project_root_name", "discovery_roots", "status", "skills", "findings")
    changed = [field for field in fields if stored.get(field) != current.get(field)]
    return {
        "valid": not changed,
        "changed_fields": changed,
        "stored_skill_count": len(stored.get("skills", [])) if isinstance(stored.get("skills"), list) else None,
        "current_skill_count": current["skill_count"],
        "execution_performed": False,
        "reason": "All skill digests match." if not changed else "Skill inventory drift detected.",
    }


def skill_status() -> dict[str, Any]:
    return {
        "inventory": "available",
        "discovery_roots": list(DISCOVERY_ROOTS),
        "default_trust_status": "Unreviewed",
        "skill_permissions": "cannot_grant_permissions",
        "execution": "disabled",
        "network_access": "none",
    }
