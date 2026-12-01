"""Read-only review evidence with a strict fixture/trusted boundary."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from software_factory.db import session
from software_factory.service import _append_event, _now
from software_factory.verification import VerificationNotQualified

_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def record_fixture_review(
    database_path: str | Path,
    *,
    attempt_id: str,
    reviewer_id: str,
    patch_digest: str,
    summary: str,
    findings: list[dict[str, Any]],
) -> dict[str, Any]:
    """Record a read-only, explicitly untrusted review fixture."""
    if not isinstance(attempt_id, str) or not attempt_id.strip():
        raise ValueError("attempt_id must not be empty")
    if not isinstance(reviewer_id, str) or not reviewer_id.strip() or len(reviewer_id.strip()) > 128:
        raise ValueError("reviewer_id must be a non-empty string of at most 128 characters")
    reviewer_id = reviewer_id.strip()
    if not isinstance(patch_digest, str) or not _DIGEST.fullmatch(patch_digest):
        raise ValueError("patch_digest must be a lowercase SHA-256 digest")
    if not isinstance(summary, str) or not summary.strip() or len(summary.strip()) > 2048:
        raise ValueError("summary must be a non-empty string of at most 2048 characters")
    if not isinstance(findings, list) or len(findings) > 100:
        raise ValueError("findings must be a list containing at most 100 items")

    normalized: list[dict[str, Any]] = []
    for finding in findings:
        required = {"severity", "category", "path", "line_start", "line_end", "title", "description"}
        if not isinstance(finding, dict) or set(finding) != required:
            raise ValueError("each finding must contain severity, category, path, line_start, line_end, title, and description")
        severity = finding["severity"]
        if not isinstance(severity, str) or severity not in {"info", "warning", "blocker"}:
            raise ValueError("finding severity must be info, warning, or blocker")
        category = finding["category"]
        if not isinstance(category, str) or not category.strip() or len(category.strip()) > 64:
            raise ValueError("finding category must be a non-empty string of at most 64 characters")
        path = finding["path"]
        if path is not None:
            if not isinstance(path, str) or not path or len(path) > 512 or "\\" in path or "\x00" in path:
                raise ValueError("finding path must be a safe relative POSIX path")
            parsed = PurePosixPath(path)
            raw_parts = path.split("/")
            if parsed.is_absolute() or any(part in {"", ".", ".."} for part in raw_parts):
                raise ValueError("finding path must not be absolute or traverse directories")
        line_start = finding["line_start"]
        line_end = finding["line_end"]
        for label, number in (("line_start", line_start), ("line_end", line_end)):
            if number is not None and (type(number) is not int or number < 1):
                raise ValueError(f"{label} must be a positive integer or null")
        if line_start is not None and line_end is not None and line_end < line_start:
            raise ValueError("line_end must be greater than or equal to line_start")
        title = finding["title"]
        description = finding["description"]
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200:
            raise ValueError("finding title must be a non-empty string of at most 200 characters")
        if not isinstance(description, str) or not description.strip() or len(description.strip()) > 2048:
            raise ValueError("finding description must be a non-empty string of at most 2048 characters")
        normalized.append({
            "severity": severity,
            "category": category.strip(),
            "path": path,
            "line_start": line_start,
            "line_end": line_end,
            "title": title.strip(),
            "description": description.strip(),
        })

    result_status = (
        "Blocked" if any(item["severity"] == "blocker" for item in normalized)
        else "ChangesRequested" if any(item["severity"] == "warning" for item in normalized)
        else "Accepted"
    )

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        attempt = connection.execute(
            """
            SELECT da.work_item_id, da.status, da.contract_digest,
                   da.worker_id, da.contract_json
            FROM dispatch_attempts AS da
            WHERE da.attempt_id = ?
            """,
            (attempt_id.strip(),),
        ).fetchone()
        if attempt is None:
            raise ValueError(f"Unknown dispatch attempt: {attempt_id}")
        if attempt["status"] != "Succeeded":
            raise ValueError("review requires a Succeeded dispatch attempt")
        contract = json.loads(attempt["contract_json"])
        worker_id = contract["worker_id"]
        if reviewer_id == worker_id:
            raise ValueError("reviewer must be independent from the Worker")

        item = connection.execute(
            "SELECT status, version FROM work_items WHERE work_item_id = ?",
            (attempt["work_item_id"],),
        ).fetchone()
        if item is None:
            raise ValueError(f"Unknown WorkItem: {attempt['work_item_id']}")
        if item["status"] != "InReview":
            raise ValueError(f"WorkItem must be InReview before review; current status is {item['status']}")

        verification = connection.execute(
            """
            SELECT vr.verification_id, vr.work_item_version, vr.contract_digest,
                   vr.result_status
            FROM verification_runs AS vr
            JOIN dispatch_attempts AS verified_attempt
              ON verified_attempt.attempt_id = vr.attempt_id
             AND verified_attempt.contract_digest = vr.contract_digest
             AND verified_attempt.status = 'Succeeded'
            WHERE vr.work_item_id = ? AND vr.trusted = 1
              AND vr.result_status = 'Passed'
              AND vr.contract_digest = ?
            ORDER BY vr.created_at DESC, vr.verification_id DESC
            LIMIT 1
            """,
            (attempt["work_item_id"], attempt["contract_digest"]),
        ).fetchone()
        if verification is None:
            raise ValueError("review requires trusted passing verification for this dispatch contract")

        transition = connection.execute(
            """
            SELECT payload_json FROM events
            WHERE aggregate_type = 'WorkItem' AND aggregate_id = ?
              AND event_type = 'WorkItemStatusChanged'
            ORDER BY created_at DESC, event_id DESC
            LIMIT 1
            """,
            (attempt["work_item_id"],),
        ).fetchone()
        transition_payload = json.loads(transition["payload_json"]) if transition else {}
        if not (
            transition_payload.get("from_status") == "Verifying"
            and transition_payload.get("to_status") == "InReview"
            and transition_payload.get("previous_version") == verification["work_item_version"]
            and transition_payload.get("version") == item["version"]
        ):
            raise ValueError("trusted verification is stale or WorkItem did not enter InReview from Verifying")

        review_id = str(uuid.uuid4())
        now = _now()
        connection.execute(
            """
            INSERT INTO review_runs(
                review_id, work_item_id, attempt_id, verification_id,
                work_item_version, contract_digest, patch_digest,
                worker_id, reviewer_id, reviewer_kind, trusted,
                result_status, summary, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'fixture', 0, ?, ?, ?)
            """,
            (
                review_id, attempt["work_item_id"], attempt_id.strip(),
                verification["verification_id"], item["version"],
                attempt["contract_digest"], patch_digest, worker_id, reviewer_id,
                result_status, summary.strip(), now,
            ),
        )

        finding_digests = []
        for item_finding in normalized:
            evidence = {
                "review_id": review_id,
                "attempt_id": attempt_id.strip(),
                "contract_digest": attempt["contract_digest"],
                "patch_digest": patch_digest,
                **item_finding,
            }
            digest = hashlib.sha256(
                json.dumps(
                    evidence, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            finding_digests.append(digest)
            connection.execute(
                """
                INSERT INTO review_findings(
                    finding_id, review_id, severity, category, path,
                    line_start, line_end, title, description, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()), review_id, item_finding["severity"],
                    item_finding["category"], item_finding["path"],
                    item_finding["line_start"], item_finding["line_end"],
                    item_finding["title"], item_finding["description"], now,
                ),
            )

        _append_event(
            connection,
            aggregate_type="Review",
            aggregate_id=review_id,
            event_type="FixtureReviewRecorded",
            payload={
                "work_item_id": attempt["work_item_id"],
                "attempt_id": attempt_id.strip(),
                "verification_id": verification["verification_id"],
                "contract_digest": attempt["contract_digest"],
                "patch_digest": patch_digest,
                "worker_id": worker_id,
                "reviewer_id": reviewer_id,
                "result_status": result_status,
                "trusted": False,
                "finding_count": len(normalized),
                "finding_digests": finding_digests,
            },
            created_at=now,
        )

    return get_review(database_path, review_id=review_id)


def get_review(database_path: str | Path, *, review_id: str) -> dict[str, Any]:
    with session(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM review_runs WHERE review_id = ?",
            (review_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Unknown review: {review_id}")
        findings = connection.execute(
            """
            SELECT severity, category, path, line_start, line_end,
                   title, description, created_at
            FROM review_findings WHERE review_id = ?
            ORDER BY severity, finding_id
            """,
            (review_id,),
        ).fetchall()
    result = dict(row)
    result["findings"] = [dict(finding) for finding in findings]
    return result


def list_reviews(database_path: str | Path, *, work_item_id: str) -> list[dict[str, Any]]:
    if not isinstance(work_item_id, str) or not work_item_id.strip():
        raise ValueError("work_item_id must not be empty")
    with session(database_path) as connection:
        rows = connection.execute(
            """
            SELECT review_id FROM review_runs
            WHERE work_item_id = ?
            ORDER BY created_at, review_id
            """,
            (work_item_id.strip(),),
        ).fetchall()
    return [get_review(database_path, review_id=row["review_id"]) for row in rows]


def review_gate(database_path: str | Path, *, work_item_id: str) -> dict[str, Any]:
    with session(database_path) as connection:
        item = connection.execute(
            "SELECT status, version FROM work_items WHERE work_item_id = ?",
            (work_item_id,),
        ).fetchone()
        if item is None:
            raise ValueError(f"Unknown WorkItem: {work_item_id}")
        trusted = connection.execute(
            """
            SELECT rr.review_id, rr.result_status, rr.work_item_version, rr.patch_digest
            FROM review_runs AS rr
            JOIN verification_runs AS vr
              ON vr.verification_id = rr.verification_id
             AND vr.work_item_id = rr.work_item_id
             AND vr.contract_digest = rr.contract_digest
             AND vr.trusted = 1
             AND vr.result_status = 'Passed'
            JOIN dispatch_attempts AS da
              ON da.attempt_id = rr.attempt_id
             AND da.contract_digest = rr.contract_digest
             AND da.status = 'Succeeded'
            WHERE rr.work_item_id = ? AND rr.trusted = 1
            ORDER BY rr.created_at DESC, rr.review_id DESC
            LIMIT 1
            """,
            (work_item_id,),
        ).fetchone()
    passed = (
        trusted is not None
        and trusted["result_status"] == "Accepted"
        and trusted["work_item_version"] == item["version"]
    )
    return {
        "work_item_id": work_item_id,
        "work_item_status": item["status"],
        "work_item_version": item["version"],
        "trusted_review": dict(trusted) if trusted is not None else None,
        "trusted_review_passed_for_current_version": passed,
        "delivery_eligible": False,
        "delivery_gate": "not_implemented",
        "fixture_reviews_count_as_trusted": False,
    }


class TrustedReadOnlyReviewAdapter:
    """Fail-closed placeholder for an independent reviewer with read-only tools."""

    reviewer_name = "trusted-readonly-reviewer"

    def assert_qualified(self) -> None:
        raise VerificationNotQualified(
            "Trusted independent review is disabled until reviewer isolation, "
            "read-only project access, and protected review evidence are qualified."
        )

    def review(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.assert_qualified()
        raise VerificationNotQualified("unreachable: trusted reviewer is not qualified")


def reviewer_status() -> dict[str, Any]:
    return {
        "fixture_review": "available_untrusted",
        "trusted_readonly_reviewer": "disabled",
        "qualification": "not_qualified",
        "project_files_modified": False,
        "reason": "A read-only isolated reviewer and protected evidence channel have not been qualified.",
    }
