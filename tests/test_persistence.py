import sqlite3

import pytest

from software_factory import service
from software_factory.db import SCHEMA_VERSION, connect, session


def _register(database, project_id="alpha"):
    return service.register_project(
        database,
        project_id=project_id,
        name=f"Project {project_id}",
        repository=f"owner/{project_id}",
    )


def _create_work(database, project_id, title):
    return service.create_work_item(
        database,
        project_id=project_id,
        title=title,
        description="Test work item",
        acceptance_criteria=["The behavior is verified"],
    )


def test_project_creation_and_event_are_atomic(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated event write failure")

    monkeypatch.setattr(service, "_append_event", fail_event)

    with pytest.raises(RuntimeError, match="simulated event write failure"):
        _register(database)

    assert service.list_projects(database) == []


def test_work_item_creation_and_event_are_atomic(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    _register(database)

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated event write failure")

    monkeypatch.setattr(service, "_append_event", fail_event)

    with pytest.raises(RuntimeError, match="simulated event write failure"):
        _create_work(database, "alpha", "Should roll back")

    assert service.list_work_items(database, project_id="alpha") == []


def test_event_records_reject_update_and_delete(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _register(database)

    with session(database) as connection:
        event = connection.execute(
            "SELECT event_id FROM events WHERE event_type = 'ProjectRegistered'"
        ).fetchone()
        event_id = event["event_id"]

        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE events SET event_type = 'Tampered' WHERE event_id = ?",
                (event_id,),
            )

        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM events WHERE event_id = ?", (event_id,))


def test_work_items_are_filtered_by_project(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _register(database, "alpha")
    _register(database, "beta")
    alpha_item = _create_work(database, "alpha", "Alpha task")
    beta_item = _create_work(database, "beta", "Beta task")

    alpha_items = service.list_work_items(database, project_id="alpha")
    beta_items = service.list_work_items(database, project_id="beta")

    assert [item["work_item_id"] for item in alpha_items] == [alpha_item["work_item_id"]]
    assert [item["work_item_id"] for item in beta_items] == [beta_item["work_item_id"]]


def test_duplicate_project_registration_is_rejected(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _register(database)

    with pytest.raises(ValueError, match="Project already exists"):
        _register(database)

    assert len(service.list_projects(database)) == 1


def test_fresh_database_applies_schema_migration_once(tmp_path):
    database = tmp_path / "factory.sqlite3"

    connection = connect(database)
    try:
        versions = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [row["version"] for row in versions] == [SCHEMA_VERSION]
    finally:
        connection.close()

    # Reopening an initialized database must not reapply or duplicate migration 1.
    connection = connect(database)
    try:
        versions = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [row["version"] for row in versions] == [SCHEMA_VERSION]
    finally:
        connection.close()


def test_database_rejects_a_newer_unsupported_schema(tmp_path):
    database = tmp_path / "factory.sqlite3"
    connection = connect(database)
    connection.execute(
        "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
        (SCHEMA_VERSION + 1, "future"),
    )
    connection.commit()
    connection.close()

    with pytest.raises(RuntimeError, match="newer than supported"):
        connect(database)
