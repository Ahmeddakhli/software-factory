"""Read-only SDD bundle preview bound to an existing Factory WorkItem."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from urllib.parse import quote
from typing import Any, Mapping

from software_factory.db import SCHEMA_VERSION
from software_factory.sdd_contracts import (
    validate_analysis_report,
    validate_decision_log,
    validate_specification,
    validate_task_dag,
    validate_technical_plan,
    validate_verification_evidence,
    validate_workforce_binding,
)


def preview_sdd_bundle(
    database_path: str | Path,
    *,
    specification: Mapping[str, Any],
    technical_plan: Mapping[str, Any],
    task_dag: Mapping[str, Any],
    analysis_report: Mapping[str, Any],
    decision_log: Mapping[str, Any] | None = None,
    verification_evidence: Mapping[str, Any] | None = None,
    workforce_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate linked SDD artifacts and confirm their WorkItem binding read-only."""
    spec = validate_specification(specification)
    plan = validate_technical_plan(technical_plan, specification=spec)
    dag = validate_task_dag(task_dag, specification=spec)
    decisions = (
        validate_decision_log(decision_log, specification=spec)
        if decision_log is not None else None
    )
    analysis = validate_analysis_report(
        analysis_report,
        specification=spec,
        technical_plan=plan,
        task_dag=dag,
        decision_log=decisions,
    )
    evidence = (
        validate_verification_evidence(
            verification_evidence,
            specification=spec,
            technical_plan=plan,
            task_dag=dag,
            analysis_report=analysis,
            decision_log=decisions,
        )
        if verification_evidence is not None else None
    )

    workforce = None
    if workforce_binding is not None:
        workforce_plan_id = workforce_binding.get("workforce_plan_id")
        if not isinstance(workforce_plan_id, str) or not workforce_plan_id.strip():
            raise ValueError("workforce_binding must identify a persisted workforce_plan_id")
        persisted_plan, work_item = _read_workforce_plan(
            database_path,
            plan_id=workforce_plan_id,
            project_id=spec["project_id"],
            work_item_id=spec["work_item_id"],
        )
        validated_binding = validate_workforce_binding(
            workforce_binding,
            specification=spec,
            task_dag=dag,
            workforce_plan=persisted_plan,
        )
        workforce = {
            "plan_id": persisted_plan["plan_id"],
            "plan_digest": persisted_plan["plan_digest"],
            "work_item_version": persisted_plan["work_item_version"],
            "delegation_count": len(persisted_plan["delegations"]),
            "delegations": [
                {
                    "delegation_id": item["delegation_id"],
                    "task_id": item["task_id"],
                    "role_id": item["role_id"],
                    "status": item["status"],
                }
                for item in persisted_plan["delegations"]
            ],
            "bindings": validated_binding["bindings"],
            "execution_enabled": False,
            "dispatch_performed": False,
        }

    if workforce_binding is None:
        work_item = _read_work_item(
            database_path,
            project_id=spec["project_id"],
            work_item_id=spec["work_item_id"],
        )
    return {
        "valid": True,
        "preview_only": True,
        "dispatch_performed": False,
        "execution_performed": False,
        "persistence_performed": False,
        "work_item": work_item,
        "readiness": analysis["readiness"],
        "artifacts": {
            "specification": spec["artifact_id"],
            "technical_plan": plan["artifact_id"],
            "task_dag": dag["artifact_id"],
            "decision_log": decisions["artifact_id"] if decisions else None,
            "analysis_report": analysis["artifact_id"],
            "verification_evidence": evidence["artifact_id"] if evidence else None,
            "workforce_binding": workforce_binding["artifact_id"] if workforce_binding else None,
        },
        "verification": (
            {
                "result": evidence["result"],
                "execution_classification": evidence["execution_classification"],
                "trusted": False,
                "accepted": False,
            }
            if evidence else None
        ),
        "workforce": workforce,
    }


def _read_work_item(
    database_path: str | Path,
    *,
    project_id: str,
    work_item_id: str,
) -> dict[str, Any]:
    raw_path = Path(database_path).expanduser()
    candidate = raw_path if raw_path.is_absolute() else Path.cwd() / raw_path
    if any(component.is_symlink() for component in (candidate, *candidate.parents)):
        raise ValueError("Factory database path must not traverse symbolic links")
    try:
        path = candidate.resolve(strict=True)
    except OSError as error:
        raise ValueError("Factory database does not exist or is inaccessible") from error
    if not path.is_file():
        raise ValueError("Factory database must be a regular file")

    wal_path = Path(str(path) + "-wal")
    shm_path = Path(str(path) + "-shm")
    if wal_path.is_symlink() or shm_path.is_symlink():
        raise ValueError("Factory database WAL sidecars must not be symbolic links")
    if wal_path.exists():
        raise ValueError("read-only preview refuses databases with a WAL sidecar; checkpoint it separately and retry")

    uri = f"file:{quote(str(path), safe='/')}?mode=ro"
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        version_row = connection.execute(
            "SELECT MAX(version) AS version FROM schema_migrations"
        ).fetchone()
        version = int(version_row["version"] or 0)
        if version != SCHEMA_VERSION:
            raise ValueError(
                f"read-only preview requires Factory database schema v{SCHEMA_VERSION}; found v{version}. "
                "Run the normal Factory initialization/migration separately, then retry."
            )
        row = connection.execute(
            """
            SELECT w.work_item_id, w.project_id, w.title, w.status, w.version,
                   p.name AS project_name, p.repository
            FROM work_items AS w
            JOIN projects AS p ON p.project_id = w.project_id
            WHERE w.work_item_id = ?
            """,
            (work_item_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"WorkItem not found in Factory database: {work_item_id}")
        result = dict(row)
        if result["project_id"] != project_id:
            raise ValueError("SDD project_id does not match the WorkItem's registered project")
        return result
    except sqlite3.Error as error:
        raise ValueError("Factory database could not be inspected in read-only mode") from error
    finally:
        if connection is not None:
            connection.close()



def _read_workforce_plan(
    database_path: str | Path,
    *,
    plan_id: str,
    project_id: str,
    work_item_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load immutable Workforce plan/delegation rows and WorkItem in one read-only snapshot."""
    raw_path = Path(database_path).expanduser()
    candidate = raw_path if raw_path.is_absolute() else Path.cwd() / raw_path
    if any(component.is_symlink() for component in (candidate, *candidate.parents)):
        raise ValueError("Factory database path must not traverse symbolic links")
    try:
        path = candidate.resolve(strict=True)
    except OSError as error:
        raise ValueError("Factory database does not exist or is inaccessible") from error
    if not path.is_file():
        raise ValueError("Factory database must be a regular file")
    wal_path = Path(str(path) + "-wal")
    shm_path = Path(str(path) + "-shm")
    if wal_path.is_symlink() or shm_path.is_symlink():
        raise ValueError("Factory database WAL sidecars must not be symbolic links")
    if wal_path.exists():
        raise ValueError("read-only preview refuses databases with a WAL sidecar; checkpoint it separately and retry")

    uri = f"file:{quote(str(path), safe='/')}?mode=ro"
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        version_row = connection.execute(
            "SELECT MAX(version) AS version FROM schema_migrations"
        ).fetchone()
        version = int(version_row["version"] or 0)
        if version != SCHEMA_VERSION:
            raise ValueError(
                f"read-only preview requires Factory database schema v{SCHEMA_VERSION}; found v{version}. "
                "Run the normal Factory initialization/migration separately, then retry."
            )
        plan_row = connection.execute(
            """
            SELECT plan_id, work_item_id, project_id, work_item_version,
                   plan_digest, plan_json
            FROM workforce_plans WHERE plan_id = ?
            """,
            (plan_id,),
        ).fetchone()
        if plan_row is None:
            raise ValueError(f"Workforce plan not found: {plan_id}")
        if plan_row["project_id"] != project_id or plan_row["work_item_id"] != work_item_id:
            raise ValueError("Workforce plan does not belong to the SDD project and WorkItem")
        current = connection.execute(
            """
            SELECT w.project_id, w.version, w.title, w.status,
                   p.name AS project_name, p.repository
            FROM work_items AS w
            JOIN projects AS p ON p.project_id = w.project_id
            WHERE w.work_item_id = ?
            """,
            (work_item_id,),
        ).fetchone()
        if current is None or current["project_id"] != project_id:
            raise ValueError("WorkItem is not registered in the expected project")
        delegations = connection.execute(
            """
            SELECT delegation_id, task_id, role_id, status, task_digest, task_json
            FROM workforce_delegations
            WHERE plan_id = ? ORDER BY created_at, task_id
            """,
            (plan_id,),
        ).fetchall()
        try:
            plan = json.loads(plan_row["plan_json"])
            delegation_values = [
                {
                    "delegation_id": row["delegation_id"],
                    "task_id": row["task_id"],
                    "role_id": row["role_id"],
                    "status": row["status"],
                    "task_digest": row["task_digest"],
                    "task": json.loads(row["task_json"]),
                }
                for row in delegations
            ]
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError("persisted Workforce plan or delegation JSON is invalid") from error
        return (
            {
                "plan_id": plan_row["plan_id"],
                "project_id": plan_row["project_id"],
                "work_item_id": plan_row["work_item_id"],
                "work_item_version": plan_row["work_item_version"],
                "current_work_item_version": current["version"],
                "plan_digest": plan_row["plan_digest"],
                "plan": plan,
                "delegations": delegation_values,
            },
            {
                "work_item_id": work_item_id,
                "project_id": current["project_id"],
                "title": current["title"],
                "status": current["status"],
                "version": current["version"],
                "project_name": current["project_name"],
                "repository": current["repository"],
            },
        )
    except sqlite3.Error as error:
        raise ValueError("Factory Workforce plan could not be inspected in read-only mode") from error
    finally:
        if connection is not None:
            connection.close()
