"""Final delivery package, exact owner approval, and draft-PR handoff boundary."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from software_factory.artifacts import ArtifactStore
from software_factory.db import session
from software_factory.service import APPROVAL_ACTIONS, _append_event, _approval_scope, _now

_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")


class DeliveryHandoffNotQualified(RuntimeError):
    """Raised when a real GitHub Draft PR handoff is not configured and qualified."""


def prepare_delivery(
    database_path: str | Path,
    *,
    artifact_root: str | Path,
    work_item_id: str,
    attempt_id: str,
    verification_id: str,
    review_id: str,
    artifact_digest: str,
    base_branch: str,
    approval_ttl_seconds: int = 3600,
) -> dict[str, Any]:
    """Prepare a digest-bound delivery package and exact git.push owner approval."""
    for value, label in (
        (work_item_id, "work_item_id"),
        (attempt_id, "attempt_id"),
        (verification_id, "verification_id"),
        (review_id, "review_id"),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label} must not be empty")
    if type(approval_ttl_seconds) is not int or not 300 <= approval_ttl_seconds <= 86400:
        raise ValueError("approval_ttl_seconds must be between 300 and 86400")
    artifact = ArtifactStore(artifact_root).verify(artifact_digest)
    if not isinstance(base_branch, str) or not _BRANCH.fullmatch(base_branch):
        raise ValueError("base_branch must be a valid repository branch name")
    if ".." in base_branch or "//" in base_branch or base_branch.endswith("/"):
        raise ValueError("base_branch contains an unsafe path segment")

    identity_material = {
        "work_item_id": work_item_id.strip(),
        "attempt_id": attempt_id.strip(),
        "verification_id": verification_id.strip(),
        "review_id": review_id.strip(),
        "artifact_digest": artifact_digest,
        "base_branch": base_branch,
    }
    identity_json = json.dumps(
        identity_material, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    delivery_id = str(uuid.uuid5(uuid.NAMESPACE_URL, identity_json))
    now = _now()
    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        item = connection.execute(
            """
            SELECT wi.work_item_id, wi.project_id, wi.title, wi.status, wi.version,
                   p.repository
            FROM work_items AS wi
            JOIN projects AS p ON p.project_id = wi.project_id
            WHERE wi.work_item_id = ?
            """,
            (work_item_id.strip(),),
        ).fetchone()
        if item is None:
            raise ValueError(f"Unknown WorkItem: {work_item_id}")
        if item["status"] != "InReview":
            raise ValueError(f"WorkItem must be InReview for delivery; current status is {item['status']}")
        repository = item["repository"]
        if not isinstance(repository, str) or not _REPOSITORY.fullmatch(repository):
            raise ValueError("project repository must use owner/name form")
        if any(part in {".", ".."} for part in repository.split("/")):
            raise ValueError("project repository contains an unsafe path segment")

        attempt = connection.execute(
            """
            SELECT attempt_id, work_item_id, status, contract_digest, contract_json
            FROM dispatch_attempts WHERE attempt_id = ?
            """,
            (attempt_id.strip(),),
        ).fetchone()
        if (
            attempt is None
            or attempt["work_item_id"] != item["work_item_id"]
            or attempt["status"] != "Succeeded"
        ):
            raise ValueError("delivery requires a Succeeded dispatch attempt for this WorkItem")

        verification = connection.execute(
            """
            SELECT verification_id, work_item_id, attempt_id, work_item_version,
                   contract_digest, result_status, trusted
            FROM verification_runs WHERE verification_id = ?
            """,
            (verification_id.strip(),),
        ).fetchone()
        if (
            verification is None
            or verification["work_item_id"] != item["work_item_id"]
            or verification["attempt_id"] != attempt["attempt_id"]
            or verification["contract_digest"] != attempt["contract_digest"]
            or verification["result_status"] != "Passed"
            or verification["trusted"] != 1
        ):
            raise ValueError("delivery requires trusted Passed verification for this dispatch")

        transition = connection.execute(
            """
            SELECT payload_json FROM events
            WHERE aggregate_type = 'WorkItem' AND aggregate_id = ?
              AND event_type = 'WorkItemStatusChanged'
            ORDER BY created_at DESC, event_id DESC
            LIMIT 1
            """,
            (work_item_id.strip(),),
        ).fetchone()
        transition_payload = json.loads(transition["payload_json"]) if transition else {}
        if not (
            transition_payload.get("from_status") == "Verifying"
            and transition_payload.get("to_status") == "InReview"
            and transition_payload.get("previous_version") == verification["work_item_version"]
            and transition_payload.get("version") == item["version"]
        ):
            raise ValueError("trusted verification is stale for the current WorkItem review phase")

        review = connection.execute(
            """
            SELECT review_id, work_item_id, attempt_id, verification_id,
                   work_item_version, contract_digest, patch_digest,
                   result_status, trusted
            FROM review_runs WHERE review_id = ?
            """,
            (review_id.strip(),),
        ).fetchone()
        if (
            review is None
            or review["work_item_id"] != item["work_item_id"]
            or review["attempt_id"] != attempt["attempt_id"]
            or review["verification_id"] != verification["verification_id"]
            or review["work_item_version"] != item["version"]
            or review["contract_digest"] != attempt["contract_digest"]
            or review["patch_digest"] != artifact_digest
            or review["result_status"] != "Accepted"
            or review["trusted"] != 1
        ):
            raise ValueError("delivery requires a trusted Accepted review of the exact patch artifact")

        existing = connection.execute(
            "SELECT delivery_id FROM delivery_packages WHERE delivery_id = ?",
            (delivery_id,),
        ).fetchone()
        if existing is None:
            proposed_branch = (
                f"factory/delivery/{item['work_item_id']}/{artifact_digest[:12]}"
            )
            package_material = {
                "schema_version": 1,
                "delivery_id": delivery_id,
                "work_item_id": item["work_item_id"],
                "work_item_version": item["version"],
                "attempt_id": attempt["attempt_id"],
                "verification_id": verification["verification_id"],
                "review_id": review["review_id"],
                "contract_digest": attempt["contract_digest"],
                "artifact_digest": artifact_digest,
                "artifact_size_bytes": artifact["size_bytes"],
                "repository": repository,
                "base_branch": base_branch,
                "proposed_branch": proposed_branch,
            }
            package_digest = hashlib.sha256(
                json.dumps(
                    package_material, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            scope = {
                "project_id": item["project_id"],
                "work_item_id": item["work_item_id"],
                "delivery_id": delivery_id,
                "operation": "draft_pr",
                "artifact_digest": artifact_digest,
                "repository": repository,
                "base_branch": base_branch,
                "proposed_branch": proposed_branch,
            }
            scope_json = _approval_scope(
                scope, project_id=item["project_id"], work_item_id=item["work_item_id"]
            )
            if "git.push" not in APPROVAL_ACTIONS:
                raise ValueError("git.push is not a registered approval action")
            approval_id = str(uuid.uuid4())
            expires_at = (
                datetime.fromisoformat(now) + timedelta(seconds=approval_ttl_seconds)
            ).isoformat()
            connection.execute(
                """
                INSERT INTO approvals(
                    approval_id, work_item_id, action, subject_digest, scope_json,
                    status, expires_at, created_at, updated_at, version
                ) VALUES (?, ?, 'git.push', ?, ?, 'Pending', ?, ?, ?, 0)
                """,
                (
                    approval_id, item["work_item_id"], package_digest,
                    scope_json, expires_at, now, now,
                ),
            )
            connection.execute(
                """
                INSERT INTO delivery_packages(
                    delivery_id, work_item_id, work_item_version, attempt_id, verification_id, review_id,
                    approval_id, artifact_digest, artifact_size_bytes, package_digest,
                    repository, base_branch, proposed_branch, status, created_at,
                    updated_at, version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Prepared', ?, ?, 0)
                """,
                (
                    delivery_id, item["work_item_id"], item["version"], attempt["attempt_id"],
                    verification["verification_id"], review["review_id"], approval_id,
                    artifact_digest, artifact["size_bytes"], package_digest, repository,
                    base_branch, proposed_branch, now, now,
                ),
            )
            _append_event(
                connection,
                aggregate_type="Approval",
                aggregate_id=approval_id,
                event_type="ApprovalRequested",
                payload={
                    "work_item_id": item["work_item_id"],
                    "action": "git.push",
                    "subject_digest": package_digest,
                    "scope": json.loads(scope_json),
                    "expires_at": expires_at,
                },
                created_at=now,
            )
            _append_event(
                connection,
                aggregate_type="DeliveryPackage",
                aggregate_id=delivery_id,
                event_type="DeliveryPackagePrepared",
                payload={
                    "work_item_id": item["work_item_id"],
                    "attempt_id": attempt["attempt_id"],
                    "artifact_digest": artifact_digest,
                    "package_digest": package_digest,
                    "approval_id": approval_id,
                    "status": "Prepared",
                },
                created_at=now,
            )
    
    return get_delivery_package(database_path, delivery_id=delivery_id)


def authorize_delivery(
    database_path: str | Path,
    *,
    delivery_id: str,
    approval_id: str,
    artifact_root: str | Path,
) -> dict[str, Any]:
    """Atomically consume the exact approved git.push permission for this package."""
    if not isinstance(delivery_id, str) or not delivery_id.strip():
        raise ValueError("delivery_id must not be empty")
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise ValueError("approval_id must not be empty")
    preflight = get_delivery_package(database_path, delivery_id=delivery_id.strip())
    artifact = ArtifactStore(artifact_root).verify(preflight["artifact_digest"])
    if artifact["size_bytes"] != preflight["artifact_size_bytes"]:
        raise ValueError("artifact size does not match the approved delivery package")
    now = _now()
    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        package = connection.execute(
            "SELECT * FROM delivery_packages WHERE delivery_id = ?",
            (delivery_id.strip(),),
        ).fetchone()
        if package is None:
            raise ValueError(f"Unknown delivery package: {delivery_id}")
        if package["status"] == "Authorized":
            if package["approval_id"] != approval_id:
                raise ValueError("delivery package was authorized by a different approval")
            return _delivery_record(package)
        if package["status"] != "Prepared":
            raise ValueError(f"delivery package cannot be authorized from {package['status']}")
        if package["approval_id"] != approval_id.strip():
            raise ValueError("approval does not belong to this delivery package")

        approval = connection.execute(
            "SELECT * FROM approvals WHERE approval_id = ?",
            (approval_id.strip(),),
        ).fetchone()
        if approval is None:
            raise ValueError(f"Unknown approval: {approval_id}")
        if approval["action"] != "git.push" or approval["subject_digest"] != package["package_digest"]:
            raise ValueError("approval action or package digest mismatch")

        current_item = connection.execute(
            "SELECT status, version FROM work_items WHERE work_item_id = ?",
            (package["work_item_id"],),
        ).fetchone()
        current_attempt = connection.execute(
            "SELECT status, contract_digest FROM dispatch_attempts WHERE attempt_id = ?",
            (package["attempt_id"],),
        ).fetchone()
        current_verification = connection.execute(
            """
            SELECT verification_id FROM verification_runs
            WHERE verification_id = ? AND work_item_id = ? AND attempt_id = ?
              AND contract_digest = ? AND trusted = 1 AND result_status = 'Passed'
            """,
            (
                package["verification_id"], package["work_item_id"],
                package["attempt_id"],
                current_attempt["contract_digest"] if current_attempt is not None else "",
            ),
        ).fetchone()
        current_review = connection.execute(
            """
            SELECT review_id FROM review_runs
            WHERE review_id = ? AND work_item_id = ? AND attempt_id = ?
              AND verification_id = ? AND work_item_version = ?
              AND contract_digest = ? AND patch_digest = ?
              AND trusted = 1 AND result_status = 'Accepted'
            """,
            (
                package["review_id"], package["work_item_id"], package["attempt_id"],
                package["verification_id"], package["work_item_version"],
                current_attempt["contract_digest"] if current_attempt is not None else "",
                package["artifact_digest"],
            ),
        ).fetchone()
        stale = (
            current_item is None
            or current_item["status"] != "InReview"
            or current_item["version"] != package["work_item_version"]
            or current_attempt is None
            or current_attempt["status"] != "Succeeded"
            or current_verification is None
            or current_review is None
        )
        if stale:
            if approval["status"] in {"Pending", "Approved"}:
                next_approval_version = approval["version"] + 1
                connection.execute(
                    """
                    UPDATE approvals
                    SET status = 'Revoked', version = ?, updated_at = ?, revoked_at = ?
                    WHERE approval_id = ? AND version = ?
                    """,
                    (next_approval_version, now, now, approval_id.strip(), approval["version"]),
                )
                _append_event(
                    connection,
                    aggregate_type="Approval",
                    aggregate_id=approval_id.strip(),
                    event_type="ApprovalRevoked",
                    payload={"work_item_id": package["work_item_id"], "delivery_id": delivery_id.strip()},
                    created_at=now,
                )
            next_package_version = package["version"] + 1
            connection.execute(
                """
                UPDATE delivery_packages
                SET status = 'Cancelled', updated_at = ?, version = ?
                WHERE delivery_id = ? AND version = ?
                """,
                (now, next_package_version, delivery_id.strip(), package["version"]),
            )
            _append_event(
                connection,
                aggregate_type="DeliveryPackage",
                aggregate_id=delivery_id.strip(),
                event_type="DeliveryPackageCancelled",
                payload={"reason": "delivery evidence or WorkItem version is stale"},
                created_at=now,
            )
            row = connection.execute(
                "SELECT * FROM delivery_packages WHERE delivery_id = ?",
                (delivery_id.strip(),),
            ).fetchone()
            return _delivery_record(row)

        if approval["status"] != "Approved":
            raise ValueError(f"delivery approval is not Approved: {approval['status']}")

        expected_scope = {
            "project_id": _project_id_for_work_item(connection, package["work_item_id"]),
            "work_item_id": package["work_item_id"],
            "delivery_id": package["delivery_id"],
            "operation": "draft_pr",
            "artifact_digest": package["artifact_digest"],
            "repository": package["repository"],
            "base_branch": package["base_branch"],
            "proposed_branch": package["proposed_branch"],
        }
        expected_scope_json = _approval_scope(
            expected_scope,
            project_id=expected_scope["project_id"],
            work_item_id=package["work_item_id"],
        )
        if approval["scope_json"] != expected_scope_json:
            raise ValueError("approval scope does not match delivery package")
        if datetime.fromisoformat(approval["expires_at"]) <= datetime.fromisoformat(now):
            next_approval_version = approval["version"] + 1
            connection.execute(
                """
                UPDATE approvals SET status = 'Expired', version = ?, updated_at = ?
                WHERE approval_id = ? AND version = ?
                """,
                (next_approval_version, now, approval_id.strip(), approval["version"]),
            )
            next_package_version = package["version"] + 1
            connection.execute(
                """
                UPDATE delivery_packages
                SET status = 'Expired', updated_at = ?, version = ?
                WHERE delivery_id = ? AND version = ?
                """,
                (now, next_package_version, delivery_id.strip(), package["version"]),
            )
            _append_event(
                connection,
                aggregate_type="Approval",
                aggregate_id=approval_id.strip(),
                event_type="ApprovalExpired",
                payload={"work_item_id": package["work_item_id"], "action": "git.push"},
                created_at=now,
            )
            _append_event(
                connection,
                aggregate_type="DeliveryPackage",
                aggregate_id=delivery_id.strip(),
                event_type="DeliveryPackageExpired",
                payload={"approval_id": approval_id.strip()},
                created_at=now,
            )
            row = connection.execute(
                "SELECT * FROM delivery_packages WHERE delivery_id = ?",
                (delivery_id.strip(),),
            ).fetchone()
            return _delivery_record(row)

        next_approval_version = approval["version"] + 1
        connection.execute(
            """
            UPDATE approvals
            SET status = 'Consumed', version = ?, updated_at = ?, consumed_at = ?
            WHERE approval_id = ? AND version = ?
            """,
            (next_approval_version, now, now, approval_id.strip(), approval["version"]),
        )
        next_package_version = package["version"] + 1
        connection.execute(
            """
            UPDATE delivery_packages
            SET status = 'Authorized', updated_at = ?, version = ?
            WHERE delivery_id = ? AND version = ?
            """,
            (now, next_package_version, delivery_id.strip(), package["version"]),
        )
        _append_event(
            connection,
            aggregate_type="Approval",
            aggregate_id=approval_id.strip(),
            event_type="ApprovalConsumed",
            payload={
                "work_item_id": package["work_item_id"],
                "delivery_id": delivery_id.strip(),
                "action": "git.push",
                "subject_digest": package["package_digest"],
                "status": "Consumed",
                "version": next_approval_version,
            },
            created_at=now,
        )
        _append_event(
            connection,
            aggregate_type="DeliveryPackage",
            aggregate_id=delivery_id.strip(),
            event_type="DeliveryPackageAuthorized",
            payload={
                "approval_id": approval_id.strip(),
                "package_digest": package["package_digest"],
                "status": "Authorized",
                "version": next_package_version,
            },
            created_at=now,
        )
        row = connection.execute(
            "SELECT * FROM delivery_packages WHERE delivery_id = ?",
            (delivery_id.strip(),),
        ).fetchone()
    return _delivery_record(row)


def get_delivery_package(database_path: str | Path, *, delivery_id: str) -> dict[str, Any]:
    with session(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM delivery_packages WHERE delivery_id = ?",
            (delivery_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Unknown delivery package: {delivery_id}")
        approval = connection.execute(
            """
            SELECT approval_id, action, subject_digest, scope_json,
                   status, expires_at, version
            FROM approvals WHERE approval_id = ?
            """,
            (row["approval_id"],),
        ).fetchone()
    result = _delivery_record(row)
    result["approval"] = dict(approval)
    result["approval"]["scope"] = json.loads(result["approval"].pop("scope_json"))
    return result


def draft_pr_payload(database_path: str | Path, *, delivery_id: str) -> dict[str, Any]:
    package = get_delivery_package(database_path, delivery_id=delivery_id)
    if package["status"] != "Authorized":
        raise ValueError("Draft PR payload requires an Authorized delivery package")
    with session(database_path) as connection:
        item = connection.execute(
            "SELECT title FROM work_items WHERE work_item_id = ?",
            (package["work_item_id"],),
        ).fetchone()
    return {
        "repository": package["repository"],
        "base": package["base_branch"],
        "head": package["proposed_branch"],
        "title": f"[Software Factory] {item['title']}",
        "body": (
            "## Factory delivery\n\n"
            f"- WorkItem: {package['work_item_id']}\n"
            f"- Dispatch attempt: {package['attempt_id']}\n"
            f"- Verification: {package['verification_id']}\n"
            f"- Independent review: {package['review_id']}\n"
            f"- Patch artifact SHA-256: {package['artifact_digest']}\n"
            f"- Delivery package SHA-256: {package['package_digest']}\n\n"
            "This Draft PR handoff is authorized for review only. "
            "No merge or deployment is authorized."
        ),
        "draft": True,
        "merge_allowed": False,
        "deployment_allowed": False,
        "external_pr_created": False,
    }


class DraftPRHandoffAdapter:
    """Fail-closed placeholder; this module never pushes branches or creates PRs."""

    integration_name = "github-draft-pr"

    def assert_qualified(self) -> None:
        raise DeliveryHandoffNotQualified(
            "GitHub Draft PR creation is disabled until a least-privilege GitHub App "
            "credential broker and protected push boundary are integrated."
        )

    def create_draft_pr(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.assert_qualified()
        raise DeliveryHandoffNotQualified("unreachable: GitHub handoff is not qualified")


def handoff_status() -> dict[str, Any]:
    return {
        "draft_pr_payload": "available_after_owner_approval",
        "github_draft_pr_creation": "disabled",
        "merge": "disabled",
        "deployment": "disabled",
        "reason": "No Factory-owned least-privilege GitHub credential broker is integrated.",
    }


def _project_id_for_work_item(connection, work_item_id: str) -> str:
    row = connection.execute(
        "SELECT project_id FROM work_items WHERE work_item_id = ?",
        (work_item_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Unknown WorkItem: {work_item_id}")
    return row["project_id"]


def _delivery_record(row) -> dict[str, Any]:
    return dict(row)
