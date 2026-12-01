"""Verification evidence intake with an explicit untrusted-fixture boundary."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from software_factory.db import session
from software_factory.dispatch_store import get_dispatch_attempt
from software_factory.service import _append_event, _now


class VerificationNotQualified(RuntimeError):
    """Raised when trusted verification cannot be performed safely."""


def record_fixture_verification(
    database_path: str | Path,
    *,
    attempt_id: str,
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Persist deterministic fixture results; they are never marked trusted."""
    if not isinstance(attempt_id, str) or not attempt_id.strip():
        raise ValueError("attempt_id must not be empty")
    if not isinstance(results, list) or not results:
        raise ValueError("results must be a non-empty list")

    attempt = get_dispatch_attempt(database_path, attempt_id=attempt_id)
    if attempt["status"] != "Succeeded":
        raise ValueError("verification requires a Succeeded dispatch attempt")

    with session(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        current_attempt = connection.execute(
            "SELECT work_item_id, status, contract_digest FROM dispatch_attempts WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        if current_attempt is None:
            raise ValueError(f"Unknown dispatch attempt: {attempt_id}")
        if current_attempt["status"] != "Succeeded":
            raise ValueError("verification requires a Succeeded dispatch attempt")
        if (
            current_attempt["work_item_id"] != attempt["work_item_id"]
            or current_attempt["contract_digest"] != attempt["contract_digest"]
        ):
            raise ValueError("dispatch attempt changed while verification was being prepared")
        work_item = connection.execute(
            """
            SELECT work_item_id, project_id, acceptance_criteria_json, status, version
            FROM work_items WHERE work_item_id = ?
            """,
            (attempt["work_item_id"],),
        ).fetchone()
        if work_item is None:
            raise ValueError(f"Unknown WorkItem: {attempt['work_item_id']}")
        if work_item["status"] != "Verifying":
            raise ValueError(
                f"WorkItem must be Verifying before verification; current status is {work_item['status']}"
            )
        criteria = json.loads(work_item["acceptance_criteria_json"])
        if len(results) != len(criteria):
            raise ValueError("exactly one result is required for every acceptance criterion")

        normalized: list[dict[str, Any]] = []
        seen: set[int] = set()
        for result in results:
            if not isinstance(result, dict):
                raise ValueError("each verification result must be an object")
            if set(result) != {"criterion_index", "status", "summary"}:
                raise ValueError("each result must contain only criterion_index, status, and summary")
            index = result["criterion_index"]
            if type(index) is not int or not 0 <= index < len(criteria):
                raise ValueError("criterion_index is outside the acceptance criteria range")
            if index in seen:
                raise ValueError(f"duplicate criterion_index: {index}")
            seen.add(index)
            status = result["status"]
            if not isinstance(status, str) or status not in {"Passed", "Failed", "NotRun"}:
                raise ValueError("check status must be Passed, Failed, or NotRun")
            summary = result["summary"]
            if not isinstance(summary, str) or not summary.strip() or len(summary.strip()) > 1024:
                raise ValueError("summary must be a non-empty string of at most 1024 characters")
            normalized.append({
                "criterion_index": index,
                "criterion_text": criteria[index],
                "status": status,
                "evidence_type": "fixture",
                "evidence_summary": summary.strip(),
            })

        normalized.sort(key=lambda item: item["criterion_index"])
        statuses = {item["status"] for item in normalized}
        overall = "Failed" if "Failed" in statuses else (
            "Incomplete" if "NotRun" in statuses else "Passed"
        )
        now = _now()
        verification_id = str(uuid.uuid4())
        connection.execute(
            """
            INSERT INTO verification_runs(
                verification_id, work_item_id, attempt_id, work_item_version,
                contract_digest, verifier_kind, trusted, result_status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'fixture', 0, ?, ?)
            """,
            (
                verification_id, work_item["work_item_id"], attempt_id,
                work_item["version"], attempt["contract_digest"], overall, now,
            ),
        )

        evidence_digests = []
        for item in normalized:
            evidence_material = {
                "verification_id": verification_id,
                "attempt_id": attempt_id,
                "contract_digest": attempt["contract_digest"],
                **item,
            }
            digest = hashlib.sha256(
                json.dumps(
                    evidence_material, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            evidence_digests.append(digest)
            connection.execute(
                """
                INSERT INTO verification_checks(
                    check_id, verification_id, criterion_index, criterion_text,
                    status, evidence_type, evidence_summary, evidence_digest, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()), verification_id, item["criterion_index"],
                    item["criterion_text"], item["status"], item["evidence_type"],
                    item["evidence_summary"], digest, now,
                ),
            )

        _append_event(
            connection,
            aggregate_type="Verification",
            aggregate_id=verification_id,
            event_type="FixtureVerificationRecorded",
            payload={
                "work_item_id": work_item["work_item_id"],
                "attempt_id": attempt_id,
                "contract_digest": attempt["contract_digest"],
                "result_status": overall,
                "trusted": False,
                "check_count": len(normalized),
                "evidence_digests": evidence_digests,
            },
            created_at=now,
        )

    return get_verification(database_path, verification_id=verification_id)


def get_verification(
    database_path: str | Path,
    *,
    verification_id: str,
) -> dict[str, Any]:
    with session(database_path) as connection:
        run = connection.execute(
            "SELECT * FROM verification_runs WHERE verification_id = ?",
            (verification_id,),
        ).fetchone()
        if run is None:
            raise ValueError(f"Unknown verification: {verification_id}")
        checks = connection.execute(
            """
            SELECT criterion_index, criterion_text, status, evidence_type,
                   evidence_summary, evidence_digest, created_at
            FROM verification_checks
            WHERE verification_id = ?
            ORDER BY criterion_index
            """,
            (verification_id,),
        ).fetchall()
    result = dict(run)
    result["checks"] = [dict(row) for row in checks]
    return result


def list_verifications(
    database_path: str | Path,
    *,
    work_item_id: str,
) -> list[dict[str, Any]]:
    if not isinstance(work_item_id, str) or not work_item_id.strip():
        raise ValueError("work_item_id must not be empty")
    with session(database_path) as connection:
        rows = connection.execute(
            """
            SELECT verification_id FROM verification_runs
            WHERE work_item_id = ?
            ORDER BY created_at, verification_id
            """,
            (work_item_id.strip(),),
        ).fetchall()
    return [
        get_verification(database_path, verification_id=row["verification_id"])
        for row in rows
    ]


def verification_gate(database_path: str | Path, *, work_item_id: str) -> dict[str, Any]:
    """Return whether a trusted, passing verification exists for the current item version."""
    with session(database_path) as connection:
        item = connection.execute(
            "SELECT status, version FROM work_items WHERE work_item_id = ?",
            (work_item_id,),
        ).fetchone()
        if item is None:
            raise ValueError(f"Unknown WorkItem: {work_item_id}")
        trusted = connection.execute(
            """
            SELECT vr.verification_id, vr.contract_digest, vr.result_status,
                   vr.work_item_version, vr.attempt_id
            FROM verification_runs AS vr
            JOIN dispatch_attempts AS da
              ON da.attempt_id = vr.attempt_id
             AND da.contract_digest = vr.contract_digest
             AND da.status = 'Succeeded'
            WHERE vr.work_item_id = ? AND vr.trusted = 1
            ORDER BY vr.created_at DESC, vr.verification_id DESC
            LIMIT 1
            """,
            (work_item_id,),
        ).fetchone()
        latest_transition = connection.execute(
            """
            SELECT payload_json FROM events
            WHERE aggregate_type = 'WorkItem' AND aggregate_id = ?
              AND event_type = 'WorkItemStatusChanged'
            ORDER BY created_at DESC, event_id DESC
            LIMIT 1
            """,
            (work_item_id,),
        ).fetchone()

    phase_version_matches = (
        trusted is not None
        and (
            (
                item["status"] == "Verifying"
                and trusted["work_item_version"] == item["version"]
            )
            or (
                item["status"] == "InReview"
                and latest_transition is not None
                and json.loads(latest_transition["payload_json"]).get("from_status") == "Verifying"
                and json.loads(latest_transition["payload_json"]).get("to_status") == "InReview"
                and json.loads(latest_transition["payload_json"]).get("previous_version") == trusted["work_item_version"]
                and json.loads(latest_transition["payload_json"]).get("version") == item["version"]
            )
        )
    )
    passed = trusted is not None and trusted["result_status"] == "Passed" and phase_version_matches
    ready_for_review = passed and item["status"] == "InReview"
    return {
        "work_item_id": work_item_id,
        "work_item_status": item["status"],
        "work_item_version": item["version"],
        "trusted_verification": dict(trusted) if trusted is not None else None,
        "trusted_passed_for_current_phase": passed,
        "ready_for_independent_review": ready_for_review,
        "delivery_eligible": False,
        "delivery_gate": "not_implemented",
        "fixture_results_count_as_trusted": False,
    }


class TrustedVerificationAdapter:
    """Fail-closed placeholder; a trusted verifier is not yet qualified."""

    verifier_name = "trusted-local"

    def assert_qualified(self) -> None:
        raise VerificationNotQualified(
            "Trusted verification is disabled until a qualified isolated verifier "
            "and protected evidence channel are integrated."
        )

    def verify(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.assert_qualified()
        raise VerificationNotQualified("unreachable: trusted verifier is not qualified")


def verifier_status() -> dict[str, Any]:
    return {
        "fixture_evidence": "available_untrusted",
        "trusted_verifier": "disabled",
        "qualification": "not_qualified",
        "project_code_executed": False,
        "reason": "A protected verifier runtime and evidence channel have not been qualified.",
    }
