import pytest

from software_factory import service


def _setup(database):
    service.initialize(database)
    service.register_project(
        database,
        project_id="transitx",
        name="TransitX",
        repository="Ahmeddakhli/TransitX",
    )
    return service.create_work_item(
        database,
        project_id="transitx",
        title="Approval target",
        description="Test a digest-bound approval",
        acceptance_criteria=["The exact operation is bound"],
    )


def _scope(item):
    return {"project_id": "transitx", "work_item_id": item["work_item_id"], "operation": "worker-attempt-1"}


def _request(database, item, digest=None):
    return service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest=digest or "a" * 64,
        scope=_scope(item),
        ttl_seconds=600,
    )


def test_approval_requires_exact_project_work_item_scope_and_sha256(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)

    with pytest.raises(ValueError, match="SHA-256"):
        service.request_approval(
            database,
            work_item_id=item["work_item_id"],
            action="worker.execute",
            subject_digest="not-a-digest",
            scope=_scope(item),
        )

    scope = _scope(item)
    scope["project_id"] = "another-project"
    with pytest.raises(ValueError, match="project_id must match"):
        service.request_approval(
            database,
            work_item_id=item["work_item_id"],
            action="worker.execute",
            subject_digest="a" * 64,
            scope=scope,
        )


def test_approval_rejects_wildcards_and_secret_scope_fields(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)

    wildcard_scope = _scope(item)
    wildcard_scope["branch"] = "*"
    with pytest.raises(ValueError, match="wildcard"):
        service.request_approval(
            database,
            work_item_id=item["work_item_id"],
            action="worker.execute",
            subject_digest="a" * 64,
            scope=wildcard_scope,
        )

    secret_scope = _scope(item)
    secret_scope["api_key"] = "do-not-store"
    with pytest.raises(ValueError, match="secret-related"):
        service.request_approval(
            database,
            work_item_id=item["work_item_id"],
            action="worker.execute",
            subject_digest="a" * 64,
            scope=secret_scope,
        )


def test_approval_request_approve_and_single_consume(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    approval = _request(database, item)

    assert approval["status"] == "Pending"
    approved = service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    assert approved == {
        "approval_id": approval["approval_id"],
        "status": "Approved",
        "version": 1,
    }

    consumed = service.consume_approval(
        database,
        approval_id=approval["approval_id"],
        action="worker.execute",
        subject_digest="a" * 64,
        scope=_scope(item),
    )
    assert consumed["consumed"] is True
    assert consumed["status"] == "Consumed"
    assert consumed["version"] == 2

    with pytest.raises(ValueError, match="not consumable"):
        service.consume_approval(
            database,
            approval_id=approval["approval_id"],
            action="worker.execute",
            subject_digest="a" * 64,
            scope=_scope(item),
        )


def test_approval_cannot_be_reused_for_another_digest_action_or_scope(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    approval = _request(database, item)
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )

    with pytest.raises(ValueError, match="digest mismatch"):
        service.consume_approval(
            database,
            approval_id=approval["approval_id"],
            action="worker.execute",
            subject_digest="b" * 64,
            scope=_scope(item),
        )

    with pytest.raises(ValueError, match="action mismatch"):
        service.consume_approval(
            database,
            approval_id=approval["approval_id"],
            action="git.merge",
            subject_digest="a" * 64,
            scope=_scope(item),
        )

    changed_scope = _scope(item)
    changed_scope["operation"] = "worker-attempt-2"
    with pytest.raises(ValueError, match="scope mismatch"):
        service.consume_approval(
            database,
            approval_id=approval["approval_id"],
            action="worker.execute",
            subject_digest="a" * 64,
            scope=changed_scope,
        )

    assert service.list_approvals(database, work_item_id=item["work_item_id"])[0]["status"] == "Approved"


def test_denied_approval_cannot_be_consumed(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    approval = _request(database, item)
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Denied",
        expected_version=0,
    )

    with pytest.raises(ValueError, match="Denied"):
        service.consume_approval(
            database,
            approval_id=approval["approval_id"],
            action="worker.execute",
            subject_digest="a" * 64,
            scope=_scope(item),
        )


def test_expired_pending_approval_cannot_be_approved(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    monkeypatch.setattr(service, "_now", lambda: "2026-01-01T00:00:00+00:00")
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest="a" * 64,
        scope=_scope(item),
        ttl_seconds=60,
    )

    monkeypatch.setattr(service, "_now", lambda: "2026-01-01T00:02:00+00:00")
    result = service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    assert result["status"] == "Expired"
    assert result["version"] == 1


def test_expired_approved_approval_cannot_be_consumed(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    monkeypatch.setattr(service, "_now", lambda: "2026-01-01T00:00:00+00:00")
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest="a" * 64,
        scope=_scope(item),
        ttl_seconds=60,
    )
    monkeypatch.setattr(service, "_now", lambda: "2026-01-01T00:00:10+00:00")
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )

    monkeypatch.setattr(service, "_now", lambda: "2026-01-01T00:02:00+00:00")
    result = service.consume_approval(
        database,
        approval_id=approval["approval_id"],
        action="worker.execute",
        subject_digest="a" * 64,
        scope=_scope(item),
    )
    assert result["status"] == "Expired"
    assert result["consumed"] is False


def test_approval_state_change_and_event_are_atomic(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    approval = _request(database, item)

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated approval event failure")

    monkeypatch.setattr(service, "_append_event", fail_event)
    with pytest.raises(RuntimeError, match="simulated approval event failure"):
        service.decide_approval(
            database,
            approval_id=approval["approval_id"],
            decision="Approved",
            expected_version=0,
        )

    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["status"] == "Pending"
    assert record["version"] == 0


def test_concurrent_approval_consumption_is_one_time(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    approval = _request(database, item)
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    start = Barrier(2)

    def consume():
        start.wait(timeout=5)
        try:
            return service.consume_approval(
                database,
                approval_id=approval["approval_id"],
                action="worker.execute",
                subject_digest="a" * 64,
                scope=_scope(item),
            )
        except ValueError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: consume(), range(2)))

    successes = [result for result in results if isinstance(result, dict) and result["consumed"]]
    failures = [result for result in results if isinstance(result, ValueError)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert "Consumed" in str(failures[0])



def test_approved_request_can_be_revoked_before_consumption(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    approval = _request(database, item)
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )

    revoked = service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Revoked",
        expected_version=1,
    )
    assert revoked["status"] == "Revoked"
    assert revoked["version"] == 2

    with pytest.raises(ValueError, match="Revoked"):
        service.consume_approval(
            database,
            approval_id=approval["approval_id"],
            action="worker.execute",
            subject_digest="a" * 64,
            scope=_scope(item),
        )



def test_approval_rejects_invalid_ttl_and_terminal_work_items(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)

    with pytest.raises(ValueError, match="TTL must be between"):
        service.request_approval(
            database,
            work_item_id=item["work_item_id"],
            action="worker.execute",
            subject_digest="a" * 64,
            scope=_scope(item),
            ttl_seconds=10,
        )

    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="Cancelled",
        expected_version=0,
    )
    with pytest.raises(ValueError, match="terminal WorkItem"):
        _request(database, item)


def test_expired_approval_cannot_be_revived_by_later_decision(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item = _setup(database)
    monkeypatch.setattr(service, "_now", lambda: "2026-01-01T00:00:00+00:00")
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest="a" * 64,
        scope=_scope(item),
        ttl_seconds=60,
    )

    monkeypatch.setattr(service, "_now", lambda: "2026-01-01T00:02:00+00:00")
    expired = service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    assert expired["status"] == "Expired"
    assert expired["version"] == 1

    with pytest.raises(ValueError, match="Approval cannot be changed from: Expired"):
        service.decide_approval(
            database,
            approval_id=approval["approval_id"],
            decision="Approved",
            expected_version=1,
        )

    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["status"] == "Expired"
    assert record["version"] == 1
