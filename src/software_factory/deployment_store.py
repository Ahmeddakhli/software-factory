"""Persistent, approval-bound deployment lifecycle and promotion ledger."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

from software_factory.db import session
from software_factory.service import _append_event, _approval_scope, _now

_SHA = re.compile(r"^[0-9a-f]{64}$")
_COMMIT = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_TARGET = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_ENVIRONMENTS = {"preview", "staging", "production"}
_TRANSITIONS = {
    "Prepared": {"Deploying", "Failed", "RecoveryRequired"},
    "Deploying": {"Healthy", "Failed", "RolledBack", "RecoveryRequired"},
    "Healthy": {"RolledBack", "RecoveryRequired"},
}


class DeploymentLedgerError(ValueError):
    """Raised when a deployment run or promotion violates its contract."""


def _required(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DeploymentLedgerError(f"{field} must be a non-empty string")
    return value.strip()


def _run_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def prepare_deployment_run(
    database_path: str | Path,
    *,
    approval_id: str,
    action: str,
    subject_digest: str,
    scope: dict[str, Any],
    owner_trust_store_path: str | Path | None = None,
) -> dict[str, Any]:
    """Consume an exact deployment approval and create its run in one transaction."""
    approval_id = _required(approval_id, "approval_id")
    if not _UUID.fullmatch(approval_id):
        raise DeploymentLedgerError("approval_id must be a UUID")
    if action not in {f"deploy.{environment}" for environment in _ENVIRONMENTS}:
        raise DeploymentLedgerError("unsupported deployment action")
    if not isinstance(subject_digest, str) or not _SHA.fullmatch(subject_digest):
        raise DeploymentLedgerError("subject_digest must be a lowercase SHA-256 digest")

    expired = False
    prepared: dict[str, Any] | None = None
    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        approval = connection.execute(
            """
            SELECT approval_id, work_item_id, action, subject_digest,
                   scope_json, status, expires_at, version
            FROM approvals WHERE approval_id = ?
            """,
            (approval_id,),
        ).fetchone()
        if approval is None:
            raise DeploymentLedgerError("unknown deployment approval")
        work_item = connection.execute(
            "SELECT project_id FROM work_items WHERE work_item_id = ?",
            (approval["work_item_id"],),
        ).fetchone()
        if work_item is None:
            raise DeploymentLedgerError("approval WorkItem no longer exists")

        normalized_scope = _approval_scope(
            scope,
            project_id=work_item["project_id"],
            work_item_id=approval["work_item_id"],
        )
        binding = connection.execute(
            """
            SELECT decision_version, decision_status, action, subject_digest,
                   issuer, subject_id, roles_json, assertion_id, signer_id,
                   assurance_level, audience, session_binding_digest,
                   claims_digest, attestation_json, created_at
            FROM approval_principal_bindings
            WHERE approval_id = ? AND decision_version = ?
            """,
            (
                approval_id,
                approval["version"] if approval["status"] == "Approved" else approval["version"] - 1,
            ),
        ).fetchone()
        if (
            binding is None
            or binding["decision_status"] != "Approved"
            or binding["action"] != approval["action"]
            or binding["subject_digest"] != approval["subject_digest"]
            or binding["issuer"] != "software-factory-local-owner"
            or "approver" not in json.loads(binding["roles_json"])
        ):
            raise DeploymentLedgerError(
                "deployment approval requires an exact passphrase-protected local owner attestation"
            )
        if owner_trust_store_path is None:
            raise DeploymentLedgerError(
                "deployment requires the active local owner trust store to verify key status"
            )

        if action != approval["action"]:
            raise DeploymentLedgerError("deployment approval action mismatch")
        if subject_digest != approval["subject_digest"]:
            raise DeploymentLedgerError("deployment approval digest mismatch")
        if normalized_scope != approval["scope_json"]:
            raise DeploymentLedgerError("deployment approval scope mismatch")
        details = json.loads(normalized_scope)
        environment = details.get("environment")
        if environment not in _ENVIRONMENTS or action != f"deploy.{environment}":
            raise DeploymentLedgerError("deployment approval environment mismatch")
        provider_id = _required(details.get("provider_id"), "provider_id")
        target_id = _required(details.get("target_id"), "target_id")
        branch = _required(details.get("branch"), "branch")
        commit_sha = _required(details.get("commit_sha"), "commit_sha")
        artifact_digest = _required(details.get("artifact_digest"), "artifact_digest")
        plan_digest = _required(details.get("plan_digest"), "plan_digest")
        previous_value = _required(details.get("previous_deployment_id"), "previous_deployment_id")
        previous_deployment_id = None if previous_value == "none" else previous_value

        try:
            binding_digest = approval_decision_binding_digest(
                approval_id=approval_id,
                action=approval["action"],
                subject_digest=approval["subject_digest"],
                scope=details,
                decision=binding["decision_status"],
                expected_version=binding["decision_version"] - 1,
            )
            verified_owner = verify_owner_approval_assertion(
                json.loads(binding["attestation_json"]),
                owner_id=binding["subject_id"],
                trust_store_path=owner_trust_store_path,
                expected_binding_digest=binding_digest,
                now=datetime.fromisoformat(binding["created_at"]),
            )
        except (OwnerApprovalIdentityError, OSError, ValueError, TypeError) as error:
            raise DeploymentLedgerError(
                "deployment owner attestation is no longer trusted or cannot be verified"
            ) from error
        if (
            verified_owner["claims_digest"] != binding["claims_digest"]
            or verified_owner["signer_id"] != binding["signer_id"]
            or verified_owner["subject_id"] != binding["subject_id"]
            or verified_owner["assertion_id"] != binding["assertion_id"]
            or verified_owner["audience"] != binding["audience"]
            or verified_owner["session_binding_digest"] != binding["session_binding_digest"]
            or verified_owner["assurance_level"] != binding["assurance_level"]
        ):
            raise DeploymentLedgerError("deployment owner attestation claims do not match the stored binding")

        existing = connection.execute(
            "SELECT * FROM deployment_runs WHERE approval_id = ?", (approval_id,)
        ).fetchone()
        if existing is not None:
            existing_run = _run_dict(existing)
            if (
                existing_run["project_id"] != work_item["project_id"]
                or existing_run["work_item_id"] != approval["work_item_id"]
                or existing_run["provider_id"] != provider_id
                or existing_run["target_id"] != target_id
                or existing_run["environment"] != environment
                or existing_run["branch"] != branch
                or existing_run["commit_sha"] != commit_sha
                or existing_run["artifact_digest"] != artifact_digest
                or existing_run["plan_digest"] != plan_digest
                or existing_run["previous_deployment_id"] != previous_deployment_id
            ):
                raise DeploymentLedgerError("approval already has a deployment run for a different plan")
            return {**existing_run, "idempotent": True}

        if approval["status"] != "Approved":
            raise DeploymentLedgerError(f"deployment approval is not consumable: {approval['status']}")

        if provider_id != "cloudflare_pages":
            raise DeploymentLedgerError("only the Cloudflare Pages adapter is currently supported")
        if not _TARGET.fullmatch(target_id):
            raise DeploymentLedgerError("Cloudflare Pages target ID is invalid")
        if not _BRANCH.fullmatch(branch) or ".." in branch.split("/"):
            raise DeploymentLedgerError("deployment branch is invalid")
        if not _COMMIT.fullmatch(commit_sha):
            raise DeploymentLedgerError("commit_sha is invalid")
        if not _SHA.fullmatch(artifact_digest) or not _SHA.fullmatch(plan_digest):
            raise DeploymentLedgerError("artifact or plan digest is invalid")
        if subject_digest != plan_digest:
            raise DeploymentLedgerError("approval subject digest must equal the deployment plan digest")
        if previous_deployment_id is not None and not _UUID.fullmatch(previous_deployment_id):
            raise DeploymentLedgerError("previous_deployment_id must be a UUID")
        if environment == "preview" and previous_deployment_id is not None:
            raise DeploymentLedgerError("preview cannot have a rollback target")

        if environment in {"staging", "production"}:
            lower_environment = "preview" if environment == "staging" else "staging"
            lower = connection.execute(
                """
                SELECT deployment_id
                FROM deployment_runs
                WHERE project_id = ? AND environment = ?
                  AND artifact_digest = ? AND commit_sha = ? AND status = 'Healthy'
                ORDER BY created_at DESC, deployment_id DESC
                LIMIT 1
                """,
                (work_item["project_id"], lower_environment, artifact_digest, commit_sha),
            ).fetchone()
            if lower is None:
                raise DeploymentLedgerError(
                    f"{environment} promotion requires a Healthy {lower_environment} run "
                    "for the exact same artifact digest and commit"
                )

        now = _now()
        if datetime.fromisoformat(approval["expires_at"]) <= datetime.fromisoformat(now):
            expired = True
            next_version = approval["version"] + 1
            connection.execute(
                """
                UPDATE approvals SET status = 'Expired', version = ?, updated_at = ?
                WHERE approval_id = ? AND version = ?
                """,
                (next_version, now, approval_id, approval["version"]),
            )
            _append_event(
                connection,
                aggregate_type="Approval",
                aggregate_id=approval_id,
                event_type="ApprovalExpired",
                payload={
                    "work_item_id": approval["work_item_id"],
                    "action": approval["action"],
                    "subject_digest": approval["subject_digest"],
                    "status": "Expired",
                    "version": next_version,
                },
                created_at=now,
            )
        else:
            next_version = approval["version"] + 1
            connection.execute(
                """
                UPDATE approvals
                SET status = 'Consumed', version = ?, updated_at = ?, consumed_at = ?
                WHERE approval_id = ? AND version = ?
                """,
                (next_version, now, now, approval_id, approval["version"]),
            )
            _append_event(
                connection,
                aggregate_type="Approval",
                aggregate_id=approval_id,
                event_type="ApprovalConsumed",
                payload={
                    "work_item_id": approval["work_item_id"],
                    "action": approval["action"],
                    "subject_digest": approval["subject_digest"],
                    "status": "Consumed",
                    "version": next_version,
                },
                created_at=now,
            )
            deployment_id = str(uuid.uuid4())
            connection.execute(
                """
                INSERT INTO deployment_runs(
                    deployment_id, project_id, work_item_id, approval_id,
                    provider_id, target_id, environment, profile, branch,
                    commit_sha, artifact_digest, plan_digest, previous_deployment_id,
                    status, health_status, rollback_status, created_at, updated_at, version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'static_spa', ?, ?, ?, ?, ?,
                          'Prepared', 'pending', 'not_attempted', ?, ?, 0)
                """,
                (
                    deployment_id, work_item["project_id"], approval["work_item_id"],
                    approval_id, provider_id, target_id, environment, branch,
                    commit_sha, artifact_digest, plan_digest, previous_deployment_id,
                    now, now,
                ),
            )
            _append_event(
                connection,
                aggregate_type="DeploymentRun",
                aggregate_id=deployment_id,
                event_type="DeploymentRunPrepared",
                payload={
                    "project_id": work_item["project_id"],
                    "work_item_id": approval["work_item_id"],
                    "approval_id": approval_id,
                    "provider_id": provider_id,
                    "target_id": target_id,
                    "environment": environment,
                    "artifact_digest": artifact_digest,
                    "plan_digest": plan_digest,
                    "status": "Prepared",
                    "version": 0,
                },
                created_at=now,
            )
            prepared = connection.execute(
                "SELECT * FROM deployment_runs WHERE deployment_id = ?",
                (deployment_id,),
            ).fetchone()

    if expired:
        raise DeploymentLedgerError("deployment approval expired before consumption")
    if prepared is None:
        raise DeploymentLedgerError("deployment run could not be prepared")
    return _run_dict(prepared)


def transition_deployment_run(
    database_path: str | Path,
    *,
    deployment_id: str,
    expected_version: int,
    status: str,
    provider_deployment_id: str | None = None,
    deployment_url: str | None = None,
    health_status: str | None = None,
    rollback_status: str | None = None,
    error_type: str | None = None,
) -> dict[str, Any]:
    deployment_id = _required(deployment_id, "deployment_id")
    if not _UUID.fullmatch(deployment_id):
        raise DeploymentLedgerError("deployment_id must be a UUID")
    if type(expected_version) is not int or expected_version < 0:
        raise DeploymentLedgerError("expected_version must be a non-negative integer")
    if status not in {"Deploying", "Healthy", "Failed", "RolledBack", "RecoveryRequired"}:
        raise DeploymentLedgerError("unsupported deployment status")

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM deployment_runs WHERE deployment_id = ?", (deployment_id,)
        ).fetchone()
        if row is None:
            raise DeploymentLedgerError("deployment run not found")
        if row["version"] != expected_version:
            raise DeploymentLedgerError("stale deployment run version")
        if status not in _TRANSITIONS.get(row["status"], set()):
            raise DeploymentLedgerError(
                f"invalid deployment transition: {row['status']} -> {status}"
            )

        if provider_deployment_id is not None and not _UUID.fullmatch(provider_deployment_id):
            raise DeploymentLedgerError("provider_deployment_id must be a UUID")
        if deployment_url is not None:
            parsed = urlsplit(deployment_url)
            if (
                parsed.scheme != "https" or not parsed.hostname
                or not parsed.hostname.endswith(".pages.dev")
                or parsed.username or parsed.password or parsed.port not in {None, 443}
                or parsed.query or parsed.fragment
            ):
                raise DeploymentLedgerError("deployment_url must be an HTTPS Pages deployment URL")
        next_provider_id = provider_deployment_id or row["provider_deployment_id"]
        next_url = deployment_url or row["deployment_url"]
        next_health = health_status or row["health_status"]
        next_rollback = rollback_status or row["rollback_status"]
        if status == "Healthy" and (not next_provider_id or not next_url or next_health != "healthy"):
            raise DeploymentLedgerError("Healthy status requires a provider release and passing health check")
        if status == "RolledBack" and next_rollback != "succeeded":
            raise DeploymentLedgerError("RolledBack status requires a verified successful rollback")
        if status == "RecoveryRequired" and next_rollback not in {
            "failed", "unavailable_no_previous_release"
        } and next_health not in {"unknown", "unhealthy"}:
            raise DeploymentLedgerError("RecoveryRequired requires failed rollback or unhealthy/unknown health")
        if status == "Deploying" and not next_provider_id:
            raise DeploymentLedgerError("Deploying status requires a provider deployment ID")
        if status == "Deploying" and not next_url:
            raise DeploymentLedgerError("Deploying status requires the provider deployment URL")

        now = _now()
        next_version = expected_version + 1
        connection.execute(
            """
            UPDATE deployment_runs
            SET status = ?, provider_deployment_id = ?, deployment_url = ?,
                health_status = ?, rollback_status = ?, error_type = ?,
                updated_at = ?, version = ?
            WHERE deployment_id = ? AND version = ?
            """,
            (
                status, next_provider_id, next_url, next_health, next_rollback,
                error_type, now, next_version, deployment_id, expected_version,
            ),
        )
        _append_event(
            connection,
            aggregate_type="DeploymentRun",
            aggregate_id=deployment_id,
            event_type=f"DeploymentRun{status}",
            payload={
                "status": status,
                "provider_deployment_id": next_provider_id,
                "deployment_url": next_url,
                "health_status": next_health,
                "rollback_status": next_rollback,
                "error_type": error_type,
                "version": next_version,
            },
            created_at=now,
        )
        updated = connection.execute(
            "SELECT * FROM deployment_runs WHERE deployment_id = ?",
            (deployment_id,),
        ).fetchone()
    return _run_dict(updated)


def get_deployment_run(database_path: str | Path, *, deployment_id: str) -> dict[str, Any]:
    with session(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM deployment_runs WHERE deployment_id = ?", (deployment_id,)
        ).fetchone()
    if row is None:
        raise DeploymentLedgerError("deployment run not found")
    return _run_dict(row)


def get_deployment_run_by_approval(
    database_path: str | Path, *, approval_id: str
) -> dict[str, Any] | None:
    with session(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM deployment_runs WHERE approval_id = ?", (approval_id,)
        ).fetchone()
    return _run_dict(row) if row is not None else None


def list_deployment_runs(
    database_path: str | Path,
    *,
    project_id: str,
    environment: str | None = None,
) -> list[dict[str, Any]]:
    if environment is not None and environment not in _ENVIRONMENTS:
        raise DeploymentLedgerError("unknown deployment environment")
    query = "SELECT * FROM deployment_runs WHERE project_id = ?"
    values: list[Any] = [project_id]
    if environment is not None:
        query += " AND environment = ?"
        values.append(environment)
    query += " ORDER BY created_at DESC, deployment_id DESC"
    with session(database_path) as connection:
        rows = connection.execute(query, values).fetchall()
    return [_run_dict(row) for row in rows]


def deployment_ledger_status() -> dict[str, Any]:
    return {
        "persistent_ledger": "available",
        "deployment_broker": "available",
        "cloudflare_pages_adapter": "available",
        "approval_bound": True,
        "trusted_owner_identity": "local_owner_attestation_and_active_trust_store_required",
        "promotion_order": "preview_to_staging_to_production",
        "same_artifact_and_commit_required": True,
        "live_deployment_enabled": False,
        "reason": (
            "The broker and provider adapter are implemented, but live enablement still requires "
            "a qualified isolated build runtime, a passphrase-protected owner identity, signed decision binding, and active owner trust store, "
            "owner-configured Pages projects and credentials, and a disposable promotion/rollback drill."
        ),
    }


class DeploymentRunAuthorizer:
    """Adapter used by a provider client to consume approval and create a durable run."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        owner_trust_store_path: str | Path | None = None,
    ):
        self.database_path = Path(database_path)
        self.owner_trust_store_path = (
            Path(owner_trust_store_path) if owner_trust_store_path is not None else None
        )

    def consume(
        self,
        *,
        approval_id: str,
        action: str,
        subject_digest: str,
        scope: dict[str, str],
    ) -> dict[str, Any]:
        run = prepare_deployment_run(
            self.database_path,
            approval_id=approval_id,
            action=action,
            subject_digest=subject_digest,
            scope=scope,
            owner_trust_store_path=self.owner_trust_store_path,
        )
        return {
            "consumed": True,
            "status": "Consumed",
            "deployment_run_id": run["deployment_id"],
            "version": run["version"],
            "idempotent": run.get("idempotent", False),
        }
