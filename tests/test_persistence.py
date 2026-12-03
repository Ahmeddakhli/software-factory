import sqlite3

import pytest

from software_factory import db, service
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
        assert [row["version"] for row in versions] == list(range(1, SCHEMA_VERSION + 1))
    finally:
        connection.close()

    # Reopening an initialized database must not reapply or duplicate migrations.
    connection = connect(database)
    try:
        versions = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [row["version"] for row in versions] == list(range(1, SCHEMA_VERSION + 1))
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



def test_work_item_transition_updates_state_version_and_event_atomically(tmp_path):
    import json

    database = tmp_path / "factory.sqlite3"
    _register(database)
    item = _create_work(database, "alpha", "Stateful task")

    result = service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="Clarifying",
        expected_version=0,
        reason="Need product details",
    )

    assert result["from_status"] == "Created"
    assert result["status"] == "Clarifying"
    assert result["version"] == 1

    listed = service.list_work_items(database, project_id="alpha")[0]
    assert listed["status"] == "Clarifying"
    assert listed["version"] == 1
    assert listed["updated_at"] == result["updated_at"]

    with session(database) as connection:
        event = connection.execute(
            """
            SELECT payload_json FROM events
            WHERE aggregate_id = ? AND event_type = 'WorkItemStatusChanged'
            """,
            (item["work_item_id"],),
        ).fetchone()

    payload = json.loads(event["payload_json"])
    assert payload["from_status"] == "Created"
    assert payload["to_status"] == "Clarifying"
    assert payload["previous_version"] == 0
    assert payload["version"] == 1
    assert payload["reason"] == "Need product details"


def test_invalid_work_item_transition_is_rejected_without_mutation(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _register(database)
    item = _create_work(database, "alpha", "Invalid transition")

    with pytest.raises(ValueError, match="Invalid WorkItem transition"):
        service.transition_work_item(
            database,
            work_item_id=item["work_item_id"],
            target_status="Completed",
            expected_version=0,
        )

    current = service.list_work_items(database, project_id="alpha")[0]
    assert current["status"] == "Created"
    assert current["version"] == 0


def test_stale_work_item_version_is_rejected(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _register(database)
    item = _create_work(database, "alpha", "Concurrent transition")
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="Clarifying",
        expected_version=0,
    )

    with pytest.raises(ValueError, match="version conflict"):
        service.transition_work_item(
            database,
            work_item_id=item["work_item_id"],
            target_status="Specified",
            expected_version=0,
        )

    current = service.list_work_items(database, project_id="alpha")[0]
    assert current["status"] == "Clarifying"
    assert current["version"] == 1


def test_completed_work_item_is_terminal(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _register(database)
    item = _create_work(database, "alpha", "Complete the lifecycle")
    work_item_id = item["work_item_id"]

    for version, target in enumerate(
        ["Clarifying", "Specified", "Planned", "Ready", "InProgress", "Verifying", "InReview", "Completed"]
    ):
        service.transition_work_item(
            database,
            work_item_id=work_item_id,
            target_status=target,
            expected_version=version,
        )

    with pytest.raises(ValueError, match="Invalid WorkItem transition"):
        service.transition_work_item(
            database,
            work_item_id=work_item_id,
            target_status="InProgress",
            expected_version=8,
        )


def test_work_item_transition_and_event_roll_back_together(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    _register(database)
    item = _create_work(database, "alpha", "Atomic transition")

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated transition event failure")

    monkeypatch.setattr(service, "_append_event", fail_event)
    with pytest.raises(RuntimeError, match="simulated transition event failure"):
        service.transition_work_item(
            database,
            work_item_id=item["work_item_id"],
            target_status="Clarifying",
            expected_version=0,
        )

    current = service.list_work_items(database, project_id="alpha")[0]
    assert current["status"] == "Created"
    assert current["version"] == 0


def test_schema_v1_work_items_are_preserved_by_all_migrations(tmp_path):
    database = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );
        INSERT INTO schema_migrations(version, applied_at) VALUES (1, 'legacy');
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
        INSERT INTO projects VALUES ('legacy', 'Legacy', 'owner/legacy', '2026-01-01');
        INSERT INTO work_items VALUES (
            'legacy-item', 'legacy', 'Existing task', 'Preserve me',
            '["criterion"]', 'Created', '2026-01-01'
        );
        """
    )
    connection.commit()
    connection.close()

    migrated = connect(database)
    try:
        row = migrated.execute(
            "SELECT status, version, created_at, updated_at FROM work_items WHERE work_item_id = ?",
            ("legacy-item",),
        ).fetchone()
        versions = migrated.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert dict(row) == {
            "status": "Created",
            "version": 0,
            "created_at": "2026-01-01",
            "updated_at": "2026-01-01",
        }
        assert [item["version"] for item in versions] == list(range(1, SCHEMA_VERSION + 1))
    finally:
        migrated.close()



def test_blocked_work_item_can_resume_at_an_explicit_workflow_state(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _register(database)
    item = _create_work(database, "alpha", "Resume blocked task")

    blocked = service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="Blocked",
        expected_version=0,
        reason="Waiting for project input",
    )
    resumed = service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="Clarifying",
        expected_version=blocked["version"],
    )

    assert blocked["status"] == "Blocked"
    assert resumed["from_status"] == "Blocked"
    assert resumed["status"] == "Clarifying"
    assert resumed["version"] == 2


def test_concurrent_work_item_transitions_allow_only_one_version_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    database = tmp_path / "factory.sqlite3"
    _register(database)
    item = _create_work(database, "alpha", "Concurrent state change")
    start = Barrier(2)

    def transition(target):
        start.wait(timeout=5)
        try:
            return service.transition_work_item(
                database,
                work_item_id=item["work_item_id"],
                target_status=target,
                expected_version=0,
            )
        except ValueError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(transition, ["Clarifying", "Blocked"]))

    successes = [result for result in results if isinstance(result, dict)]
    failures = [result for result in results if isinstance(result, ValueError)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert "version conflict" in str(failures[0]).lower()

    current = service.list_work_items(database, project_id="alpha")[0]
    assert current["version"] == 1
    assert current["status"] in {"Clarifying", "Blocked"}



def test_interrupted_migration_rolls_back_ddl_and_schema_version(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    original_migration = db._MIGRATIONS.pop(17)
    original_migration_18 = db._MIGRATIONS.pop(18)
    original_migration_19 = db._MIGRATIONS.pop(19)
    original_version = db.SCHEMA_VERSION
    monkeypatch.setattr(db, "SCHEMA_VERSION", 16)
    try:
        initialized = connect(database)
        initialized.close()
    finally:
        db._MIGRATIONS[17] = original_migration
        db._MIGRATIONS[18] = original_migration_18
        db._MIGRATIONS[19] = original_migration_19
        monkeypatch.setattr(db, "SCHEMA_VERSION", original_version)

    monkeypatch.setitem(
        db._MIGRATIONS,
        17,
        """
        CREATE TABLE migration_probe (probe_id TEXT PRIMARY KEY);
        INSERT INTO table_that_does_not_exist VALUES ('interrupt');
        """,
    )

    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        connect(database)

    check = sqlite3.connect(database)
    try:
        assert check.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'migration_probe'"
        ).fetchone() is None
        assert check.execute(
            "SELECT MAX(version) FROM schema_migrations"
        ).fetchone()[0] == 16
    finally:
        check.close()

    monkeypatch.setitem(db._MIGRATIONS, 17, original_migration)
    recovered = connect(database)
    try:
        assert recovered.execute(
            "SELECT MAX(version) FROM schema_migrations"
        ).fetchone()[0] == db.SCHEMA_VERSION
        assert recovered.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = 'sdd_revision_approval_reviewer_binding_validate'"
        ).fetchone() is not None
        assert recovered.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'principal_assertion_consumptions'"
        ).fetchone() is not None
    finally:
        recovered.close()


def test_schema_v12_preserves_existing_operation_approvals(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    original_migration_12 = db._MIGRATIONS.pop(12)
    original_migration_13 = db._MIGRATIONS.pop(13)
    original_migration_14 = db._MIGRATIONS.pop(14)
    original_migration_15 = db._MIGRATIONS.pop(15)
    original_migration_16 = db._MIGRATIONS.pop(16)
    original_migration_17 = db._MIGRATIONS.pop(17)
    original_migration_18 = db._MIGRATIONS.pop(18)
    original_migration_19 = db._MIGRATIONS.pop(19)
    original_approval_migration = db._MIGRATIONS[3]
    original_version = db.SCHEMA_VERSION
    monkeypatch.setitem(
        db._MIGRATIONS, 3,
        original_approval_migration.replace("            'sdd.artifact.approve'\\n", ""),
    )
    monkeypatch.setattr(db, "SCHEMA_VERSION", 11)
    try:
        service.initialize(database)
        service.register_project(
            database, project_id="legacy", name="Legacy", repository="owner/legacy"
        )
        item = service.create_work_item(
            database, project_id="legacy", title="Existing approval",
            description="Must survive migration.", acceptance_criteria=["Preserved"],
        )
        approval = service.request_approval(
            database, work_item_id=item["work_item_id"],
            action="worker.execute", subject_digest="a" * 64,
            scope={
                "project_id": "legacy", "work_item_id": item["work_item_id"],
                "operation": "existing-attempt",
            },
        )
    finally:
        db._MIGRATIONS[12] = original_migration_12
        db._MIGRATIONS[13] = original_migration_13
        db._MIGRATIONS[14] = original_migration_14
        db._MIGRATIONS[15] = original_migration_15
        db._MIGRATIONS[16] = original_migration_16
        db._MIGRATIONS[17] = original_migration_17
        db._MIGRATIONS[18] = original_migration_18
        db._MIGRATIONS[19] = original_migration_19
        db._MIGRATIONS[3] = original_approval_migration
        monkeypatch.setattr(db, "SCHEMA_VERSION", original_version)

    with connect(database) as migrated:
        row = migrated.execute(
            "SELECT action, subject_digest, status FROM approvals WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
        assert tuple(row) == ("worker.execute", "a" * 64, "Pending")
        assert migrated.execute(
            "SELECT MAX(version) FROM schema_migrations"
        ).fetchone()[0] == SCHEMA_VERSION
        assert migrated.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sdd_revision_evidence_bindings'"
        ).fetchone() is not None


def test_sqlite_writer_lock_times_out_after_busy_timeout(tmp_path):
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

print("writer-ready", flush=True)
service.register_project(
    sys.argv[1],
    project_id="must-time-out",
    name="Must time out",
    repository="owner/must-time-out",
)
"""
    writer = subprocess.Popen(
        [sys.executable, "-c", script, str(database)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert writer.stdout is not None
        assert writer.stdout.readline().strip() == "writer-ready"
        time.sleep(5.25)
        lock_holder.rollback()
        stdout, stderr = writer.communicate(timeout=5)
    finally:
        lock_holder.close()
        if writer.poll() is None:
            writer.kill()
            writer.communicate()

    assert writer.returncode != 0, f"unexpected success: {stdout}"
    assert "database is locked" in stderr.lower()
    assert service.list_projects(database) == []
