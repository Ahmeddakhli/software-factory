from __future__ import annotations

import sqlite3

import pytest

from software_factory.db import connect
from software_factory.principal_assertion_replay import (
    PrincipalAssertionReplayError,
    consume_principal_assertion,
)


def _verified():
    return {
        "assertion_id": "assertion-unique-001",
        "issuer": "https://identity.example",
        "subject_id": "reviewer-1",
        "audience": "software-factory",
        "session_binding_digest": "a" * 64,
        "claims_digest": "b" * 64,
    }


def test_assertion_consumption_is_unique_and_append_only(tmp_path):
    database = tmp_path / "factory.sqlite3"
    with connect(database) as connection:
        connection.execute("BEGIN IMMEDIATE")
        consume_principal_assertion(
            connection, _verified(),
            operation_kind="sdd.approval.decide",
            operation_id="approval-1:1",
            consumed_at="2026-12-03T00:00:00+00:00",
        )

    with connect(database) as connection:
        with pytest.raises(PrincipalAssertionReplayError, match="already been consumed"):
            connection.execute("BEGIN IMMEDIATE")
            consume_principal_assertion(
                connection, _verified(),
                operation_kind="sdd.approval.decide",
                operation_id="approval-2:1",
                consumed_at="2026-12-03T00:01:00+00:00",
            )

    with connect(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE principal_assertion_consumptions SET operation_id='tampered' WHERE assertion_id=?",
                ("assertion-unique-001",),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "DELETE FROM principal_assertion_consumptions WHERE assertion_id=?",
                ("assertion-unique-001",),
            )


def test_assertion_consumption_rolls_back_with_protected_operation(tmp_path):
    database = tmp_path / "factory.sqlite3"
    with pytest.raises(RuntimeError, match="simulated protected operation failure"):
        with connect(database) as connection:
            connection.execute("BEGIN IMMEDIATE")
            consume_principal_assertion(
                connection, _verified(),
                operation_kind="sdd.revision.register",
                operation_id="revision-operation-digest",
                consumed_at="2026-12-03T00:00:00+00:00",
            )
            raise RuntimeError("simulated protected operation failure")

    with connect(database) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM principal_assertion_consumptions"
        ).fetchone()[0]
        assert count == 0
        connection.execute("BEGIN IMMEDIATE")
        consume_principal_assertion(
            connection, _verified(),
            operation_kind="sdd.revision.register",
            operation_id="revision-operation-digest",
            consumed_at="2026-12-03T00:02:00+00:00",
        )
    with connect(database) as connection:
        row = connection.execute(
            "SELECT operation_kind, operation_id FROM principal_assertion_consumptions"
        ).fetchone()
        assert tuple(row) == ("sdd.revision.register", "revision-operation-digest")
