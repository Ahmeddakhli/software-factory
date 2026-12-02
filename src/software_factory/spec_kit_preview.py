"""Read-only compatibility preview for Spec Kit feature artifacts.

This adapter inventories a pinned scaffold and summarizes spec/plan/tasks
Markdown. It does not translate, adopt, persist, execute, or dispatch anything.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from software_factory.spec_kit import (
    SPEC_KIT_COMMIT,
    SPEC_KIT_VERSION,
    SpecKitInventoryError,
    inventory_scaffold,
)


class SpecKitPreviewError(ValueError):
    """Raised when a Spec Kit feature preview cannot be read safely."""


def preview_spec_kit_feature(
    scaffold_root: str | Path,
    feature_dir: str,
    *,
    source_version: str = SPEC_KIT_VERSION,
    source_commit: str = SPEC_KIT_COMMIT,
    max_file_bytes: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    """Summarize a pinned Spec Kit feature folder without importing its contents."""
    if type(max_file_bytes) is not int or max_file_bytes < 1:
        raise SpecKitPreviewError("max_file_bytes must be a positive integer")
    root_input = Path(scaffold_root).expanduser()
    candidate_root = root_input if root_input.is_absolute() else Path.cwd() / root_input
    if any(part.is_symlink() for part in (candidate_root, *candidate_root.parents)):
        raise SpecKitPreviewError("scaffold root must not traverse symbolic links")
    try:
        inventory = inventory_scaffold(
            scaffold_root,
            source_version=source_version,
            source_commit=source_commit,
        )
    except SpecKitInventoryError as error:
        raise SpecKitPreviewError(str(error)) from error
    root = candidate_root.resolve(strict=True)

    if not isinstance(feature_dir, str) or not feature_dir.strip():
        raise SpecKitPreviewError("feature_dir must be a non-empty relative path")
    relative = PurePosixPath(feature_dir)
    if (
        relative.is_absolute()
        or "\\" in feature_dir
        or any(part in {"", ".", ".."} for part in feature_dir.split("/"))
    ):
        raise SpecKitPreviewError("feature_dir must be a safe relative path using POSIX separators")
    feature_root = root.joinpath(*relative.parts)
    if any(part.is_symlink() for part in (feature_root, *feature_root.parents) if part != root.parent):
        raise SpecKitPreviewError("feature_dir must not traverse symbolic links")
    try:
        feature_root.resolve(strict=True).relative_to(root)
    except (OSError, ValueError) as error:
        raise SpecKitPreviewError("feature_dir must exist within the scaffold root") from error
    if not feature_root.is_dir():
        raise SpecKitPreviewError("feature_dir must be an existing directory")

    inventory_digests = {
        item["path"]: item["sha256"] for item in inventory["files"]
    }
    source_files: dict[str, dict[str, Any] | None] = {}
    for name in ("spec.md", "plan.md", "tasks.md"):
        relative_file = (relative / name).as_posix()
        path = feature_root / name
        if not path.exists():
            if relative_file in inventory_digests:
                raise SpecKitPreviewError(f"Spec Kit source changed after inventory: {relative_file}")
            source_files[name] = None
            continue
        source = _read_markdown(
            path,
            relative_path=relative_file,
            root=root,
            max_file_bytes=max_file_bytes,
        )
        if inventory_digests.get(relative_file) != source["sha256"]:
            raise SpecKitPreviewError(f"Spec Kit source changed after inventory: {relative_file}")
        source_files[name] = source

    spec_text = source_files["spec.md"]["text"] if source_files["spec.md"] else ""
    plan_text = source_files["plan.md"]["text"] if source_files["plan.md"] else ""
    tasks_text = source_files["tasks.md"]["text"] if source_files["tasks.md"] else ""
    spec_headings = _headings(spec_text)
    plan_headings = _headings(plan_text)
    task_headings = _headings(tasks_text)

    requirement_ids = sorted(set(re.findall(r"\bFR-\d{3,}\b", spec_text)))
    success_ids = sorted(set(re.findall(r"\bSC-\d{3,}\b", spec_text)))
    user_stories = len(re.findall(r"(?im)^\s*#{2,4}\s*User Story\b", spec_text))
    given_lines = len(re.findall(r"(?im)^\s*Given\b", spec_text))
    task_ids = sorted(set(re.findall(r"(?im)^\s*[-*]\s*\[[ xX]\]\s*(?:\*\*)?(T\d{3,})\b", tasks_text)))
    story_refs = sorted(set(re.findall(r"\bUS\d+\b", tasks_text)))
    task_path_refs = sorted(set(re.findall(r"(?<![\w.-])(?:src|tests|docs)/[\w./-]+", tasks_text)))

    missing = [name for name, value in source_files.items() if value is None]
    gaps = [
        "Factory project_id and registered WorkItem binding are not present in upstream feature files.",
        "Executor qualification, role assignment, capability scope, and Coordinator dispatch authority require Factory-owned mapping.",
        "Approval state, runtime isolation qualification, model egress approval, and trusted verification are not imported.",
        "Spec Kit scripts, Skills, integration manifests, and workflow commands are excluded from this preview.",
    ]
    return {
        "schema_version": 1,
        "source": {
            "name": "github/spec-kit",
            "version": source_version,
            "commit": source_commit,
            "provenance_verified": False,
        },
        "scaffold": {
            "file_count": inventory["file_count"],
            "total_bytes": inventory["total_bytes"],
            "adoption": inventory["adoption"],
        },
        "feature_dir": relative.as_posix(),
        "source_files": {
            name: (
                {
                    "path": value["path"],
                    "size_bytes": value["size_bytes"],
                    "sha256": value["sha256"],
                    "headings": value["headings"],
                }
                if value is not None else None
            )
            for name, value in source_files.items()
        },
        "observed_structure": {
            "specification": {
                "headings": spec_headings,
                "requirement_ids": requirement_ids,
                "success_criteria_ids": success_ids,
                "user_story_count": user_stories,
                "given_scenario_count": given_lines,
            },
            "technical_plan": {"headings": plan_headings},
            "task_dag": {
                "headings": task_headings,
                "task_ids": task_ids,
                "story_references": story_refs,
                "path_references": task_path_refs,
            },
        },
        "factory_mapping": {
            "specification": "manual_mapping_required",
            "technical_plan": "manual_mapping_required",
            "task_dag": "manual_mapping_required",
            "missing_source_files": missing,
            "gaps": gaps,
        },
        "adoption": "disabled_review_required",
        "artifacts_written": False,
        "execution_performed": False,
        "network_requests_performed": False,
        "dispatch_performed": False,
    }


def _read_markdown(
    path: Path,
    *,
    relative_path: str,
    root: Path,
    max_file_bytes: int,
) -> dict[str, Any]:
    current = path
    while current != root:
        if current.is_symlink():
            raise SpecKitPreviewError(f"Spec Kit source path traverses a symlink: {relative_path}")
        current = current.parent
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise SpecKitPreviewError(f"Spec Kit source is not a regular file: {relative_path}")
            if metadata.st_size > max_file_bytes:
                raise SpecKitPreviewError(f"Spec Kit source exceeds max_file_bytes: {relative_path}")
            content = stream.read(max_file_bytes + 1)
    except OSError as error:
        raise SpecKitPreviewError(f"cannot safely read Spec Kit source: {relative_path}") from error
    if len(content) > max_file_bytes or len(content) != metadata.st_size:
        raise SpecKitPreviewError(f"Spec Kit source changed or exceeded its limit: {relative_path}")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise SpecKitPreviewError(f"Spec Kit source must be UTF-8: {relative_path}") from error
    return {
        "path": relative_path,
        "size_bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "text": text,
        "headings": _headings(text),
    }


def _headings(text: str) -> list[str]:
    return [
        match.group(1).strip()
        for line in text.splitlines()
        if (match := re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line))
    ]
