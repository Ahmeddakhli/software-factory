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


def test_concurrent_project_and_work_item_writes_remain_consistent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    start = Barrier(2)

    def create_project_and_work(project_id):
        start.wait(timeout=5)
        _register(database, project_id)
        return _create_work(database, project_id, f"{project_id} task")

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(create_project_and_work, "alpha"),
            executor.submit(create_project_and_work, "beta"),
        ]
        items = [future.result(timeout=10) for future in futures]

    assert {item["project_id"] for item in items} == {"alpha", "beta"}
    assert len(service.list_projects(database)) == 2
    assert len(service.list_work_items(database)) == 2

    with session(database) as connection:
        event_types = [
            row["event_type"]
            for row in connection.execute(
                "SELECT event_type FROM events ORDER BY created_at, event_id"
            ).fetchall()
        ]

    assert event_types.count("ProjectRegistered") == 2
    assert event_types.count("WorkItemCreated") == 2


def test_committed_intake_survives_process_termination(tmp_path):
    import subprocess
    import sys

    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    script = """
import os
import sys
from software_factory import service

service.register_project(
    sys.argv[1],
    project_id="durable",
    name="Durable project",
    repository="owner/durable",
)
os._exit(23)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(database)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 23
    projects = service.list_projects(database)
    assert [project["project_id"] for project in projects] == ["durable"]


def test_intake_waits_for_a_short_lived_sqlite_writer_lock(tmp_path):
    import subprocess
    import sys
    import time

    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    lock_holder = connect(database)
    lock_holder.execute("BEGIN IMMEDIATE")
    script = """
import sys
from software_factory import service

service.register_project(
    sys.argv[1],
    project_id="after-lock",
    name="After lock",
    repository="owner/after-lock",
)
"""
    try:
        writer = subprocess.Popen(
            [sys.executable, "-c", script, str(database)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.25)
        lock_holder.commit()
        stdout, stderr = writer.communicate(timeout=10)
        assert writer.returncode == 0, f"stdout={stdout}\nstderr={stderr}"
    finally:
        lock_holder.close()

    assert [project["project_id"] for project in service.list_projects(database)] == [
        "after-lock"
    ]
