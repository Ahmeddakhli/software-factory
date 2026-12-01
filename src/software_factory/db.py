"""SQLite persistence for the Factory control plane."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 1

_MIGRATIONS = {
    1: """
    CREATE TABLE projects (
        project_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        repository TEXT NOT NULL,
        created_at TEXT NOT NULL
    );

    CREATE TABLE work_items (
        work_item_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(project_id),
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        acceptance_criteria_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Created' CHECK (status = 'Created'),
        created_at TEXT NOT NULL
    );

    CREATE INDEX idx_work_items_project_created
        ON work_items(project_id, created_at);

    CREATE TABLE events (
        event_id TEXT PRIMARY KEY,
        aggregate_type TEXT NOT NULL,
        aggregate_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );

    CREATE INDEX idx_events_aggregate
        ON events(aggregate_type, aggregate_id, created_at);

    CREATE TRIGGER events_no_update
    BEFORE UPDATE ON events
    BEGIN
        SELECT RAISE(ABORT, 'events are append-only');
    END;

    CREATE TRIGGER events_no_delete
    BEFORE DELETE ON events
    BEGIN
        SELECT RAISE(ABORT, 'events are append-only');
    END;
    """,
}


def connect(database_path: str | Path) -> sqlite3.Connection:
    """Open the Factory database and apply any pending schema migrations."""
    path = Path(database_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(path, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA journal_mode = WAL")
    try:
        _ensure_schema(connection)
    except Exception:
        connection.close()
        raise
    return connection


@contextmanager
def session(database_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Provide a transaction-scoped connection and always close it."""
    connection = connect(database_path)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _ensure_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    row = connection.execute(
        "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations"
    ).fetchone()
    current_version = int(row["version"])

    if current_version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema version {current_version} is newer than "
            f"supported version {SCHEMA_VERSION}"
        )

    for version, migration_sql in sorted(_MIGRATIONS.items()):
        if version <= current_version:
            continue

        # executescript commits any pending implicit transaction first, so the
        # explicit transaction is part of the script and covers DDL + version.
        script = f"""
        BEGIN IMMEDIATE;
        {migration_sql}
        INSERT INTO schema_migrations(version, applied_at)
        VALUES ({version}, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
        COMMIT;
        """
        try:
            connection.executescript(script)
        except Exception:
            connection.rollback()
            raise
