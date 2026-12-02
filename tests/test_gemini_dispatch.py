import sys
from subprocess import CompletedProcess

import pytest

from software_factory import dispatch_store, service
from software_factory.artifacts import ArtifactStore
from software_factory.db import session
from software_factory.gemini_demo_runtime import TARGET_RELATIVE, TESTS_RELATIVE
from software_factory.gemini_dispatch import (
    DEMO_PROJECT_ID,
    GeminiDispatchError,
    enqueue_approved_demo_dispatch,
    request_demo_worker_approval,
    run_approved_demo_dispatch,
)
from software_factory.gemini_patch import stage_demo_patch


ORIGINAL = b'def greet(name: str) -> str:\n    return f"Hello, {name}!"\n'
REPLACEMENT = 'def greet(name: str) -> str:\n    return f"Hello, {name.strip()}!"\n'


def setup_ready_work_item(database):
    service.initialize(database)
    service.register_project(
        database,
        project_id=DEMO_PROJECT_ID,
        name="Gemini Demo",
        repository="Ahmeddakhli/software-factory",
    )
    item = service.create_work_item(
        database,
        project_id=DEMO_PROJECT_ID,
        title="Trim greeting names",
        description="Apply one staged Gemini patch to the toy application.",
        acceptance_criteria=["Whitespace is trimmed", "Greeting format is preserved"],
    )
    for version, status in enumerate(["Clarifying", "Specified", "Planned", "Ready"]):
        item = service.transition_work_item(
            database,
            work_item_id=item["work_item_id"],
            target_status=status,
            expected_version=version,
        )
    return {
        "work_item_id": item["work_item_id"],
        "project_id": DEMO_PROJECT_ID,
        "status": item["status"],
        "version": item["version"],
    }


def stage_patch(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts")
    staged = stage_demo_patch(
        store,
        original=ORIGINAL,
        replacement=REPLACEMENT,
    )
    return store, staged["artifact_digest"]


def prepare_approved_dispatch(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = setup_ready_work_item(database)
    store, digest = stage_patch(tmp_path)
    pending = request_demo_worker_approval(
        database,
        work_item=item,
        patch_artifact_digest=digest,
        artifact_store=store,
    )
    service.decide_approval(
        database,
        approval_id=pending["approval"]["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    attempt = enqueue_approved_demo_dispatch(
        database,
        dispatch_contract=pending["dispatch_contract"],
    )
    return database, item, store, attempt


def test_worker_approval_is_pending_and_dispatch_requires_human_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item = setup_ready_work_item(database)
    store, digest = stage_patch(tmp_path)
    pending = request_demo_worker_approval(
        database,
        work_item=item,
        patch_artifact_digest=digest,
        artifact_store=store,
    )

    assert pending["requires_human_approval"] is True
    assert pending["runtime"] == "experimental_unisolated"
    assert pending["dispatch_contract"]["capabilities"]["network"] == "deny"
    assert pending["dispatch_contract"]["capabilities"]["model"] == "none"
    assert pending["dispatch_contract"]["capabilities"]["git"] == "none"
    assert pending["dispatch_contract"]["capabilities"]["deployment"] == "none"
    with pytest.raises(GeminiDispatchError, match="not enqueued"):
        enqueue_approved_demo_dispatch(
            database,
            dispatch_contract=pending["dispatch_contract"],
        )
    assert service.list_approvals(
        database, work_item_id=item["work_item_id"]
    )[0]["status"] == "Pending"


def test_dispatch_uses_factory_coordinator_and_leaves_work_item_in_review(tmp_path, monkeypatch):
    database, item, store, attempt = prepare_approved_dispatch(tmp_path)
    root = tmp_path / "demo-repo"
    target = root / TARGET_RELATIVE
    target.parent.mkdir(parents=True)
    target.write_bytes(ORIGINAL)
    (root / TESTS_RELATIVE).mkdir(parents=True)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return CompletedProcess(argv, 0, stdout="2 passed in 0.04s\n", stderr="")

    monkeypatch.setattr("software_factory.gemini_demo_runtime.subprocess.run", fake_run)
    result = run_approved_demo_dispatch(
        database,
        artifact_store=store,
        work_item_id=item["work_item_id"],
        demo_mode_enabled=True,
        demo_root=root,
    )

    assert result["status"] == "Succeeded"
    assert result["runtime"] == "experimental_unisolated"
    assert result["dispatch_attempt_id"] == attempt["attempt_id"]
    assert result["fencing_token"] == 1
    assert result["work_item_id"] == item["work_item_id"]
    assert result["work_item_final_status"] == "InReview"
    assert result["execution"]["exit_code"] == 0
    assert target.read_text(encoding="utf-8") == REPLACEMENT
    assert len(calls) == 1
    assert calls[0][0] == [sys.executable, "-m", "pytest", "-q", TESTS_RELATIVE]
    assert "GEMINI_API_KEY" not in calls[0][1]["env"]
    approval = service.list_approvals(
        database, work_item_id=item["work_item_id"]
    )[0]
    assert approval["status"] == "Consumed"


def test_dispatch_runtime_failure_restores_source_and_blocks_work_item(tmp_path, monkeypatch):
    database, item, store, _ = prepare_approved_dispatch(tmp_path)
    root = tmp_path / "demo-repo"
    target = root / TARGET_RELATIVE
    target.parent.mkdir(parents=True)
    target.write_bytes(ORIGINAL)
    (root / TESTS_RELATIVE).mkdir(parents=True)
    monkeypatch.setattr(
        "software_factory.gemini_demo_runtime.subprocess.run",
        lambda argv, **kwargs: CompletedProcess(argv, 1, stdout="", stderr="assertion failed"),
    )

    result = run_approved_demo_dispatch(
        database,
        artifact_store=store,
        work_item_id=item["work_item_id"],
        demo_mode_enabled=True,
        demo_root=root,
    )

    assert result["status"] == "Failed"
    assert result["work_item_final_status"] == "Blocked"
    assert target.read_bytes() == ORIGINAL


def test_dispatch_runtime_requires_explicit_demo_mode(tmp_path):
    database, item, store, attempt = prepare_approved_dispatch(tmp_path)

    with pytest.raises(GeminiDispatchError, match="RuntimeNotQualified"):
        run_approved_demo_dispatch(
            database,
            artifact_store=store,
            work_item_id=item["work_item_id"],
            demo_mode_enabled=False,
            demo_root=tmp_path,
        )

    stored = dispatch_store.get_dispatch_attempt(
        database, attempt_id=attempt["attempt_id"]
    )
    assert stored["status"] == "Created"
    with session(database) as connection:
        work_item = connection.execute(
            "SELECT status FROM work_items WHERE work_item_id = ?",
            (item["work_item_id"],),
        ).fetchone()
    assert work_item["status"] == "Ready"
    assert service.list_approvals(
        database, work_item_id=item["work_item_id"]
    )[0]["status"] == "Consumed"
