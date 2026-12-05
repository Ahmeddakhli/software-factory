"""Application services for project and WorkItem intake."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from software_factory.db import session
from software_factory.principal_attestation import TrustedPrincipalAttestationGate
from software_factory.principal_assertion_replay import consume_principal_assertion


WORK_ITEM_TRANSITIONS = {
    "Created": {"Clarifying", "Blocked", "Cancelled"},
    "Clarifying": {"Specified", "Blocked", "Cancelled"},
    "Specified": {"Planned", "Blocked", "Cancelled"},
    "Planned": {"Ready", "Blocked", "Cancelled"},
    "Ready": {"InProgress", "Blocked", "Cancelled"},
    "InProgress": {"Verifying", "Blocked", "Cancelled"},
    "Verifying": {"InReview", "InProgress", "Blocked", "Cancelled"},
    "InReview": {"Completed", "InProgress", "Blocked", "Cancelled"},
    "Blocked": {
        "Created", "Clarifying", "Specified", "Planned",
        "Ready", "InProgress", "Verifying", "InReview", "Cancelled",
    },
    "Completed": set(),
    "Cancelled": set(),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _required(value: str, field: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field} must not be empty")
    return cleaned


def initialize(database_path: str | Path) -> Path:
    path = Path(database_path).expanduser().resolve()
    with session(path):
        pass
    return path


def register_project(
    database_path: str | Path,
    *,
    project_id: str,
    name: str,
    repository: str,
) -> dict[str, Any]:
    project_id = _required(project_id, "project id")
    name = _required(name, "project name")
    repository = _required(repository, "repository")
    created_at = _now()

    with session(database_path) as connection:
        try:
            connection.execute(
                """
                INSERT INTO projects(project_id, name, repository, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (project_id, name, repository, created_at),
            )
        except sqlite3.IntegrityError as error:
            if "UNIQUE constraint failed" in str(error):
                raise ValueError(f"Project already exists: {project_id}") from error
            raise

        _append_event(
            connection,
            aggregate_type="Project",
            aggregate_id=project_id,
            event_type="ProjectRegistered",
            payload={"name": name, "repository": repository},
            created_at=created_at,
        )

    return {
        "project_id": project_id,
        "name": name,
        "repository": repository,
        "created_at": created_at,
    }


def list_projects(database_path: str | Path) -> list[dict[str, Any]]:
    with session(database_path) as connection:
        rows = connection.execute(
            "SELECT project_id, name, repository, created_at "
            "FROM projects ORDER BY created_at, project_id"
        ).fetchall()
    return [dict(row) for row in rows]


def get_project(database_path: str | Path, *, project_id: str) -> dict[str, Any]:
    """Return one registered project without exposing mutable database state."""
    project_id = _required(project_id, "project id")
    with session(database_path) as connection:
        row = connection.execute(
            "SELECT project_id, name, repository, created_at "
            "FROM projects WHERE project_id = ?",
            (project_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"Project not found: {project_id}")
    return dict(row)


def create_work_item(
    database_path: str | Path,
    *,
    project_id: str,
    title: str,
    description: str,
    acceptance_criteria: list[str],
) -> dict[str, Any]:
    project_id = _required(project_id, "project id")
    title = _required(title, "title")
    description = _required(description, "description")
    criteria = [_required(item, "acceptance criterion") for item in acceptance_criteria]
    if not criteria:
        raise ValueError("At least one acceptance criterion is required")

    work_item_id = str(uuid.uuid4())
    created_at = _now()
    criteria_json = json.dumps(criteria, ensure_ascii=False)

    with session(database_path) as connection:
        project = connection.execute(
            "SELECT project_id FROM projects WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        if project is None:
            raise ValueError(f"Unknown project: {project_id}")

        connection.execute(
            """
            INSERT INTO work_items(
                work_item_id, project_id, title, description,
                acceptance_criteria_json, status, created_at, updated_at, version
            ) VALUES (?, ?, ?, ?, ?, 'Created', ?, ?, 0)
            """,
            (
                work_item_id, project_id, title, description,
                criteria_json, created_at, created_at,
            ),
        )
        _append_event(
            connection,
            aggregate_type="WorkItem",
            aggregate_id=work_item_id,
            event_type="WorkItemCreated",
            payload={
                "project_id": project_id,
                "title": title,
                "acceptance_criteria": criteria,
            },
            created_at=created_at,
        )

    return {
        "work_item_id": work_item_id,
        "project_id": project_id,
        "title": title,
        "description": description,
        "acceptance_criteria": criteria,
        "status": "Created",
        "created_at": created_at,
        "updated_at": created_at,
        "version": 0,
    }


def transition_work_item(
    database_path: str | Path,
    *,
    work_item_id: str,
    target_status: str,
    expected_version: int,
    reason: str | None = None,
) -> dict[str, Any]:
    """Apply one allowed state transition using optimistic concurrency."""
    work_item_id = _required(work_item_id, "work item id")
    target_status = _required(target_status, "target status")
    if type(expected_version) is not int or expected_version < 0:
        raise ValueError("expected version must be a non-negative integer")
    if reason is not None and not isinstance(reason, str):
        raise ValueError("reason must be a string")
    cleaned_reason = reason.strip() if reason is not None else None
    if cleaned_reason == "":
        cleaned_reason = None

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT work_item_id, project_id, status, version
            FROM work_items
            WHERE work_item_id = ?
            """,
            (work_item_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Unknown WorkItem: {work_item_id}")

        current_status = row["status"]
        current_version = row["version"]
        if current_version != expected_version:
            raise ValueError(
                f"WorkItem version conflict: expected {expected_version}, "
                f"current {current_version}"
            )
        if target_status not in WORK_ITEM_TRANSITIONS[current_status]:
            raise ValueError(
                f"Invalid WorkItem transition: {current_status} -> {target_status}"
            )

        updated_at = _now()
        next_version = current_version + 1
        cursor = connection.execute(
            """
            UPDATE work_items
            SET status = ?, version = ?, updated_at = ?
            WHERE work_item_id = ? AND version = ?
            """,
            (target_status, next_version, updated_at, work_item_id, expected_version),
        )
        if cursor.rowcount != 1:
            raise ValueError(f"WorkItem version conflict: {work_item_id}")

        _append_event(
            connection,
            aggregate_type="WorkItem",
            aggregate_id=work_item_id,
            event_type="WorkItemStatusChanged",
            payload={
                "project_id": row["project_id"],
                "from_status": current_status,
                "to_status": target_status,
                "previous_version": current_version,
                "version": next_version,
                "reason": cleaned_reason,
            },
            created_at=updated_at,
        )

    return {
        "work_item_id": work_item_id,
        "project_id": row["project_id"],
        "from_status": current_status,
        "status": target_status,
        "version": next_version,
        "updated_at": updated_at,
    }


def list_work_items(
    database_path: str | Path,
    *,
    project_id: str | None = None,
) -> list[dict[str, Any]]:
    with session(database_path) as connection:
        if project_id:
            rows = connection.execute(
                """
                SELECT work_item_id, project_id, title, description,
                       acceptance_criteria_json, status, created_at,
                       updated_at, version
                FROM work_items
                WHERE project_id = ?
                ORDER BY created_at, work_item_id
                """,
                (project_id,),
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT work_item_id, project_id, title, description,
                       acceptance_criteria_json, status, created_at,
                       updated_at, version
                FROM work_items
                ORDER BY created_at, work_item_id
                """
            ).fetchall()

    result = []
    for row in rows:
        item = dict(row)
        item["acceptance_criteria"] = json.loads(item.pop("acceptance_criteria_json"))
        result.append(item)
    return result



APPROVAL_ACTIONS = {
    "worker.execute",
    "model.remote",
    "git.push",
    "git.merge",
    "deploy.preview",
    "deploy.staging",
    "deploy.production",
    "sdd.artifact.approve",
}
_APPROVAL_DIGEST = re.compile(r"^[0-9a-f]{64}$")


_LIMIT_SCOPE_KEYS = frozenset({"max_input_tokens", "max_output_tokens"})


def _approval_scope(scope: dict[str, Any], *, project_id: str, work_item_id: str) -> str:
    if not isinstance(scope, dict) or not scope:
        raise ValueError("approval scope must be a non-empty object")
    if len(scope) > 32:
        raise ValueError("approval scope may contain at most 32 entries")
    normalized: dict[str, str] = {}
    for key, value in scope.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("approval scope keys must be non-empty strings")
        cleaned_key = key.strip()
        if len(cleaned_key) > 64:
            raise ValueError("approval scope keys must be at most 64 characters")
        if cleaned_key in normalized:
            raise ValueError(f"duplicate normalized scope key: {cleaned_key}")
        if cleaned_key not in _LIMIT_SCOPE_KEYS and any(
            part in cleaned_key.lower() for part in ("secret", "token", "password", "credential", "api_key")
        ):
            raise ValueError("approval scope must not contain secret-related fields")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"approval scope value for {cleaned_key} must be a non-empty string")
        cleaned_value = value.strip()
        if len(cleaned_value) > 512:
            raise ValueError(f"approval scope value for {cleaned_key} exceeds 512 characters")
        if cleaned_value.lower() in {"*", "all", "**"} or any(char in cleaned_value for char in "*?[]"):
            raise ValueError("wildcard approval scopes are not allowed")
        normalized[cleaned_key] = cleaned_value
    if normalized.get("project_id") != project_id:
        raise ValueError("approval scope project_id must match the WorkItem project")
    if normalized.get("work_item_id") != work_item_id:
        raise ValueError("approval scope work_item_id must match the target WorkItem")
    return json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_approval(
    database_path: str | Path,
    *,
    work_item_id: str,
    action: str,
    subject_digest: str,
    scope: dict[str, Any],
    ttl_seconds: int = 3600,
    sdd_revision_id: str | None = None,
) -> dict[str, Any]:
    """Create a pending exact-digest approval, optionally bound to one SDD revision."""
    work_item_id = _required(work_item_id, "work item id")
    action = _required(action, "approval action")
    if action not in APPROVAL_ACTIONS:
        raise ValueError(f"Unsupported approval action: {action}")
    if action == "sdd.artifact.approve" and not sdd_revision_id:
        raise ValueError("sdd.artifact.approve requires an exact --sdd-revision")
    if action != "sdd.artifact.approve" and sdd_revision_id is not None:
        raise ValueError("sdd_revision_id is only valid for sdd.artifact.approve")
    if not isinstance(subject_digest, str) or not _APPROVAL_DIGEST.fullmatch(subject_digest):
        raise ValueError("subject digest must be a lowercase SHA-256 hex digest")
    if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 86400:
        raise ValueError("approval TTL must be between 60 and 86400 seconds")

    approval_id = str(uuid.uuid4())
    created_at = _now()
    expires_at = (datetime.fromisoformat(created_at) + timedelta(seconds=ttl_seconds)).isoformat()

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        work_item = connection.execute(
            "SELECT project_id, status FROM work_items WHERE work_item_id = ?",
            (work_item_id,),
        ).fetchone()
        if work_item is None:
            raise ValueError(f"Unknown WorkItem: {work_item_id}")
        if work_item["status"] in {"Completed", "Cancelled"}:
            raise ValueError(f"Cannot request approval for terminal WorkItem: {work_item['status']}")
        if action == "sdd.artifact.approve":
            revision = connection.execute(
                """SELECT revision_id, project_id, work_item_id, artifact_type,
                          artifact_id, revision_number, artifact_digest
                   FROM sdd_artifact_revisions WHERE revision_id = ?""",
                (sdd_revision_id,),
            ).fetchone()
            if revision is None:
                raise ValueError(f"Unknown SDD revision: {sdd_revision_id}")
            if revision["work_item_id"] != work_item_id:
                raise ValueError("SDD revision belongs to a different WorkItem")
            if subject_digest != revision["artifact_digest"]:
                raise ValueError("SDD approval digest must match the exact revision digest")
            expected_scope = {
                "project_id": revision["project_id"],
                "work_item_id": revision["work_item_id"],
                "revision_id": revision["revision_id"],
                "artifact_type": revision["artifact_type"],
                "artifact_id": revision["artifact_id"],
                "revision_number": str(revision["revision_number"]),
            }
            if scope != expected_scope:
                raise ValueError("SDD approval scope must exactly identify the selected revision")
        elif sdd_revision_id is not None:
            raise ValueError("unexpected SDD revision binding")
        scope_json = _approval_scope(
            scope,
            project_id=work_item["project_id"],
            work_item_id=work_item_id,
        )
        connection.execute(
            """
            INSERT INTO approvals(
                approval_id, work_item_id, action, subject_digest, scope_json,
                status, expires_at, created_at, updated_at, version
            ) VALUES (?, ?, ?, ?, ?, 'Pending', ?, ?, ?, 0)
            """,
            (
                approval_id, work_item_id, action, subject_digest, scope_json,
                expires_at, created_at, created_at,
            ),
        )
        if action == "sdd.artifact.approve":
            connection.execute(
                """INSERT INTO sdd_revision_approval_bindings(
                    approval_id, revision_id, artifact_digest, created_at
                ) VALUES (?, ?, ?, ?)""",
                (approval_id, sdd_revision_id, subject_digest, created_at),
            )
        _append_event(
            connection,
            aggregate_type="Approval",
            aggregate_id=approval_id,
            event_type="ApprovalRequested",
            payload={
                "work_item_id": work_item_id,
                "action": action,
                "subject_digest": subject_digest,
                "scope": json.loads(scope_json),
                "revision_id": sdd_revision_id,
                "expires_at": expires_at,
            },
            created_at=created_at,
        )

    return {
        "approval_id": approval_id,
        "work_item_id": work_item_id,
        "action": action,
        "subject_digest": subject_digest,
        "scope": json.loads(scope_json),
        "status": "Pending",
        "expires_at": expires_at,
        "version": 0,
        "revision_id": sdd_revision_id,
    }


def decide_approval(
    database_path: str | Path,
    *,
    approval_id: str,
    decision: str,
    expected_version: int,
    reviewer_id: str | None = None,
    reviewer_attestation: dict[str, Any] | None = None,
    reviewer_gate: TrustedPrincipalAttestationGate | None = None,
    reviewer_expected_audience: str | None = None,
    reviewer_session_binding_digest: str | None = None,
    decision_principal_id: str | None = None,
    decision_attestation: dict[str, Any] | None = None,
    decision_gate: TrustedPrincipalAttestationGate | None = None,
    decision_expected_audience: str | None = None,
    decision_session_binding_digest: str | None = None,
) -> dict[str, Any]:
    """Decide an approval with optional trusted SDD-reviewer or operation-owner identity.

    Generic operation approvals remain explicitly caller-asserted unless a
    host-authenticated owner assertion is supplied. Trusted decisions are bound
    to the exact approval, decision, next version, session, and one-time assertion.
    """
    approval_id = _required(approval_id, "approval id")
    if decision not in {"Approved", "Denied", "Revoked"}:
        raise ValueError("decision must be Approved, Denied, or Revoked")
    if type(expected_version) is not int or expected_version < 0:
        raise ValueError("expected version must be a non-negative integer")

    reviewer_values = (reviewer_id, reviewer_attestation, reviewer_gate)
    if any(value is not None for value in reviewer_values) and not all(
        value is not None for value in reviewer_values
    ):
        raise ValueError("reviewer_id, reviewer_attestation, and reviewer_gate must be supplied together")
    reviewer_session_values = (reviewer_expected_audience, reviewer_session_binding_digest)
    if any(value is not None for value in reviewer_session_values) and (
        not all(value is not None for value in reviewer_session_values)
        or not all(value is not None for value in reviewer_values)
    ):
        raise ValueError("reviewer session binding requires reviewer identity verification")

    decision_values = (decision_principal_id, decision_attestation, decision_gate)
    if any(value is not None for value in decision_values) and not all(
        value is not None for value in decision_values
    ):
        raise ValueError("decision principal, attestation, and gate must be supplied together")
    decision_session_values = (decision_expected_audience, decision_session_binding_digest)
    if any(value is not None for value in decision_session_values) and (
        not all(value is not None for value in decision_session_values)
        or not all(value is not None for value in decision_values)
    ):
        raise ValueError("decision session binding requires trusted decision identity")
    if any(value is not None for value in reviewer_values) and any(
        value is not None for value in decision_values
    ):
        raise ValueError("SDD reviewer identity and operation owner identity are mutually exclusive")

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT a.approval_id, a.work_item_id, a.action, a.subject_digest,
                   a.scope_json, a.status, a.expires_at, a.version,
                   b.revision_id, r.artifact_type
            FROM approvals a
            LEFT JOIN sdd_revision_approval_bindings b ON b.approval_id = a.approval_id
            LEFT JOIN sdd_artifact_revisions r ON r.revision_id = b.revision_id
            WHERE a.approval_id = ?
            """,
            (approval_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Unknown approval: {approval_id}")
        if row["version"] != expected_version:
            raise ValueError(
                f"Approval version conflict: expected {expected_version}, current {row['version']}"
            )
        allowed_current = {"Pending"} if decision in {"Approved", "Denied"} else {"Pending", "Approved"}
        if row["status"] not in allowed_current:
            raise ValueError(f"Approval cannot be changed from: {row['status']}")

        if reviewer_id is not None and row["action"] != "sdd.artifact.approve":
            raise ValueError("reviewer attestations are only valid for SDD revision approvals")
        if decision_principal_id is not None and row["action"] == "sdd.artifact.approve":
            raise ValueError("operation owner attestations cannot replace the distinct SDD reviewer identity")

        now = _now()
        if datetime.fromisoformat(row["expires_at"]) <= datetime.fromisoformat(now):
            status = "Expired"
            event_type = "ApprovalExpired"
        else:
            status = decision
            event_type = {
                "Approved": "ApprovalApproved",
                "Denied": "ApprovalDenied",
                "Revoked": "ApprovalRevoked",
            }[decision]

        verified_reviewer = None
        author_subject_id = None
        if row["revision_id"] and status != "Expired":
            if reviewer_id is not None:
                author = connection.execute(
                    "SELECT subject_id FROM sdd_revision_principal_bindings WHERE revision_id = ?",
                    (row["revision_id"],),
                ).fetchone()
                if author is None:
                    raise ValueError(
                        "trusted SDD review requires an externally attested revision author"
                    )
                author_subject_id = author["subject_id"]
                if row["artifact_type"] == "verification_evidence":
                    evidence_binding = connection.execute(
                        """SELECT evidence_digest FROM sdd_revision_evidence_bindings
                           WHERE evidence_revision_id = ?""",
                        (row["revision_id"],),
                    ).fetchone()
                    if evidence_binding is None or evidence_binding["evidence_digest"] != row["subject_digest"]:
                        raise ValueError(
                            "trusted review of verification evidence requires an exact specification revision binding"
                        )
                if reviewer_expected_audience is not None:
                    expected_reviewer_audience = (
                        f"software-factory:sdd-approval:{approval_id}:{decision}:{expected_version + 1}"
                    )
                    if reviewer_expected_audience != expected_reviewer_audience:
                        raise ValueError(
                            "SDD reviewer identity audience must bind the exact approval, decision, and version"
                        )
                try:
                    verified_reviewer = reviewer_gate.verify(
                        dict(reviewer_attestation),
                        expected_subject_id=_required(reviewer_id, "reviewer id"),
                        required_role="reviewer",
                        expected_audience=reviewer_expected_audience,
                        expected_session_binding_digest=reviewer_session_binding_digest,
                    )
                except (TypeError, ValueError) as error:
                    raise ValueError(f"reviewer identity verification failed: {error}") from error
                if verified_reviewer["subject_id"] == author_subject_id:
                    raise ValueError("SDD author cannot review their own revision")

        verified_decision_principal = None
        next_version = row["version"] + 1
        if decision_principal_id is not None and status != "Expired":
            expected_decision_audience = (
                f"software-factory:approval:{approval_id}:{decision}:{next_version}"
            )
            if decision_expected_audience != expected_decision_audience:
                raise ValueError("operation approval identity audience must bind the exact decision and version")
            try:
                verified_decision_principal = decision_gate.verify(
                    dict(decision_attestation),
                    expected_subject_id=_required(decision_principal_id, "decision principal id"),
                    required_role="owner",
                    expected_audience=expected_decision_audience,
                    expected_session_binding_digest=decision_session_binding_digest,
                )
            except (TypeError, ValueError) as error:
                raise ValueError(f"operation approval owner identity verification failed: {error}") from error

        if verified_reviewer is not None and reviewer_expected_audience is not None:
            consume_principal_assertion(
                connection,
                verified_reviewer,
                operation_kind="sdd.approval.decide",
                operation_id=f"{approval_id}:{next_version}",
                consumed_at=now,
            )
        if verified_decision_principal is not None:
            consume_principal_assertion(
                connection,
                verified_decision_principal,
                operation_kind="approval.operation.decide",
                operation_id=f"{approval_id}:{next_version}",
                consumed_at=now,
            )
        connection.execute(
            """
            UPDATE approvals
            SET status = ?, version = ?, updated_at = ?,
                approved_at = CASE WHEN ? = 'Approved' THEN ? ELSE approved_at END,
                denied_at = CASE WHEN ? = 'Denied' THEN ? ELSE denied_at END,
                revoked_at = CASE WHEN ? = 'Revoked' THEN ? ELSE revoked_at END
            WHERE approval_id = ? AND version = ?
            """,
            (
                status, next_version, now,
                status, now, status, now, status, now,
                approval_id, expected_version,
            ),
        )

        reviewer_identity_kind = "not_applicable" if status == "Expired" else (
            "externally_attested" if verified_reviewer is not None else "caller_asserted"
        )
        if verified_decision_principal is not None:
            connection.execute(
                """
                INSERT INTO approval_decision_principal_bindings(
                    approval_id, decision_version, decision_status, issuer, subject_id,
                    roles_json, authn_context, assurance_level, signer_id,
                    claims_digest, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id, next_version, status,
                    verified_decision_principal["issuer"],
                    verified_decision_principal["subject_id"],
                    json.dumps(verified_decision_principal["roles"], sort_keys=True),
                    verified_decision_principal["authn_context"],
                    verified_decision_principal["assurance_level"],
                    verified_decision_principal["signer_id"],
                    verified_decision_principal["claims_digest"],
                    now,
                ),
            )
        trusted_review = bool(
            row["revision_id"] and author_subject_id and verified_reviewer is not None
            and verified_reviewer["subject_id"] != author_subject_id
        )
        if row["revision_id"] and status != "Expired":
            connection.execute(
                """INSERT INTO sdd_revision_approval_reviewer_bindings(
                    approval_id, decision_version, revision_id, artifact_digest,
                    decision_status, identity_kind, issuer, subject_id, roles_json,
                    authn_context, assurance_level, signer_id, claims_digest, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    approval_id, next_version, row["revision_id"], row["subject_digest"],
                    status, reviewer_identity_kind,
                    verified_reviewer["issuer"] if verified_reviewer else None,
                    verified_reviewer["subject_id"] if verified_reviewer else None,
                    json.dumps(verified_reviewer["roles"], sort_keys=True) if verified_reviewer else None,
                    verified_reviewer["authn_context"] if verified_reviewer else None,
                    verified_reviewer["assurance_level"] if verified_reviewer else None,
                    verified_reviewer["signer_id"] if verified_reviewer else None,
                    verified_reviewer["claims_digest"] if verified_reviewer else None,
                    now,
                ),
            )

        event_payload = {
            "work_item_id": row["work_item_id"],
            "action": row["action"],
            "status": status,
            "version": next_version,
            "revision_id": row["revision_id"],
            "subject_digest": row["subject_digest"] if row["revision_id"] else None,
        }
        if row["revision_id"]:
            event_payload.update({
                "reviewer_identity_kind": reviewer_identity_kind,
                "reviewer_claims_digest": verified_reviewer["claims_digest"] if verified_reviewer else None,
                "trusted_review": trusted_review,
            })
        if verified_decision_principal is not None:
            event_payload.update({
                "decision_identity_kind": "externally_attested",
                "decision_subject_id": verified_decision_principal["subject_id"],
                "decision_claims_digest": verified_decision_principal["claims_digest"],
            })
        _append_event(
            connection,
            aggregate_type="Approval",
            aggregate_id=approval_id,
            event_type=event_type,
            payload=event_payload,
            created_at=now,
        )

    result = {
        "approval_id": approval_id,
        "status": status,
        "version": next_version,
    }
    if row["revision_id"]:
        result["reviewer_identity_kind"] = reviewer_identity_kind
        result["trusted_review"] = trusted_review
    if verified_decision_principal is not None:
        result["decision_identity_kind"] = "externally_attested"
        result["decision_subject_id"] = verified_decision_principal["subject_id"]
    return result

def consume_approval(
    database_path: str | Path,
    *,
    approval_id: str,
    action: str,
    subject_digest: str,
    scope: dict[str, Any],
) -> dict[str, Any]:
    """Consume an approved operation once, only for its exact action, digest, and scope."""
    approval_id = _required(approval_id, "approval id")
    if action == "sdd.artifact.approve":
        raise ValueError("SDD revision approvals are review decisions, not consumable operation capabilities")
    if not isinstance(subject_digest, str) or not _APPROVAL_DIGEST.fullmatch(subject_digest):
        raise ValueError("subject digest must be a lowercase SHA-256 hex digest")

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT approval_id, work_item_id, action, subject_digest,
                   scope_json, status, expires_at, version
            FROM approvals WHERE approval_id = ?
            """,
            (approval_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Unknown approval: {approval_id}")
        work_item = connection.execute(
            "SELECT project_id FROM work_items WHERE work_item_id = ?",
            (row["work_item_id"],),
        ).fetchone()
        requested_scope = _approval_scope(
            scope,
            project_id=work_item["project_id"],
            work_item_id=row["work_item_id"],
        )
        if action != row["action"]:
            raise ValueError("Approval action mismatch")
        if subject_digest != row["subject_digest"]:
            raise ValueError("Approval digest mismatch")
        if requested_scope != row["scope_json"]:
            raise ValueError("Approval scope mismatch")
        if row["status"] != "Approved":
            raise ValueError(f"Approval is not consumable: {row['status']}")

        now = _now()
        if datetime.fromisoformat(row["expires_at"]) <= datetime.fromisoformat(now):
            status = "Expired"
            event_type = "ApprovalExpired"
            consumed = False
        else:
            status = "Consumed"
            event_type = "ApprovalConsumed"
            consumed = True

        next_version = row["version"] + 1
        connection.execute(
            """
            UPDATE approvals
            SET status = ?, version = ?, updated_at = ?,
                consumed_at = CASE WHEN ? = 'Consumed' THEN ? ELSE consumed_at END
            WHERE approval_id = ? AND version = ?
            """,
            (status, next_version, now, status, now, approval_id, row["version"]),
        )
        _append_event(
            connection,
            aggregate_type="Approval",
            aggregate_id=approval_id,
            event_type=event_type,
            payload={
                "work_item_id": row["work_item_id"],
                "action": row["action"],
                "subject_digest": row["subject_digest"],
                "status": status,
                "version": next_version,
            },
            created_at=now,
        )

    return {"approval_id": approval_id, "status": status, "version": next_version, "consumed": consumed}


def list_approvals(
    database_path: str | Path,
    *,
    work_item_id: str,
) -> list[dict[str, Any]]:
    work_item_id = _required(work_item_id, "work item id")
    with session(database_path) as connection:
        rows = connection.execute(
            """
            SELECT a.approval_id, a.work_item_id, a.action, a.subject_digest,
                   a.scope_json, a.status, a.expires_at, a.created_at, a.updated_at,
                   a.version, b.revision_id,
                   CASE WHEN b.revision_id IS NOT NULL
                        THEN COALESCE(rb.identity_kind, 'caller_asserted')
                        ELSE NULL END AS reviewer_identity_kind,
                   rb.subject_id AS reviewer_subject_id,
                   author.subject_id AS author_subject_id,
                   CASE WHEN rb.identity_kind = 'externally_attested'
                                  AND author.subject_id IS NOT NULL
                                  AND rb.subject_id != author.subject_id
                        THEN 1 ELSE 0 END AS trusted_review,
                   CASE
                       WHEN a.status = 'Expired' THEN 'not_applicable'
                       WHEN a.action = 'sdd.artifact.approve' THEN NULL
                       WHEN op.approval_id IS NOT NULL THEN 'externally_attested'
                       ELSE 'caller_asserted'
                   END AS decision_identity_kind,
                   op.subject_id AS decision_subject_id,
                   op.signer_id AS decision_signer_id,
                   op.claims_digest AS decision_claims_digest
            FROM approvals a
            LEFT JOIN approval_decision_principal_bindings op
              ON op.approval_id = a.approval_id
             AND op.decision_version = (
                 SELECT MAX(history.decision_version)
                 FROM approval_decision_principal_bindings history
                 WHERE history.approval_id = a.approval_id
             )
            LEFT JOIN sdd_revision_approval_bindings b ON b.approval_id = a.approval_id
            LEFT JOIN sdd_revision_approval_reviewer_bindings rb
              ON rb.approval_id = a.approval_id
             AND rb.decision_version = (
                 SELECT MAX(history.decision_version)
                 FROM sdd_revision_approval_reviewer_bindings history
                 WHERE history.approval_id = a.approval_id
             )
            LEFT JOIN sdd_revision_principal_bindings author ON author.revision_id = b.revision_id
            WHERE a.work_item_id = ?
            ORDER BY a.created_at, a.approval_id
            """,
            (work_item_id,),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["scope"] = json.loads(item.pop("scope_json"))
        item["trusted_review"] = bool(item["trusted_review"])
        result.append(item)
    return result


def _append_event(
    connection: sqlite3.Connection,
    *,
    aggregate_type: str,
    aggregate_id: str,
    event_type: str,
    payload: dict[str, Any],
    created_at: str,
) -> None:
    connection.execute(
        """
        INSERT INTO events(
            event_id, aggregate_type, aggregate_id, event_type,
            payload_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            aggregate_type,
            aggregate_id,
            event_type,
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            created_at,
        ),
    )
