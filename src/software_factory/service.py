"""Application services for project and WorkItem intake."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from software_factory.db import session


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
                acceptance_criteria_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'Created', ?)
            """,
            (work_item_id, project_id, title, description, criteria_json, created_at),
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
                       acceptance_criteria_json, status, created_at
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
                       acceptance_criteria_json, status, created_at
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
