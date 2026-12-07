import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest

from software_factory import service
from software_factory.artifacts import ArtifactStore
from software_factory.workspace import WorkspaceSnapshotBuilder
from software_factory import dispatch_store
from software_factory.cli import main
from approval_support import approve_worker_execution



def create_workspace_snapshot(tmp_path, name, content, source_revision=None, source_repository=None):
    root = tmp_path / name
    root.mkdir()
    (root / "app.py").write_text(content, encoding="utf-8")
    store = ArtifactStore(tmp_path / "workspace-artifacts")
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=tmp_path).build(
        root, source_revision=source_revision, source_repository=source_repository
    )
    return store, snapshot.to_dispatch_descriptor()


def build_dispatch(database, *, ready=True, scope_override=None, workspace=None, owner_approved=True):
    service.initialize(database)
    service.register_project(
        database,
        project_id="transitx",
        name="TransitX",
        repository="Ahmeddakhli/TransitX",
    )
    item = service.create_work_item(
        database,
        project_id="transitx",
        title="First bounded Worker attempt",
        description="Experimental dispatch-store test",
        acceptance_criteria=["Only the approved attempt may be claimed"],
    )
    if ready:
        for version, target in enumerate(["Clarifying", "Specified", "Planned", "Ready"]):
            service.transition_work_item(
                database,
                work_item_id=item["work_item_id"],
                target_status=target,
                expected_version=version,
            )

    dispatch_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    task_digest = "a" * 64
    policy_digest = "b" * 64
    scope = {
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "policy_digest": policy_digest,
    }
    if workspace is not None:
        scope.update({
            "workspace_artifact_digest": workspace["artifact_digest"],
            "workspace_manifest_digest": workspace["manifest_digest"],
        })
        if "source_revision" in workspace:
            scope["workspace_source_revision"] = workspace["source_revision"]
        if "source_repository" in workspace:
            scope["workspace_source_repository"] = workspace["source_repository"]
    if scope_override:
        scope.update(scope_override)

    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest=task_digest,
        scope=scope,
        ttl_seconds=3600,
    )
    if owner_approved:
        approve_worker_execution(database, approval["approval_id"])
    else:
        service.decide_approval(
            database,
            approval_id=approval["approval_id"],
            decision="Approved",
            expected_version=0,
        )

    now = datetime.now(timezone.utc)
    contract = {
        "schema_version": 1,
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "work_item_version": 4 if ready else 0,
        "worker_id": "implementer-01",
        "role": "implementer",
        "task_digest": task_digest,
        "policy_digest": policy_digest,
        "approval_ids": [approval["approval_id"]],
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
        "capabilities": {
            "filesystem": {"read_paths": ["src", "tests"], "write_paths": ["src"]},
            "process": {"allowed_argv": [["python", "-m", "pytest"]], "max_processes": 1},
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": {
            "wall_seconds": 600,
            "cpu_seconds": 300,
            "memory_mb": 2048,
            "max_output_bytes": 1048576,
        },
    }
    if workspace is not None:
        contract["workspace"] = workspace
    return item, approval, contract


def test_dispatch_rejects_caller_asserted_approval_without_owner_identity(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, approval, contract = build_dispatch(database, owner_approved=False)

    with pytest.raises(ValueError, match="lacks an authenticated owner decision binding"):
        dispatch_store.create_dispatch_attempt(database, contract)

    assert dispatch_store.list_dispatch_attempts(database, work_item_id=item["work_item_id"]) == []
    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["approval_id"] == approval["approval_id"]
    assert record["status"] == "Approved"


def test_dispatch_rejects_unbacked_forged_owner_binding(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, approval, contract = build_dispatch(database, owner_approved=False)

    # The schema permits only an owner-shaped binding for the exact decision;
    # dispatch must additionally require its matching one-time assertion consumption.
    from software_factory.db import session

    with session(database) as connection:
        connection.execute(
            """
            INSERT INTO approval_decision_principal_bindings(
                approval_id, decision_version, decision_status, issuer, subject_id,
                roles_json, authn_context, assurance_level, signer_id, claims_digest, created_at
            ) VALUES (?, 1, 'Approved', ?, ?, ?, ?, 'high', ?, ?, ?)
            """,
            (
                approval["approval_id"], "https://id.example", "forged-owner",
                json.dumps(["owner"]), "mfa", "idp", "c" * 64,
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    with pytest.raises(ValueError, match="lacks an authenticated owner decision binding"):
        dispatch_store.create_dispatch_attempt(database, contract)

    assert dispatch_store.list_dispatch_attempts(database, work_item_id=item["work_item_id"]) == []


def test_create_attempt_consumes_exact_approval_and_persists_contract(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, approval, contract = build_dispatch(database)

    attempt = dispatch_store.create_dispatch_attempt(database, contract)

    assert attempt["status"] == "Created"
    assert attempt["attempt_id"] == contract["attempt_id"]
    assert attempt["contract_digest"] == attempt["contract"]["contract_digest"]
    assert attempt["work_item_id"] == item["work_item_id"]
    assert "lease_token_hash" not in attempt
    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["approval_id"] == approval["approval_id"]
    assert record["status"] == "Consumed"


def test_dispatch_creation_is_idempotent_but_digest_changes_conflict(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, approval, contract = build_dispatch(database)

    first = dispatch_store.create_dispatch_attempt(database, contract)
    second = dispatch_store.create_dispatch_attempt(database, contract)

    assert first["attempt_id"] == second["attempt_id"]
    assert service.list_approvals(database, work_item_id=contract["work_item_id"])[0]["status"] == "Consumed"

    changed = dict(contract)
    changed["limits"] = dict(contract["limits"], wall_seconds=601)
    with pytest.raises(ValueError, match="idempotency conflict"):
        dispatch_store.create_dispatch_attempt(database, changed)


def test_dispatch_requires_ready_work_item_and_does_not_consume_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, approval, contract = build_dispatch(database, ready=False)

    with pytest.raises(ValueError, match="must be Ready"):
        dispatch_store.create_dispatch_attempt(database, contract)

    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["approval_id"] == approval["approval_id"]
    assert record["status"] == "Approved"


def test_dispatch_requires_approval_scope_to_match_contract(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, approval, contract = build_dispatch(
        database,
        scope_override={"policy_digest": "c" * 64},
    )

    with pytest.raises(ValueError, match="scope does not match"):
        dispatch_store.create_dispatch_attempt(database, contract)

    assert service.list_approvals(database, work_item_id=item["work_item_id"])[0]["status"] == "Approved"


def test_dispatch_create_and_approval_consumption_roll_back_together(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item, approval, contract = build_dispatch(database)

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated dispatch event failure")

    monkeypatch.setattr(dispatch_store, "_append_event", fail_event)
    with pytest.raises(RuntimeError, match="simulated dispatch event failure"):
        dispatch_store.create_dispatch_attempt(database, contract)

    assert dispatch_store.list_dispatch_attempts(database, work_item_id=item["work_item_id"]) == []
    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["approval_id"] == approval["approval_id"]
    assert record["status"] == "Approved"


def test_expired_contract_cannot_be_registered(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    now = datetime.now(timezone.utc)
    contract["created_at"] = (now - timedelta(hours=2)).isoformat()
    contract["expires_at"] = (now - timedelta(hours=1)).isoformat()

    with pytest.raises(ValueError, match="contract has expired"):
        dispatch_store.create_dispatch_attempt(database, contract)


def test_claim_renew_and_finish_requires_current_lease_token(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    created = dispatch_store.create_dispatch_attempt(database, contract)

    lease = dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
        lease_seconds=60,
    )
    renewed = dispatch_store.renew_dispatch_lease(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        lease_seconds=90,
    )
    assert renewed["fencing_token"] == lease["fencing_token"]

    finished = dispatch_store.finish_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        outcome="Succeeded",
    )
    assert finished["status"] == "Succeeded"

    stored = dispatch_store.get_dispatch_attempt(database, attempt_id=created["attempt_id"])
    assert stored["status"] == "Succeeded"
    assert "lease_token_hash" not in stored
    with pytest.raises(ValueError, match="not running"):
        dispatch_store.finish_dispatch_attempt(
            database,
            attempt_id=created["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            outcome="Succeeded",
        )


def test_expired_lease_reclaim_increments_fencing_and_invalidates_old_token(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    created = dispatch_store.create_dispatch_attempt(database, contract)
    base = datetime.now(timezone.utc)
    monkeypatch.setattr(dispatch_store, "_now", lambda: base.isoformat())

    first = dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
        lease_seconds=10,
    )
    monkeypatch.setattr(
        dispatch_store,
        "_now",
        lambda: (base + timedelta(seconds=11)).isoformat(),
    )
    second = dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
        lease_seconds=30,
    )

    assert second["fencing_token"] == first["fencing_token"] + 1
    with pytest.raises(ValueError, match="lease token mismatch|stale fencing token"):
        dispatch_store.finish_dispatch_attempt(
            database,
            attempt_id=created["attempt_id"],
            worker_id="implementer-01",
            lease_token=first["lease_token"],
            fencing_token=first["fencing_token"],
            outcome="Succeeded",
        )

    finished = dispatch_store.finish_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
        lease_token=second["lease_token"],
        fencing_token=second["fencing_token"],
        outcome="Succeeded",
    )
    assert finished["status"] == "Succeeded"


def test_cancel_attempt_fences_out_running_worker(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    created = dispatch_store.create_dispatch_attempt(database, contract)
    lease = dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
    )

    cancelled = dispatch_store.cancel_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        reason="Owner cancelled the experiment",
    )
    assert cancelled["status"] == "Cancelled"
    assert cancelled["fencing_token"] == lease["fencing_token"] + 1

    with pytest.raises(ValueError, match="not running"):
        dispatch_store.finish_dispatch_attempt(
            database,
            attempt_id=created["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            outcome="Succeeded",
        )


def test_concurrent_claims_allow_only_one_active_lease(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    created = dispatch_store.create_dispatch_attempt(database, contract)
    start = Barrier(2)

    def claim():
        start.wait(timeout=5)
        try:
            return dispatch_store.claim_dispatch_attempt(
                database,
                attempt_id=created["attempt_id"],
                worker_id="implementer-01",
                lease_seconds=60,
            )
        except ValueError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: claim(), range(2)))

    successes = [result for result in results if isinstance(result, dict) and "lease_token" in result]
    failures = [result for result in results if isinstance(result, ValueError)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert "active lease" in str(failures[0])


def test_claim_rejects_wrong_worker_and_invalid_lease_duration(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    created = dispatch_store.create_dispatch_attempt(database, contract)

    with pytest.raises(ValueError, match="worker_id"):
        dispatch_store.claim_dispatch_attempt(
            database,
            attempt_id=created["attempt_id"],
            worker_id="reviewer-01",
        )

    with pytest.raises(ValueError, match="lease_seconds"):
        dispatch_store.claim_dispatch_attempt(
            database,
            attempt_id=created["attempt_id"],
            worker_id="implementer-01",
            lease_seconds=1,
        )


def test_failure_finish_persists_reason(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    created = dispatch_store.create_dispatch_attempt(database, contract)
    lease = dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
    )

    dispatch_store.finish_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        outcome="Failed",
        failure_reason="pytest failed",
    )
    stored = dispatch_store.get_dispatch_attempt(database, attempt_id=created["attempt_id"])
    assert stored["status"] == "Failed"
    assert stored["failure_reason"] == "pytest failed"



def test_dispatch_store_cli_create_list_and_cancel(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    item, _, contract = build_dispatch(database)
    contract_file = tmp_path / "dispatch.json"
    contract_file.write_text(json.dumps(contract), encoding="utf-8")

    assert main([
        "--db", str(database), "dispatch", "create",
        "--file", str(contract_file),
    ]) == 0
    created = json.loads(capsys.readouterr().out)
    attempt_id = created["attempt_id"]
    assert created["status"] == "Created"

    assert main([
        "--db", str(database), "dispatch", "list",
        "--work-item", item["work_item_id"],
    ]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1
    assert listed[0]["attempt_id"] == attempt_id

    assert main([
        "--db", str(database), "dispatch", "cancel",
        "--attempt-id", attempt_id,
        "--reason", "Test cancellation",
    ]) == 0
    cancelled = json.loads(capsys.readouterr().out)
    assert cancelled["status"] == "Cancelled"



def test_idempotent_dispatch_retry_returns_existing_after_contract_expiry(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    first = dispatch_store.create_dispatch_attempt(database, contract)
    expired_at = datetime.fromisoformat(contract["expires_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(dispatch_store, "_now", lambda: expired_at.isoformat())

    second = dispatch_store.create_dispatch_attempt(database, contract)
    assert second["attempt_id"] == first["attempt_id"]
    assert second["contract_digest"] == first["contract_digest"]



def test_claim_after_contract_expiry_marks_attempt_expired(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    now = datetime.now(timezone.utc)
    contract["created_at"] = now.isoformat()
    contract["expires_at"] = (now + timedelta(seconds=60)).isoformat()
    created = dispatch_store.create_dispatch_attempt(database, contract)

    monkeypatch.setattr(
        dispatch_store,
        "_now",
        lambda: (now + timedelta(seconds=61)).isoformat(),
    )
    result = dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=created["attempt_id"],
        worker_id="implementer-01",
    )

    assert result == {
        "attempt_id": created["attempt_id"],
        "status": "Expired",
        "claimed": False,
    }
    stored = dispatch_store.get_dispatch_attempt(database, attempt_id=created["attempt_id"])
    assert stored["status"] == "Expired"
    assert stored["fencing_token"] == 1


def test_dispatch_approval_scope_binds_exact_workspace_snapshot(tmp_path):
    database = tmp_path / "factory.sqlite3"
    artifact_store, workspace = create_workspace_snapshot(
        tmp_path, "source", "print('approved')", source_revision="a" * 40, source_repository="Ahmeddakhli/TransitX"
    )
    item, approval, contract = build_dispatch(database, workspace=workspace)

    created = dispatch_store.create_dispatch_attempt(
        database, contract, artifact_store=artifact_store
    )
    assert created["contract"]["workspace"] == workspace
    stored_approval = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert stored_approval["status"] == "Consumed"
    assert stored_approval["scope"]["workspace_artifact_digest"] == workspace["artifact_digest"]
    assert stored_approval["scope"]["workspace_manifest_digest"] == workspace["manifest_digest"]
    assert stored_approval["scope"]["workspace_source_revision"] == workspace["source_revision"]
    assert stored_approval["scope"]["workspace_source_repository"] == workspace["source_repository"]


def test_dispatch_rejects_workspace_approval_scope_mismatch_without_consuming_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    artifact_store, workspace = create_workspace_snapshot(tmp_path, "source", "print('approved')")
    item, approval, contract = build_dispatch(
        database,
        workspace=workspace,
        scope_override={"workspace_artifact_digest": "e" * 64},
    )

    with pytest.raises(ValueError, match="scope does not match"):
        dispatch_store.create_dispatch_attempt(
            database, contract, artifact_store=artifact_store
        )
    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["approval_id"] == approval["approval_id"]
    assert record["status"] == "Approved"


def test_workspace_change_conflicts_with_existing_dispatch_idempotency(tmp_path):
    database = tmp_path / "factory.sqlite3"
    artifact_store, workspace = create_workspace_snapshot(tmp_path, "source-one", "print('first')")
    _, _, contract = build_dispatch(database, workspace=workspace)
    first = dispatch_store.create_dispatch_attempt(
        database, contract, artifact_store=artifact_store
    )

    _, changed_workspace = create_workspace_snapshot(
        tmp_path, "source-two", "print('different source')"
    )
    changed = dict(contract)
    changed["workspace"] = changed_workspace
    with pytest.raises(ValueError, match="idempotency conflict"):
        dispatch_store.create_dispatch_attempt(
            database, changed, artifact_store=artifact_store
        )
    assert first["contract"]["workspace"]["artifact_digest"] == workspace["artifact_digest"]


def test_dispatch_cli_requires_artifact_store_for_workspace_contract(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    artifact_store, workspace = create_workspace_snapshot(tmp_path, "source", "print('cli')")
    item, approval, contract = build_dispatch(database, workspace=workspace)
    contract_file = tmp_path / "dispatch-with-workspace.json"
    contract_file.write_text(json.dumps(contract), encoding="utf-8")

    assert main([
        "--db", str(database), "dispatch", "create",
        "--file", str(contract_file),
    ]) == 2
    assert "verified ArtifactStore" in capsys.readouterr().err
    assert service.list_approvals(database, work_item_id=item["work_item_id"])[0]["status"] == "Approved"

    assert main([
        "--db", str(database), "dispatch", "create",
        "--file", str(contract_file),
        "--artifact-store", str(artifact_store.root),
    ]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["status"] == "Created"
    stored = dispatch_store.get_dispatch_attempt(database, attempt_id=created["attempt_id"])
    assert stored["contract"]["workspace"] == workspace


def test_dispatch_rejects_missing_workspace_blob_before_consuming_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    artifact_store, workspace = create_workspace_snapshot(tmp_path, "source", "print('artifact')")
    item, approval, contract = build_dispatch(database, workspace=workspace)
    empty_store = ArtifactStore(tmp_path / "empty-artifacts")

    with pytest.raises(ValueError, match="workspace archive is missing"):
        dispatch_store.create_dispatch_attempt(
            database, contract, artifact_store=empty_store
        )
    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["approval_id"] == approval["approval_id"]
    assert record["status"] == "Approved"
    assert artifact_store.get_bytes(workspace["artifact_digest"])


def test_dispatch_rejects_source_repository_approval_scope_mismatch_without_consuming_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    artifact_store, workspace = create_workspace_snapshot(
        tmp_path, "source-repository", "print('approved')",
        source_repository="Ahmeddakhli/TransitX",
    )
    item, approval, contract = build_dispatch(
        database,
        workspace=workspace,
        scope_override={"workspace_source_repository": "another-owner/other-repo"},
    )

    with pytest.raises(ValueError, match="scope does not match"):
        dispatch_store.create_dispatch_attempt(
            database, contract, artifact_store=artifact_store
        )
    record = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert record["approval_id"] == approval["approval_id"]
    assert record["status"] == "Approved"


def test_attempt_cannot_be_rebound_to_a_different_dispatch_or_attempt_id(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _, _, contract = build_dispatch(database)
    original = dispatch_store.create_dispatch_attempt(database, contract)

    rebound = dict(contract, attempt_id=str(uuid.uuid4()))
    with pytest.raises(ValueError):
        dispatch_store.create_dispatch_attempt(database, rebound)
    rebound_dispatch = dict(contract, dispatch_id=str(uuid.uuid4()))
    with pytest.raises(ValueError):
        dispatch_store.create_dispatch_attempt(database, rebound_dispatch)
    assert dispatch_store.get_dispatch_attempt(database, attempt_id=contract["attempt_id"])["contract_digest"] == original["contract_digest"]
