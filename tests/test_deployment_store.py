from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from software_factory import service
from software_factory.deployment_store import (
    DeploymentLedgerError,
    DeploymentRunAuthorizer,
    get_deployment_run,
    list_deployment_runs,
    prepare_deployment_run,
    transition_deployment_run,
)
from software_factory.db import SCHEMA_VERSION, connect
from software_factory.owner_approval_identity import create_owner_identity, sign_approval_decision


PROVIDER_DEPLOYMENT = "12345678-1234-4234-8234-123456789abc"


def _fixture(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="deployment-project",
        name="Deployment fixture",
        repository="owner/deployment-fixture",
    )
    item = service.create_work_item(
        database,
        project_id="deployment-project",
        title="Deploy fixture",
        description="Exercise the persistent deployment lifecycle",
        acceptance_criteria=["Bind deployment to exact approval"],
    )
    return database, item["work_item_id"]


def _owner_identity(database):
    root = Path(database).parent / "owner-identity"
    private_key = root / "owner-key.enc"
    trust_store = root / "owner-trust.json"
    if not private_key.exists():
        create_owner_identity(
            owner_id="owner-test",
            private_key_path=private_key,
            trust_store_path=trust_store,
            passphrase="test-owner-passphrase-long",
        )
    return private_key, trust_store


def _approval(database, work_item_id, environment, *, artifact="a" * 64, commit="b" * 40, previous=None):
    target = {
        "preview": "factory-preview",
        "staging": "factory-staging",
        "production": "factory-production",
    }[environment]
    plan = {
        "provider_id": "cloudflare_pages",
        "environment": environment,
        "target_id": target,
        "branch": "main",
        "commit_sha": commit,
        "artifact_digest": artifact,
        "previous_deployment_id": previous or "none",
        "profile": "static_spa",
    }
    digest = hashlib.sha256(
        json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    scope = {
        "project_id": "deployment-project",
        "work_item_id": work_item_id,
        "provider_id": "cloudflare_pages",
        "target_id": target,
        "environment": environment,
        "branch": "main",
        "commit_sha": commit,
        "artifact_digest": artifact,
        "plan_digest": digest,
        "previous_deployment_id": previous or "none",
    }
    request = service.request_approval(
        database,
        work_item_id=work_item_id,
        action=f"deploy.{environment}",
        subject_digest=digest,
        scope=scope,
    )
    private_key, trust_store = _owner_identity(database)
    assertion = sign_approval_decision(
        owner_id="owner-test",
        private_key_path=private_key,
        trust_store_path=trust_store,
        passphrase="test-owner-passphrase-long",
        approval_id=request["approval_id"],
        action=f"deploy.{environment}",
        subject_digest=digest,
        scope=scope,
        decision="Approved",
        expected_version=0,
    )
    service.decide_approval(
        database,
        approval_id=request["approval_id"],
        decision="Approved",
        expected_version=0,
        approver_id="owner-test",
        approver_attestation=assertion,
        approver_trust_store_path=trust_store,
    )
    return request["approval_id"], digest, scope, trust_store


def _prepare(database, work_item_id, environment, **kwargs):
    approval_id, digest, scope, trust_store = _approval(database, work_item_id, environment, **kwargs)
    run = prepare_deployment_run(
        database,
        approval_id=approval_id,
        action=f"deploy.{environment}",
        subject_digest=digest,
        scope=scope,
        owner_trust_store_path=trust_store,
    )
    return run, approval_id, digest, scope, trust_store


def _mark_preview_healthy(database, work_item_id, *, artifact="a" * 64, commit="b" * 40):
    run, *_ = _prepare(database, work_item_id, "preview", artifact=artifact, commit=commit)
    run = transition_deployment_run(
        database,
        deployment_id=run["deployment_id"],
        expected_version=0,
        status="Deploying",
        provider_deployment_id=PROVIDER_DEPLOYMENT,
        deployment_url="https://preview.factory-preview.pages.dev",
    )
    return transition_deployment_run(
        database,
        deployment_id=run["deployment_id"],
        expected_version=run["version"],
        status="Healthy",
        health_status="healthy",
        rollback_status="not_needed",
    )


def test_deployment_run_consumes_exact_approval_atomically_and_is_idempotent(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    run, approval_id, digest, scope, trust_store = _prepare(database, work_item_id, "preview")

    assert run["status"] == "Prepared"
    assert run["plan_digest"] == digest
    assert run["version"] == 0
    approval = service.list_approvals(database, work_item_id=work_item_id)[0]
    assert approval["approval_id"] == approval_id
    assert approval["status"] == "Consumed"

    authorizer = DeploymentRunAuthorizer(database, owner_trust_store_path=trust_store)
    retry = authorizer.consume(
        approval_id=approval_id,
        action="deploy.preview",
        subject_digest=digest,
        scope=scope,
    )
    assert retry["consumed"] is True
    assert retry["deployment_run_id"] == run["deployment_id"]
    assert get_deployment_run(database, deployment_id=run["deployment_id"])["status"] == "Prepared"


def test_mismatched_approval_scope_cannot_create_a_deployment_run(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    approval_id, digest, scope, trust_store = _approval(database, work_item_id, "preview")
    wrong_scope = {**scope, "target_id": "attacker-project"}

    with pytest.raises(ValueError, match="scope mismatch"):
        prepare_deployment_run(
            database,
            approval_id=approval_id,
            action="deploy.preview",
            subject_digest=digest,
            scope=wrong_scope,
            owner_trust_store_path=trust_store,
        )

    assert service.list_approvals(database, work_item_id=work_item_id)[0]["status"] == "Approved"
    assert list_deployment_runs(database, project_id="deployment-project") == []


def test_staging_and_production_require_same_artifact_and_commit_in_lower_environment(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    with pytest.raises(DeploymentLedgerError, match="Healthy preview"):
        _prepare(database, work_item_id, "staging")

    assert service.list_approvals(database, work_item_id=work_item_id)[0]["status"] == "Approved"
    preview = _mark_preview_healthy(database, work_item_id)

    staging, *_ = _prepare(database, work_item_id, "staging")
    assert staging["status"] == "Prepared"
    staging = transition_deployment_run(
        database,
        deployment_id=staging["deployment_id"],
        expected_version=0,
        status="Deploying",
        provider_deployment_id="22222222-2222-4222-8222-222222222222",
        deployment_url="https://staging.factory-staging.pages.dev",
    )
    staging = transition_deployment_run(
        database,
        deployment_id=staging["deployment_id"],
        expected_version=staging["version"],
        status="Healthy",
        health_status="healthy",
        rollback_status="not_needed",
    )

    production, *_ = _prepare(database, work_item_id, "production")
    assert production["status"] == "Prepared"
    assert preview["artifact_digest"] == staging["artifact_digest"] == production["artifact_digest"]

    with pytest.raises(DeploymentLedgerError, match="same artifact digest"):
        _prepare(database, work_item_id, "production", artifact="c" * 64)


def test_deployment_lifecycle_requires_valid_transitions_and_records_audit_events(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    run, *_ = _prepare(database, work_item_id, "preview")

    with pytest.raises(DeploymentLedgerError, match="invalid deployment transition"):
        transition_deployment_run(
            database, deployment_id=run["deployment_id"],
            expected_version=0, status="Healthy", health_status="healthy",
        )

    deploying = transition_deployment_run(
        database,
        deployment_id=run["deployment_id"],
        expected_version=0,
        status="Deploying",
        provider_deployment_id=PROVIDER_DEPLOYMENT,
        deployment_url="https://preview.factory-preview.pages.dev",
    )
    healthy = transition_deployment_run(
        database,
        deployment_id=run["deployment_id"],
        expected_version=deploying["version"],
        status="Healthy",
        health_status="healthy",
        rollback_status="not_needed",
    )
    assert healthy["status"] == "Healthy"
    assert healthy["version"] == 2

    connection = connect(database)
    try:
        events = connection.execute(
            "SELECT event_type FROM events WHERE aggregate_type = 'DeploymentRun' AND aggregate_id = ? ORDER BY created_at",
            (run["deployment_id"],),
        ).fetchall()
        assert [event["event_type"] for event in events] == [
            "DeploymentRunPrepared", "DeploymentRunDeploying", "DeploymentRunHealthy"
        ]
        with pytest.raises(sqlite3.IntegrityError, match="immutable field"):
            connection.execute(
                "UPDATE deployment_runs SET target_id = 'tampered' WHERE deployment_id = ?",
                (run["deployment_id"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="retained for audit"):
            connection.execute(
                "DELETE FROM deployment_runs WHERE deployment_id = ?",
                (run["deployment_id"],),
            )
    finally:
        connection.close()


def test_healthy_deployment_can_only_be_marked_rolled_back_after_verified_rollback(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    _mark_preview_healthy(database, work_item_id)
    staging, *_ = _prepare(database, work_item_id, "staging")
    staging = transition_deployment_run(
        database,
        deployment_id=staging["deployment_id"],
        expected_version=0,
        status="Deploying",
        provider_deployment_id="33333333-3333-4333-8333-333333333333",
        deployment_url="https://staging.factory-staging.pages.dev",
    )
    staging = transition_deployment_run(
        database,
        deployment_id=staging["deployment_id"],
        expected_version=staging["version"],
        status="Healthy",
        health_status="healthy",
        rollback_status="not_needed",
    )
    rolled_back = transition_deployment_run(
        database,
        deployment_id=staging["deployment_id"],
        expected_version=staging["version"],
        status="RolledBack",
        health_status="healthy",
        rollback_status="succeeded",
    )
    assert rolled_back["status"] == "RolledBack"
    assert rolled_back["rollback_status"] == "succeeded"


def test_schema_version_18_contains_persistent_deployment_runs(tmp_path):
    database, _ = _fixture(tmp_path)
    assert SCHEMA_VERSION == 19
    connection = connect(database)
    try:
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(deployment_runs)").fetchall()
        }
        assert {
            "deployment_id", "approval_id", "artifact_digest", "plan_digest",
            "environment", "status", "version",
        }.issubset(columns)
        binding_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(approval_principal_bindings)").fetchall()
        }
        assert {"approval_id", "decision_version", "assertion_id", "session_binding_digest"}.issubset(binding_columns)
    finally:
        connection.close()



def test_database_trigger_rejects_direct_staging_insert_without_healthy_preview(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    approval_id, digest, scope, _ = _approval(database, work_item_id, "staging")
    service.consume_approval(
        database,
        approval_id=approval_id,
        action="deploy.staging",
        subject_digest=digest,
        scope=scope,
    )
    connection = connect(database)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="promotion requires"):
            connection.execute(
                """
                INSERT INTO deployment_runs(
                    deployment_id, project_id, work_item_id, approval_id,
                    provider_id, target_id, environment, profile, branch,
                    commit_sha, artifact_digest, plan_digest, previous_deployment_id,
                    status, health_status, rollback_status, created_at, updated_at, version
                ) VALUES (
                    '44444444-4444-4444-8444-444444444444',
                    'deployment-project', ?, ?, 'cloudflare_pages', 'factory-staging',
                    'staging', 'static_spa', 'main', ?, ?, ?, NULL,
                    'Prepared', 'pending', 'not_attempted', '2026-12-03T00:00:00Z',
                    '2026-12-03T00:00:00Z', 0
                )
                """,
                (work_item_id, approval_id, "b" * 40, "a" * 64, digest),
            )
    finally:
        connection.close()



def test_deployment_approval_cannot_be_approved_without_owner_identity(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    request = service.request_approval(
        database,
        work_item_id=work_item_id,
        action="deploy.preview",
        subject_digest="a" * 64,
        scope={
            "project_id": "deployment-project",
            "work_item_id": work_item_id,
            "provider_id": "cloudflare_pages",
            "target_id": "factory-preview",
            "environment": "preview",
            "branch": "feature/demo",
            "commit_sha": "b" * 40,
            "artifact_digest": "c" * 64,
            "plan_digest": "a" * 64,
            "previous_deployment_id": "none",
        },
    )
    with pytest.raises(ValueError, match="passphrase-protected local owner identity"):
        service.decide_approval(
            database,
            approval_id=request["approval_id"],
            decision="Approved",
            expected_version=0,
        )
    approval = next(
        item for item in service.list_approvals(database, work_item_id=work_item_id)
        if item["approval_id"] == request["approval_id"]
    )
    assert approval["status"] == "Pending"
    assert list_deployment_runs(database, project_id="deployment-project") == []



def test_owner_approval_binding_is_append_only(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    approval_id, _, _, _ = _approval(database, work_item_id, "preview")
    connection = connect(database)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE approval_principal_bindings SET subject_id = 'attacker' WHERE approval_id = ?",
                (approval_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="retained for audit"):
            connection.execute(
                "DELETE FROM approval_principal_bindings WHERE approval_id = ?",
                (approval_id,),
            )
    finally:
        connection.close()
