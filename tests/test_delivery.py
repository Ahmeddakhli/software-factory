from datetime import datetime, timedelta, timezone
import hashlib
import json
import uuid

import pytest

from software_factory import delivery as delivery_module
from software_factory import dispatch_store, service
from software_factory.artifacts import ArtifactError, ArtifactStore
from software_factory.db import session
from software_factory.delivery import (
    DeliveryHandoffNotQualified,
    DraftPRHandoffAdapter,
    authorize_delivery,
    draft_pr_payload,
    get_delivery_package,
    handoff_status,
    prepare_delivery,
)
from software_factory.cli import main


def make_review_ready_delivery(database, artifact_root):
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
        title="TransitX delivery test",
        description="Exercise delivery approval without a real Worker",
        acceptance_criteria=["The delivery package is bound to a reviewed patch"],
    )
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
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest=task_digest,
        scope={
            "project_id": "transitx",
            "work_item_id": item["work_item_id"],
            "dispatch_id": dispatch_id,
            "attempt_id": attempt_id,
            "policy_digest": policy_digest,
        },
    )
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
        "work_item_version": 4,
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
    attempt = dispatch_store.create_dispatch_attempt(database, contract)
    lease = dispatch_store.claim_dispatch_attempt(
        database, attempt_id=attempt_id, worker_id="implementer-01"
    )
    dispatch_store.finish_dispatch_attempt(
        database,
        attempt_id=attempt_id,
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        outcome="Succeeded",
    )
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InProgress",
        expected_version=4,
    )
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="Verifying",
        expected_version=5,
    )

    patch = b"diff --git a/src/routes.py b/src/routes.py\n+def list_routes():\n+    return []\n"
    artifact = ArtifactStore(artifact_root).put_bytes(patch)
    verification_id = str(uuid.uuid4())
    with session(database) as connection:
        connection.execute(
            """
            INSERT INTO verification_runs(
                verification_id, work_item_id, attempt_id, work_item_version,
                contract_digest, verifier_kind, trusted, result_status, created_at
            ) VALUES (?, ?, ?, 6, ?, 'trusted', 1, 'Passed', ?)
            """,
            (
                verification_id, item["work_item_id"], attempt_id,
                attempt["contract_digest"], now.isoformat(),
            ),
        )
    service.transition_work_item(
        database,
        work_item_id=item["work_item_id"],
        target_status="InReview",
        expected_version=6,
    )

    review_id = str(uuid.uuid4())
    with session(database) as connection:
        connection.execute(
            """
            INSERT INTO review_runs(
                review_id, work_item_id, attempt_id, verification_id,
                work_item_version, contract_digest, patch_digest,
                worker_id, reviewer_id, reviewer_kind, trusted,
                result_status, summary, created_at
            ) VALUES (?, ?, ?, ?, 7, ?, ?, 'implementer-01',
                      'reviewer-trusted', 'trusted', 1, 'Accepted',
                      'Trusted review test fixture', ?)
            """,
            (
                review_id, item["work_item_id"], attempt_id, verification_id,
                attempt["contract_digest"], artifact["digest"], now.isoformat(),
            ),
        )
    return {
        "item": item,
        "attempt": attempt,
        "verification_id": verification_id,
        "review_id": review_id,
        "artifact": artifact,
        "artifact_root": artifact_root,
        "patch": patch,
    }


def prepare(database, context):
    return prepare_delivery(
        database,
        artifact_root=context["artifact_root"],
        work_item_id=context["item"]["work_item_id"],
        attempt_id=context["attempt"]["attempt_id"],
        verification_id=context["verification_id"],
        review_id=context["review_id"],
        artifact_digest=context["artifact"]["digest"],
        base_branch="main",
    )


def test_artifact_store_is_content_addressed_and_deduplicates(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts")
    first = store.put_bytes(b"same patch")
    second = store.put_bytes(b"same patch")

    assert first["digest"] == hashlib.sha256(b"same patch").hexdigest()
    assert first["created"] is True
    assert second["created"] is False
    assert store.verify(first["digest"]) == {
        "digest": first["digest"],
        "size_bytes": len(b"same patch"),
        "verified": True,
    }
    assert store.get_bytes(first["digest"]) == b"same patch"


def test_artifact_store_rejects_tampering_invalid_digest_and_oversize(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts", max_artifact_bytes=10)
    artifact = store.put_bytes(b"verified")
    target = store._path_for(artifact["digest"])
    target.write_bytes(b"tampered")
    with pytest.raises(ArtifactError, match="integrity"):
        store.verify(artifact["digest"])
    with pytest.raises(ArtifactError, match="lowercase SHA-256"):
        store.verify("../not-a-digest")
    with pytest.raises(ArtifactError, match="size limit"):
        store.put_bytes(b"x" * 11)


def test_prepare_delivery_requires_trusted_verification_review_and_matching_artifact(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")

    package = prepare(database, context)
    assert package["status"] == "Prepared"
    assert package["artifact_digest"] == context["artifact"]["digest"]
    assert package["repository"] == "Ahmeddakhli/TransitX"
    assert package["approval"]["action"] == "git.push"
    assert package["approval"]["status"] == "Pending"
    assert package["approval"]["scope"]["operation"] == "draft_pr"
    assert package["approval"]["subject_digest"] == package["package_digest"]


def test_prepare_delivery_is_idempotent_for_same_review_artifact_and_base_branch(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")

    first = prepare(database, context)
    second = prepare(database, context)

    assert first["delivery_id"] == second["delivery_id"]
    assert first["approval_id"] == second["approval_id"]
    with session(database) as connection:
        package_count = connection.execute(
            "SELECT COUNT(*) AS count FROM delivery_packages"
        ).fetchone()["count"]
        approval_count = connection.execute(
            "SELECT COUNT(*) AS count FROM approvals WHERE action = 'git.push'"
        ).fetchone()["count"]
    assert package_count == 1
    assert approval_count == 1


def test_prepare_delivery_rejects_wrong_patch_digest(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    different_artifact = ArtifactStore(context["artifact_root"]).put_bytes(b"different patch bytes")
    with pytest.raises(ValueError, match="exact patch artifact"):
        prepare_delivery(
            database,
            artifact_root=context["artifact_root"],
            work_item_id=context["item"]["work_item_id"],
            attempt_id=context["attempt"]["attempt_id"],
            verification_id=context["verification_id"],
            review_id=context["review_id"],
            artifact_digest=different_artifact["digest"],
            base_branch="main",
        )


def test_prepare_delivery_rejects_unsafe_base_branch(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    with pytest.raises(ValueError, match="valid repository branch"):
        prepare_delivery(
            database,
            artifact_root=context["artifact_root"],
            work_item_id=context["item"]["work_item_id"],
            attempt_id=context["attempt"]["attempt_id"],
            verification_id=context["verification_id"],
            review_id=context["review_id"],
            artifact_digest=context["artifact"]["digest"],
            base_branch="../main",
        )


def test_delivery_package_and_approval_are_created_atomically(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")

    def fail_event(*args, **kwargs):
        raise RuntimeError("simulated delivery event failure")

    monkeypatch.setattr(delivery_module, "_append_event", fail_event)
    with pytest.raises(RuntimeError, match="simulated delivery event failure"):
        prepare(database, context)

    with session(database) as connection:
        packages = connection.execute("SELECT COUNT(*) AS count FROM delivery_packages").fetchone()["count"]
        approvals = connection.execute(
            "SELECT COUNT(*) AS count FROM approvals WHERE action = 'git.push'"
        ).fetchone()["count"]
    assert packages == 0
    assert approvals == 0


def test_delivery_authorization_consumes_exact_approval_and_is_idempotent(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    package = prepare(database, context)

    service.decide_approval(
        database,
        approval_id=package["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    authorized = authorize_delivery(
        database,
        delivery_id=package["delivery_id"],
        approval_id=package["approval_id"],
        artifact_root=context["artifact_root"],
    )
    retried = authorize_delivery(
        database,
        delivery_id=package["delivery_id"],
        approval_id=package["approval_id"],
        artifact_root=context["artifact_root"],
    )

    assert authorized["status"] == "Authorized"
    assert authorized["version"] == 1
    assert retried["status"] == "Authorized"
    with session(database) as connection:
        approval = connection.execute(
            "SELECT status, version FROM approvals WHERE approval_id = ?",
            (package["approval_id"],),
        ).fetchone()
    assert dict(approval) == {"status": "Consumed", "version": 2}


def test_delivery_authorization_rejects_wrong_approval_and_changed_scope(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    package = prepare(database, context)

    with pytest.raises(ValueError, match="does not belong"):
        authorize_delivery(
            database,
            delivery_id=package["delivery_id"],
            approval_id=str(uuid.uuid4()),
            artifact_root=context["artifact_root"],
        )

    service.decide_approval(
        database,
        approval_id=package["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    with session(database) as connection:
        connection.execute(
            "UPDATE approvals SET scope_json = '{}' WHERE approval_id = ?",
            (package["approval_id"],),
        )
    with pytest.raises(ValueError, match="scope does not match"):
        authorize_delivery(
            database,
            delivery_id=package["delivery_id"],
            approval_id=package["approval_id"],
            artifact_root=context["artifact_root"],
        )


def test_expired_delivery_approval_expires_package_and_approval_together(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    package = prepare(database, context)
    service.decide_approval(
        database,
        approval_id=package["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    expired_at = datetime.fromisoformat(package["approval"]["expires_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(delivery_module, "_now", lambda: expired_at.isoformat())

    result = authorize_delivery(
        database,
        delivery_id=package["delivery_id"],
        approval_id=package["approval_id"],
        artifact_root=context["artifact_root"],
    )
    assert result["status"] == "Expired"
    assert result["version"] == 1
    with session(database) as connection:
        approval = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (package["approval_id"],),
        ).fetchone()
    assert approval["status"] == "Expired"


def test_draft_pr_payload_is_review_only_and_adapter_never_pushes(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    package = prepare(database, context)
    service.decide_approval(
        database,
        approval_id=package["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    authorize_delivery(
        database,
        delivery_id=package["delivery_id"],
        approval_id=package["approval_id"],
        artifact_root=context["artifact_root"],
    )

    payload = draft_pr_payload(database, delivery_id=package["delivery_id"])
    assert payload["repository"] == "Ahmeddakhli/TransitX"
    assert payload["draft"] is True
    assert payload["merge_allowed"] is False
    assert payload["deployment_allowed"] is False
    assert payload["external_pr_created"] is False
    with pytest.raises(DeliveryHandoffNotQualified, match="GitHub App"):
        DraftPRHandoffAdapter().create_draft_pr(payload)
    assert handoff_status()["github_draft_pr_creation"] == "disabled"


def test_delivery_cli_artifact_put_verify_and_status(tmp_path, capsys):
    artifact_file = tmp_path / "patch.diff"
    artifact_file.write_bytes(b"diff --git fixture")
    root = tmp_path / "artifacts"

    assert main(["artifact", "put", "--file", str(artifact_file), "--root", str(root)]) == 0
    import json
    stored = json.loads(capsys.readouterr().out)
    assert stored["created"] is True

    assert main(["artifact", "verify", "--digest", stored["digest"], "--root", str(root)]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["verified"] is True

    assert main(["delivery", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["github_draft_pr_creation"] == "disabled"
    assert status["merge"] == "disabled"



def test_delivery_authorization_cancels_stale_work_item_and_revokes_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    package = prepare(database, context)
    service.decide_approval(
        database,
        approval_id=package["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    service.transition_work_item(
        database,
        work_item_id=context["item"]["work_item_id"],
        target_status="InProgress",
        expected_version=7,
    )

    result = authorize_delivery(
        database,
        delivery_id=package["delivery_id"],
        approval_id=package["approval_id"],
        artifact_root=context["artifact_root"],
    )
    assert result["status"] == "Cancelled"
    with session(database) as connection:
        approval = connection.execute(
            "SELECT status FROM approvals WHERE approval_id = ?",
            (package["approval_id"],),
        ).fetchone()
    assert approval["status"] == "Revoked"


def test_delivery_authorization_reverifies_artifact_before_consuming_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    package = prepare(database, context)
    service.decide_approval(
        database,
        approval_id=package["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    target = ArtifactStore(context["artifact_root"])._path_for(context["artifact"]["digest"])
    target.write_bytes(b"tampered after package preparation")

    with pytest.raises(ArtifactError, match="integrity"):
        authorize_delivery(
            database,
            delivery_id=package["delivery_id"],
            approval_id=package["approval_id"],
            artifact_root=context["artifact_root"],
        )
    stored = get_delivery_package(database, delivery_id=package["delivery_id"])
    assert stored["status"] == "Prepared"
    assert stored["approval"]["status"] == "Approved"



def test_rejected_delivery_approval_never_authorizes_handoff(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    package = prepare(database, context)
    service.decide_approval(
        database,
        approval_id=package["approval_id"],
        decision="Denied",
        expected_version=0,
    )

    with pytest.raises(ValueError, match="delivery approval is not Approved: Denied"):
        authorize_delivery(
            database,
            delivery_id=package["delivery_id"],
            approval_id=package["approval_id"],
            artifact_root=context["artifact_root"],
        )

    stored = get_delivery_package(database, delivery_id=package["delivery_id"])
    assert stored["status"] == "Prepared"
    assert stored["approval"]["status"] == "Denied"


def test_revoked_delivery_approval_never_authorizes_handoff(tmp_path):
    database = tmp_path / "factory.sqlite3"
    context = make_review_ready_delivery(database, tmp_path / "artifacts")
    package = prepare(database, context)
    service.decide_approval(
        database,
        approval_id=package["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    service.decide_approval(
        database,
        approval_id=package["approval_id"],
        decision="Revoked",
        expected_version=1,
    )

    with pytest.raises(ValueError, match="delivery approval is not Approved: Revoked"):
        authorize_delivery(
            database,
            delivery_id=package["delivery_id"],
            approval_id=package["approval_id"],
            artifact_root=context["artifact_root"],
        )

    stored = get_delivery_package(database, delivery_id=package["delivery_id"])
    assert stored["status"] == "Prepared"
    assert stored["approval"]["status"] == "Revoked"
