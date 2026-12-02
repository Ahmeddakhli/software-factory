"""Deterministic, policy-bounded AI Workforce planning.

This module composes a proposed team and task DAG. It does not invoke agents,
dispatch workers, grant capabilities, or persist Factory state.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any, Callable

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_AUTONOMY = ("L0", "L1", "L2", "L3", "L4")
_RISKS = ("low", "medium", "high", "critical")
_TASK_TYPES = ("bugfix", "feature", "architecture", "security", "documentation", "test")


class WorkforceError(ValueError):
    """Raised when a Workforce planning request violates its contract."""


@dataclass(frozen=True)
class RoleDefinition:
    role_id: str
    purpose: str
    task_types: tuple[str, ...]
    required_capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExecutorCandidate:
    """A proposed executor; qualification must be checked by a trusted caller."""

    executor_id: str
    executor_kind: str
    roles: tuple[str, ...]
    capabilities: tuple[str, ...]
    qualification_digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.executor_id, str) or not self.executor_id.strip() or len(self.executor_id) > 128:
            raise WorkforceError("executor_id must be a non-empty string of at most 128 characters")
        if self.executor_kind not in {"agent", "worker", "tool"}:
            raise WorkforceError("executor_kind must be agent, worker, or tool")
        for field_name in ("roles", "capabilities"):
            value = getattr(self, field_name)
            if isinstance(value, list):
                object.__setattr__(self, field_name, tuple(value))
            if not isinstance(value, tuple) or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                raise WorkforceError(f"{field_name} must be a tuple of non-empty strings")
        if not isinstance(self.qualification_digest, str) or not _DIGEST.fullmatch(self.qualification_digest):
            raise WorkforceError("qualification_digest must be a lowercase SHA-256 digest")


QualificationVerifier = Callable[[dict[str, Any]], bool]


_ROLE_DEFINITIONS = (
    RoleDefinition(
        "product_analyst",
        "Clarifies the request, constraints, and acceptance criteria.",
        ("bugfix", "feature", "architecture", "security", "documentation"),
        ("analysis",),
    ),
    RoleDefinition(
        "architect",
        "Defines technical boundaries, interfaces, and implementation approach.",
        ("feature", "architecture", "security"),
        ("design",),
    ),
    RoleDefinition(
        "developer",
        "Implements only the approved task scope.",
        ("bugfix", "feature", "security"),
        ("code_change",),
    ),
    RoleDefinition(
        "qa_engineer",
        "Defines and runs verification for the requested behavior.",
        ("bugfix", "feature", "security", "test"),
        ("verification",),
    ),
    RoleDefinition(
        "security_reviewer",
        "Reviews security boundaries and security-sensitive changes independently.",
        ("bugfix", "feature", "architecture", "security", "documentation", "test"),
        ("security_review",),
    ),
    RoleDefinition(
        "code_reviewer",
        "Performs an independent, read-only review of the proposed change.",
        ("bugfix", "feature", "architecture", "security", "documentation"),
        ("review",),
    ),
    RoleDefinition(
        "docs_writer",
        "Produces or updates documentation within the approved scope.",
        ("documentation",),
        ("documentation",),
    ),
)
ROLE_REGISTRY = {role.role_id: role for role in _ROLE_DEFINITIONS}

_BASE_ROLES = {
    "bugfix": ("product_analyst", "developer", "qa_engineer", "code_reviewer"),
    "feature": ("product_analyst", "architect", "developer", "qa_engineer", "code_reviewer"),
    "architecture": ("product_analyst", "architect", "security_reviewer", "code_reviewer"),
    "security": ("product_analyst", "security_reviewer", "architect", "developer", "qa_engineer", "code_reviewer"),
    "documentation": ("product_analyst", "docs_writer", "code_reviewer"),
    "test": ("qa_engineer",),
}

# Risk limits are ceilings, not grants. Policy/approval/runtime gates still apply.
_MAX_AUTONOMY_BY_RISK = {
    "low": "L2",
    "medium": "L1",
    "high": "L0",
    "critical": "L0",
}

# These role pairs must never be assigned to the same executor.
_INDEPENDENCE_CONFLICTS = {
    frozenset(("developer", "qa_engineer")),
    frozenset(("developer", "code_reviewer")),
    frozenset(("developer", "security_reviewer")),
    frozenset(("architect", "security_reviewer")),
    frozenset(("architect", "code_reviewer")),
    frozenset(("qa_engineer", "code_reviewer")),
    frozenset(("security_reviewer", "code_reviewer")),
}


def list_roles() -> list[dict[str, Any]]:
    """Return the built-in role catalogue in deterministic order."""
    return [asdict(ROLE_REGISTRY[key]) for key in sorted(ROLE_REGISTRY)]


def plan_workforce(
    work_item: dict[str, Any],
    *,
    task_type: str,
    risk: str,
    requested_autonomy: str = "L1",
    candidates: list[ExecutorCandidate] | None = None,
    qualification_verifier: QualificationVerifier | None = None,
) -> dict[str, Any]:
    """Compose a bounded team and deterministic task DAG without executing it.

    Candidate executors are never trusted based on self-asserted status. A
    caller-supplied verifier must return literal True for each role-specific
    qualification claim before a candidate can be assigned.
    """
    item = _validate_work_item(work_item)
    if task_type not in _TASK_TYPES:
        raise WorkforceError(f"task_type must be one of: {', '.join(_TASK_TYPES)}")
    if risk not in _RISKS:
        raise WorkforceError(f"risk must be one of: {', '.join(_RISKS)}")
    if requested_autonomy not in _AUTONOMY:
        raise WorkforceError(f"requested_autonomy must be one of: {', '.join(_AUTONOMY)}")
    if candidates is None:
        candidates = []
    if not isinstance(candidates, list) or any(
        not isinstance(candidate, ExecutorCandidate) for candidate in candidates
    ):
        raise WorkforceError("candidates must be a list of ExecutorCandidate values")
    candidate_ids = [candidate.executor_id for candidate in candidates]
    if len(candidate_ids) != len(set(candidate_ids)):
        raise WorkforceError("executor_id values must be unique")

    required_roles = list(_BASE_ROLES[task_type])
    if risk in {"high", "critical"} and "security_reviewer" not in required_roles:
        insertion = required_roles.index("code_reviewer") if "code_reviewer" in required_roles else len(required_roles)
        required_roles.insert(insertion, "security_reviewer")

    maximum = _MAX_AUTONOMY_BY_RISK[risk]
    effective_autonomy = (
        requested_autonomy
        if _AUTONOMY.index(requested_autonomy) <= _AUTONOMY.index(maximum)
        else maximum
    )
    autonomy_clamped = effective_autonomy != requested_autonomy

    assignments: list[dict[str, Any]] = []
    assigned_by_role: dict[str, str | None] = {}
    qualification_results: list[dict[str, Any]] = []
    for role_id in required_roles:
        role = ROLE_REGISTRY[role_id]
        selected: ExecutorCandidate | None = None
        for candidate in sorted(candidates, key=lambda value: value.executor_id):
            if role_id not in candidate.roles:
                continue
            if not set(role.required_capabilities).issubset(candidate.capabilities):
                continue
            conflicts = any(
                candidate.executor_id == assigned_by_role.get(other_role)
                and frozenset((role_id, other_role)) in _INDEPENDENCE_CONFLICTS
                for other_role in assigned_by_role
            )
            if conflicts:
                continue
            claim = {
                "executor_id": candidate.executor_id,
                "executor_kind": candidate.executor_kind,
                "role_id": role_id,
                "qualification_digest": candidate.qualification_digest,
                "project_id": item["project_id"],
                "work_item_id": item["work_item_id"],
            }
            verified = qualification_verifier(claim) if qualification_verifier is not None else False
            # Literal True only; truthy strings/integers are not attestations.
            qualification_results.append({
                "executor_id": candidate.executor_id,
                "executor_kind": candidate.executor_kind,
                "role_id": role_id,
                "qualification_digest": candidate.qualification_digest,
                "verified": verified is True,
            })
            if verified is True:
                selected = candidate
                break

        executor_id = selected.executor_id if selected else None
        assigned_by_role[role_id] = executor_id
        assignments.append({
            "role_id": role_id,
            "purpose": role.purpose,
            "executor_id": executor_id,
            "executor_kind": selected.executor_kind if selected else None,
            "qualification_digest": selected.qualification_digest if selected else None,
            "assignment_status": "assigned" if selected else "unassigned",
        })

    tasks = _build_task_dag(item, required_roles)
    all_assigned = all(entry["assignment_status"] == "assigned" for entry in assignments)
    plan = {
        "schema_version": 1,
        "policy_version": "workforce-policy-v1",
        "work_item_id": item["work_item_id"],
        "project_id": item["project_id"],
        "task_type": task_type,
        "risk": risk,
        "team_pattern": "hybrid",
        "autonomy_model": "graduated",
        "requested_autonomy": requested_autonomy,
        "effective_autonomy": effective_autonomy,
        "autonomy_clamped": autonomy_clamped,
        "human_approval_required": risk in {"high", "critical"} or autonomy_clamped,
        "roles": required_roles,
        "assignments": assignments,
        "tasks": tasks,
        "qualification_checks": qualification_results,
        "team_fully_staffed": all_assigned,
        "execution_ready": False,
        "staffing_complete": all_assigned,
        "execution_enabled": False,
        "dispatch_performed": False,
        "reason": (
            "Planning only: execution remains disabled until qualified runtime, "
            "Coordinator integration, and operation-specific policy approval are enforced."
        ),
    }
    canonical = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    plan["plan_digest"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return plan


def _validate_work_item(work_item: Any) -> dict[str, Any]:
    required = {"work_item_id", "project_id", "title", "description", "acceptance_criteria"}
    if not isinstance(work_item, dict) or not required.issubset(work_item):
        raise WorkforceError(f"work_item must contain: {', '.join(sorted(required))}")
    result: dict[str, Any] = {}
    for field in ("work_item_id", "project_id", "title", "description"):
        value = work_item[field]
        if not isinstance(value, str) or not value.strip() or len(value) > 2048:
            raise WorkforceError(f"work_item.{field} must be a non-empty string of at most 2048 characters")
        result[field] = value.strip()
    criteria = work_item["acceptance_criteria"]
    if not isinstance(criteria, list) or not criteria or any(
        not isinstance(value, str) or not value.strip() or len(value) > 2048
        for value in criteria
    ):
        raise WorkforceError("work_item.acceptance_criteria must be a non-empty list of non-empty strings")
    result["acceptance_criteria"] = [value.strip() for value in criteria]
    return result


def _build_task_dag(item: dict[str, Any], roles: list[str]) -> list[dict[str, Any]]:
    """Create a conservative sequential DAG; parallel execution is out of scope."""
    descriptions = {
        "product_analyst": "Clarify scope, constraints, and acceptance criteria.",
        "architect": "Prepare the technical approach and affected boundaries.",
        "security_reviewer": "Assess security implications and required safeguards.",
        "developer": "Implement the approved change within the task scope.",
        "qa_engineer": "Verify the requested behavior against acceptance criteria.",
        "code_reviewer": "Independently review the resulting change and evidence.",
        "docs_writer": "Prepare documentation changes within the approved scope.",
    }
    tasks = []
    previous: str | None = None
    for role_id in roles:
        task_id = f"{item['work_item_id']}:{role_id}"
        dependencies = [previous] if previous else []
        tasks.append({
            "task_id": task_id,
            "role_id": role_id,
            "title": f"{role_id.replace('_', ' ').title()} — {item['title']}",
            "description": descriptions[role_id],
            "acceptance_criteria": list(item["acceptance_criteria"]),
            "depends_on": dependencies,
            "project_id": item["project_id"],
            "work_item_id": item["work_item_id"],
        })
        previous = task_id
    return tasks
