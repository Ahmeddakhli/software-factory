"""Append-only, digest-chained revisions for Factory-owned SDD artifacts.

Revision registration stores validated artifact content in the local Factory
database. It records metadata only in the shared event stream and never approves,
dispatches, or executes an artifact.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from software_factory.db import session
from software_factory.sdd_contracts import validate_sdd_artifact
from software_factory.service import _append_event, _now
from software_factory.principal_attestation import TrustedPrincipalAttestationGate
from software_factory.principal_assertion_replay import consume_principal_assertion

_MAX_CONTENT_BYTES = 256 * 1024
_MAX_PROVENANCE_BYTES = 8 * 1024
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_ARTIFACT_TYPES = {
    "specification", "technical_plan", "task_dag", "decision_log",
    "analysis_report", "verification_evidence", "workforce_binding",
}


class SDDRevisionError(ValueError):
    """Raised when an SDD revision cannot be safely registered or verified."""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _bounded_text(value: Any, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise SDDRevisionError(f"{field} must be a non-empty string of at most {maximum} characters")
    return value.strip()


def _provenance(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise SDDRevisionError("provenance must be an object")
    allowed = {"source_kind", "source_ref", "source_digest"}
    if set(value) - allowed:
        raise SDDRevisionError("provenance contains unsupported fields")
    result = dict(value)
    if "source_kind" in result:
        result["source_kind"] = _bounded_text(result["source_kind"], "provenance.source_kind", 64)
    if "source_ref" in result:
        result["source_ref"] = _bounded_text(result["source_ref"], "provenance.source_ref", 512)
    if "source_digest" in result and (
        not isinstance(result["source_digest"], str) or not _DIGEST.fullmatch(result["source_digest"])
    ):
        raise SDDRevisionError("provenance.source_digest must be a lowercase SHA-256 digest")
    if len(_canonical(result).encode("utf-8")) > _MAX_PROVENANCE_BYTES:
        raise SDDRevisionError("provenance exceeds the size limit")
    return result


def register_sdd_revision(
    database_path: str | Path,
    artifact: Mapping[str, Any],
    *,
    actor_id: str,
    actor_role: str,
    provenance: Mapping[str, Any] | None = None,
    specification: Mapping[str, Any] | None = None,
    technical_plan: Mapping[str, Any] | None = None,
    task_dag: Mapping[str, Any] | None = None,
    decision_log: Mapping[str, Any] | None = None,
    analysis_report: Mapping[str, Any] | None = None,
    workforce_plan: Mapping[str, Any] | None = None,
    principal_attestation: Mapping[str, Any] | None = None,
    principal_gate: TrustedPrincipalAttestationGate | None = None,
    principal_expected_audience: str | None = None,
    principal_session_binding_digest: str | None = None,
    evidence_for_revision_id: str | None = None,
) -> dict[str, Any]:
    """Validate and append one immutable revision against the current WorkItem version."""
    if not isinstance(artifact, Mapping):
        raise SDDRevisionError("artifact must be an object")
    try:
        normalized = validate_sdd_artifact(
            artifact, specification=specification, technical_plan=technical_plan,
            task_dag=task_dag, decision_log=decision_log,
            analysis_report=analysis_report, workforce_plan=workforce_plan,
        )
    except (TypeError, ValueError) as error:
        raise SDDRevisionError(f"artifact validation failed: {error}") from error

    artifact_type = normalized.get("artifact_type")
    if artifact_type not in _ARTIFACT_TYPES:
        raise SDDRevisionError("unsupported artifact type")
    artifact_id = _bounded_text(normalized.get("artifact_id"), "artifact_id", 128)
    project_id = _bounded_text(normalized.get("project_id"), "project_id", 128)
    work_item_id = _bounded_text(normalized.get("work_item_id"), "work_item_id", 128)
    actor_id = _bounded_text(actor_id, "actor_id", 128)
    actor_role = _bounded_text(actor_role, "actor_role", 64)
    if evidence_for_revision_id is not None:
        if artifact_type != "verification_evidence":
            raise SDDRevisionError("evidence_for_revision_id is only valid for verification_evidence")
        evidence_for_revision_id = _bounded_text(evidence_for_revision_id, "evidence_for_revision_id", 64)
    provenance_value = _provenance(provenance)
    if (principal_attestation is None) != (principal_gate is None):
        raise SDDRevisionError('principal_attestation and principal_gate must be supplied together')
    principal_session_values = (principal_expected_audience, principal_session_binding_digest)
    if any(value is not None for value in principal_session_values) and (
        not all(value is not None for value in principal_session_values)
        or principal_attestation is None
        or principal_gate is None
    ):
        raise SDDRevisionError("principal session binding requires principal attestation verification")
    verified_principal = None
    if principal_attestation is not None:
        try:
            verified_principal = principal_gate.verify(dict(principal_attestation), expected_subject_id=actor_id, required_role=actor_role, expected_audience=principal_expected_audience, expected_session_binding_digest=principal_session_binding_digest)
        except (TypeError, ValueError) as error:
            raise SDDRevisionError(f'revision author identity verification failed: {error}') from error
    content_json = _canonical(normalized)
    if len(content_json.encode("utf-8")) > _MAX_CONTENT_BYTES:
        raise SDDRevisionError("artifact exceeds the 256 KiB revision limit")
    artifact_digest = _digest(content_json)

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        item = connection.execute(
            "SELECT project_id, version FROM work_items WHERE work_item_id = ?",
            (work_item_id,),
        ).fetchone()
        if item is None:
            raise SDDRevisionError("WorkItem is not registered in this Factory")
        if item["project_id"] != project_id:
            raise SDDRevisionError("artifact project_id does not match the registered WorkItem")

        evidence_target = None
        if evidence_for_revision_id is not None:
            evidence_target = connection.execute(
                """SELECT revision_id, project_id, work_item_id, artifact_type,
                          artifact_id, artifact_digest
                   FROM sdd_artifact_revisions WHERE revision_id = ?""",
                (evidence_for_revision_id,),
            ).fetchone()
            if evidence_target is None:
                raise SDDRevisionError("evidence specification revision is not registered")
            if (
                evidence_target["artifact_type"] != "specification"
                or evidence_target["project_id"] != project_id
                or evidence_target["work_item_id"] != work_item_id
                or evidence_target["artifact_id"] != normalized["specification_id"]
            ):
                raise SDDRevisionError(
                    "verification evidence must bind a specification revision with the exact project, WorkItem, and artifact ID"
                )

        if verified_principal is not None and principal_expected_audience is not None:
            operation_id = _digest(
                f"{project_id}:{work_item_id}:{artifact_type}:{artifact_id}:{artifact_digest}"
            )
            consume_principal_assertion(
                connection,
                verified_principal,
                operation_kind="sdd.revision.register",
                operation_id=operation_id,
                consumed_at=_now(),
            )

        latest = connection.execute(
            """SELECT revision_number, artifact_digest FROM sdd_artifact_revisions
               WHERE work_item_id = ? AND artifact_type = ? AND artifact_id = ?
               ORDER BY revision_number DESC LIMIT 1""",
            (work_item_id, artifact_type, artifact_id),
        ).fetchone()
        existing_digest = connection.execute(
            """SELECT r.revision_id, r.revision_number,
                      EXISTS(SELECT 1 FROM sdd_revision_principal_bindings p
                             WHERE p.revision_id = r.revision_id) AS has_attested_author,
                      eb.specification_revision_id AS evidence_for_revision_id,
                      eb.specification_digest, eb.source_revision
               FROM sdd_artifact_revisions r
               LEFT JOIN sdd_revision_evidence_bindings eb
                 ON eb.evidence_revision_id = r.revision_id
               WHERE r.work_item_id = ? AND r.artifact_type = ? AND r.artifact_id = ?
                 AND r.artifact_digest = ?""",
            (work_item_id, artifact_type, artifact_id, artifact_digest),
        ).fetchone()
        if existing_digest is not None:
            if evidence_for_revision_id is not None and existing_digest["evidence_for_revision_id"] != evidence_for_revision_id:
                raise SDDRevisionError("idempotent evidence revision cannot be rebound to a different specification revision")
            return {
                "revision_id": existing_digest["revision_id"],
                "revision_number": existing_digest["revision_number"],
                "artifact_digest": artifact_digest,
                "actor_identity_kind": "externally_attested" if existing_digest["has_attested_author"] else "caller_asserted",
                "evidence_binding_kind": (
                    "explicit_revision_link" if existing_digest["evidence_for_revision_id"] else
                    "unbound" if artifact_type == "verification_evidence" else None
                ),
                "evidence_for_revision_id": existing_digest["evidence_for_revision_id"],
                "specification_digest": existing_digest["specification_digest"],
                "source_revision": existing_digest["source_revision"],
                "idempotent_replay": True,
                "approval_performed": False,
                "dispatch_performed": False,
                "execution_performed": False,
            }

        revision_number = 1 if latest is None else latest["revision_number"] + 1
        previous_digest = None if latest is None else latest["artifact_digest"]
        revision_id = str(uuid.uuid4())
        created_at = _now()
        connection.execute(
            """INSERT INTO sdd_artifact_revisions(
                revision_id, project_id, work_item_id, work_item_version,
                artifact_type, artifact_id, schema_version, revision_number,
                artifact_digest, previous_revision_digest, content_json,
                provenance_json, actor_id, actor_role, actor_identity_kind, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'caller_asserted', ?)""",
            (
                revision_id, project_id, work_item_id, item["version"],
                artifact_type, artifact_id, normalized["schema_version"],
                revision_number, artifact_digest, previous_digest, content_json,
                _canonical(provenance_value), actor_id, actor_role, created_at,
            ),
        )
        if verified_principal is not None:
            connection.execute(
                """INSERT INTO sdd_revision_principal_bindings(
                    revision_id, issuer, subject_id, roles_json, authn_context,
                    assurance_level, signer_id, claims_digest, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    revision_id, verified_principal["issuer"], verified_principal["subject_id"],
                    _canonical(verified_principal["roles"]), verified_principal["authn_context"],
                    verified_principal["assurance_level"], verified_principal["signer_id"],
                    verified_principal["claims_digest"], created_at,
                ),
            )
        if evidence_target is not None:
            connection.execute(
                """INSERT INTO sdd_revision_evidence_bindings(
                    evidence_revision_id, specification_revision_id, evidence_digest,
                    specification_digest, source_revision, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    revision_id, evidence_target["revision_id"], artifact_digest,
                    evidence_target["artifact_digest"], normalized["source_revision"], created_at,
                ),
            )

        _append_event(
            connection, aggregate_type="SDDArtifact",
            aggregate_id=f"{work_item_id}:{artifact_type}:{artifact_id}",
            event_type="SDDArtifactRevisionRegistered",
            payload={
                "revision_id": revision_id, "project_id": project_id,
                "work_item_id": work_item_id, "work_item_version": item["version"],
                "artifact_type": artifact_type, "artifact_id": artifact_id,
                "revision_number": revision_number, "artifact_digest": artifact_digest,
                "previous_revision_digest": previous_digest,
                "actor_id": actor_id, "actor_role": actor_role,
                "actor_identity_kind": "externally_attested" if verified_principal else "caller_asserted",
                "actor_identity_claims_digest": verified_principal["claims_digest"] if verified_principal else None,
                "evidence_binding_kind": "explicit_revision_link" if evidence_target else (
                    "unbound" if artifact_type == "verification_evidence" else None
                ),
                "evidence_for_revision_id": evidence_target["revision_id"] if evidence_target else None,
                "specification_digest": evidence_target["artifact_digest"] if evidence_target else None,
                "source_revision": normalized.get("source_revision") if artifact_type == "verification_evidence" else None,
            },
            created_at=created_at,
        )

    return {
        "revision_id": revision_id, "revision_number": revision_number,
        "artifact_type": artifact_type, "artifact_id": artifact_id,
        "artifact_digest": artifact_digest, "previous_revision_digest": previous_digest,
        "actor_identity_kind": "externally_attested" if verified_principal else "caller_asserted",
        "actor_identity_claims_digest": verified_principal["claims_digest"] if verified_principal else None,
        "evidence_binding_kind": (
            "explicit_revision_link" if evidence_target else
            "unbound" if artifact_type == "verification_evidence" else None
        ),
        "evidence_for_revision_id": evidence_target["revision_id"] if evidence_target else None,
        "specification_digest": evidence_target["artifact_digest"] if evidence_target else None,
        "source_revision": normalized.get("source_revision") if artifact_type == "verification_evidence" else None,
        "work_item_version": item["version"], "idempotent_replay": False,
        "approval_performed": False, "dispatch_performed": False,
        "execution_performed": False,
    }


def list_sdd_revisions(
    database_path: str | Path, *, work_item_id: str,
    artifact_type: str | None = None, artifact_id: str | None = None,
) -> list[dict[str, Any]]:
    """List revision metadata without returning artifact content."""
    work_item_id = _bounded_text(work_item_id, "work_item_id", 128)
    clauses = ["work_item_id = ?"]
    values: list[Any] = [work_item_id]
    if artifact_type is not None:
        if artifact_type not in _ARTIFACT_TYPES:
            raise SDDRevisionError("unsupported artifact_type")
        clauses.append("artifact_type = ?")
        values.append(artifact_type)
    if artifact_id is not None:
        clauses.append("artifact_id = ?")
        values.append(_bounded_text(artifact_id, "artifact_id", 128))
    with session(database_path) as connection:
        rows = connection.execute(
            """SELECT r.revision_id, r.project_id, r.work_item_id, r.work_item_version,
                      r.artifact_type, r.artifact_id, r.schema_version, r.revision_number,
                      r.artifact_digest, r.previous_revision_digest, r.actor_id, r.actor_role,
                      r.actor_identity_kind, r.created_at,
                      EXISTS(SELECT 1 FROM sdd_revision_principal_bindings p
                             WHERE p.revision_id = r.revision_id) AS has_attested_author,
                      eb.specification_revision_id AS evidence_for_revision_id,
                      eb.specification_digest, eb.source_revision
               FROM sdd_artifact_revisions r
               LEFT JOIN sdd_revision_evidence_bindings eb
                 ON eb.evidence_revision_id = r.revision_id
               WHERE """ + " AND ".join(clauses) +
            " ORDER BY r.artifact_type, r.artifact_id, r.revision_number",
            values,
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["actor_identity_kind"] = "externally_attested" if item.pop("has_attested_author") else "caller_asserted"
        item["evidence_binding_kind"] = (
            "explicit_revision_link" if item.get("evidence_for_revision_id") else
            "unbound" if item["artifact_type"] == "verification_evidence" else None
        )
        result.append(item)
    return result


def get_sdd_revision(database_path: str | Path, *, revision_id: str) -> dict[str, Any]:
    """Read one immutable revision, including its validated stored artifact."""
    revision_id = _bounded_text(revision_id, "revision_id", 64)
    with session(database_path) as connection:
        row = connection.execute(
            """SELECT r.*, p.issuer AS identity_issuer, p.subject_id AS identity_subject_id,
                      p.roles_json AS identity_roles_json, p.authn_context AS identity_authn_context,
                      p.assurance_level AS identity_assurance_level, p.signer_id AS identity_signer_id,
                      p.claims_digest AS identity_claims_digest,
                      eb.specification_revision_id AS evidence_for_revision_id,
                      eb.specification_digest, eb.source_revision
               FROM sdd_artifact_revisions r
               LEFT JOIN sdd_revision_principal_bindings p ON p.revision_id = r.revision_id
               LEFT JOIN sdd_revision_evidence_bindings eb ON eb.evidence_revision_id = r.revision_id
               WHERE r.revision_id = ?""", (revision_id,)
        ).fetchone()
    if row is None:
        raise SDDRevisionError(f"Unknown SDD revision: {revision_id}")
    result = dict(row)
    result["actor_identity_kind"] = "externally_attested" if result.get("identity_subject_id") else "caller_asserted"
    result["evidence_binding_kind"] = (
        "explicit_revision_link" if result.get("evidence_for_revision_id") else
        "unbound" if result["artifact_type"] == "verification_evidence" else None
    )
    if result.get("identity_roles_json") is not None:
        result["identity_roles"] = json.loads(result.pop("identity_roles_json"))
    else:
        result.pop("identity_roles_json", None)
    try:
        result["artifact"] = json.loads(result.pop("content_json"))
        result["provenance"] = json.loads(result.pop("provenance_json"))
    except (TypeError, json.JSONDecodeError) as error:
        raise SDDRevisionError("stored SDD revision JSON is invalid") from error
    return result


def verify_sdd_revision_chain(
    database_path: str | Path, *, work_item_id: str,
    artifact_type: str, artifact_id: str,
) -> dict[str, Any]:
    """Verify stored content digests, sequential numbering, and previous-digest links."""
    revisions = list_sdd_revisions(
        database_path, work_item_id=work_item_id,
        artifact_type=artifact_type, artifact_id=artifact_id,
    )
    expected_previous = None
    errors: list[str] = []
    for expected_number, metadata in enumerate(revisions, start=1):
        revision = get_sdd_revision(database_path, revision_id=metadata["revision_id"])
        actual_digest = _digest(_canonical(revision["artifact"]))
        if metadata["revision_number"] != expected_number:
            errors.append(f"revision number gap at {metadata['revision_id']}")
        if actual_digest != metadata["artifact_digest"]:
            errors.append(f"artifact digest mismatch at {metadata['revision_id']}")
        if metadata["previous_revision_digest"] != expected_previous:
            errors.append(f"revision chain mismatch at {metadata['revision_id']}")
        if artifact_type == "verification_evidence" and revision.get("evidence_for_revision_id"):
            target = get_sdd_revision(
                database_path, revision_id=revision["evidence_for_revision_id"]
            )
            evidence = revision["artifact"]
            if (
                target["artifact_type"] != "specification"
                or target["project_id"] != revision["project_id"]
                or target["work_item_id"] != revision["work_item_id"]
                or target["artifact_id"] != evidence.get("specification_id")
                or target["artifact_digest"] != revision.get("specification_digest")
                or evidence.get("source_revision") != revision.get("source_revision")
            ):
                errors.append(f"verification evidence binding mismatch at {metadata['revision_id']}")
        expected_previous = metadata["artifact_digest"]
    return {
        "valid": not errors, "revision_count": len(revisions),
        "errors": errors, "approval_performed": False,
        "dispatch_performed": False, "execution_performed": False,
    }


def get_sdd_revision_review_status(
    database_path: str | Path, *, revision_id: str,
) -> dict[str, Any]:
    """Return a read-only trust and approval summary for one immutable SDD revision."""
    revision = get_sdd_revision(database_path, revision_id=revision_id)
    with session(database_path) as connection:
        rows = connection.execute(
            """SELECT a.approval_id, a.status, a.version, a.subject_digest,
                      a.expires_at, a.created_at, a.updated_at,
                      rb.identity_kind AS reviewer_identity_kind,
                      rb.subject_id AS reviewer_subject_id,
                      rb.claims_digest AS reviewer_claims_digest,
                      CASE WHEN rb.identity_kind = 'externally_attested'
                                  AND author.subject_id IS NOT NULL
                                  AND rb.subject_id <> author.subject_id
                           THEN 1 ELSE 0 END AS independent_reviewer
               FROM approvals a
               JOIN sdd_revision_approval_bindings b ON b.approval_id = a.approval_id
               LEFT JOIN sdd_revision_approval_reviewer_bindings rb
                 ON rb.approval_id = a.approval_id
                AND rb.decision_version = (
                    SELECT MAX(history.decision_version)
                    FROM sdd_revision_approval_reviewer_bindings history
                    WHERE history.approval_id = a.approval_id
                )
               LEFT JOIN sdd_revision_principal_bindings author
                 ON author.revision_id = b.revision_id
               WHERE b.revision_id = ?
               ORDER BY a.updated_at, a.created_at, a.approval_id""",
            (revision_id,),
        ).fetchall()

    evidence_linked = (
        revision["artifact_type"] != "verification_evidence"
        or revision.get("evidence_binding_kind") == "explicit_revision_link"
    )
    approvals = []
    now = datetime.now(timezone.utc)
    for row in rows:
        item = dict(row)
        effective_status = item["status"]
        if effective_status == "Pending":
            try:
                expires_at = datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00"))
            except (TypeError, ValueError) as error:
                raise SDDRevisionError("stored approval expiry timestamp is invalid") from error
            if expires_at.tzinfo is None:
                raise SDDRevisionError("stored approval expiry timestamp must include a timezone")
            if expires_at.astimezone(timezone.utc) <= now:
                effective_status = "Expired"
        item["effective_status"] = effective_status
        if item["reviewer_identity_kind"] is None and effective_status in {
            "Approved", "Denied", "Revoked",
        }:
            item["reviewer_identity_kind"] = "caller_asserted"
        item["trusted_review"] = bool(item.pop("independent_reviewer")) and evidence_linked
        approvals.append(item)

    latest = approvals[-1] if approvals else None
    if latest is None:
        review_state = "unreviewed"
    elif latest["effective_status"] == "Pending":
        review_state = "pending"
    elif latest["effective_status"] == "Approved":
        review_state = "trusted_reviewed" if latest["trusted_review"] else "approved_untrusted"
    elif latest["effective_status"] == "Denied":
        review_state = "denied"
    elif latest["effective_status"] == "Revoked":
        review_state = "revoked"
    else:
        review_state = "expired"

    return {
        "revision_id": revision["revision_id"],
        "project_id": revision["project_id"],
        "work_item_id": revision["work_item_id"],
        "artifact_type": revision["artifact_type"],
        "artifact_id": revision["artifact_id"],
        "artifact_digest": revision["artifact_digest"],
        "actor_identity_kind": revision["actor_identity_kind"],
        "author_subject_id": revision.get("identity_subject_id"),
        "evidence_binding_kind": revision.get("evidence_binding_kind"),
        "evidence_for_revision_id": revision.get("evidence_for_revision_id"),
        "specification_digest": revision.get("specification_digest"),
        "review_state": review_state,
        "trusted_review": bool(latest and latest["trusted_review"]),
        "reviewer_identity_kind": latest["reviewer_identity_kind"] if latest else None,
        "reviewer_subject_id": latest["reviewer_subject_id"] if latest else None,
        "approval_history": approvals,
        "read_only": True,
        "approval_performed": False,
        "dispatch_performed": False,
        "execution_performed": False,
        "limitations": [
            "Caller-asserted identities are not authenticated reviewer evidence.",
            "A trusted review proves configured principal-attestation checks and revision binding, not that project code executed or runtime isolation was achieved.",
        ],
    }
