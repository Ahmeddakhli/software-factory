from __future__ import annotations

import json
from pathlib import Path

import pytest

from software_factory import service
from software_factory.cloudflare_pages import (
    CloudflarePagesClient,
    HttpResponse,
    PagesConfig,
    CloudflarePagesError,
)
from software_factory.deployment_broker import CloudflarePagesDeploymentBroker
from software_factory.deployment_store import DeploymentLedgerError, get_deployment_run, list_deployment_runs
from software_factory.owner_approval_identity import create_owner_identity, sign_approval_decision


ACCOUNT = "a" * 32
PREVIEW_ID = "11111111-1111-4111-8111-111111111111"
STAGING_ID = "22222222-2222-4222-8222-222222222222"
STAGING_NEXT_ID = "33333333-3333-4333-8333-333333333333"

class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, *, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": body})
        if not self.responses:
            raise AssertionError("unexpected provider request")
        return self.responses.pop(0)


def _response(result=None, *, status=200):
    return HttpResponse(
        status,
        {"content-type": "application/json"},
        json.dumps({"success": True, "errors": [], "result": result}).encode(),
    )


def _config():
    return PagesConfig(
        account_id=ACCOUNT,
        project_names={
            "preview": "factory-preview",
            "staging": "factory-staging",
            "production": "factory-production",
        },
        api_token="test-token",
    )


def _output(tmp_path):
    root = tmp_path / "dist"
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text("<html>factory</html>")
    return root


def _fixture(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="deployment-project",
        name="Deployment broker fixture",
        repository="owner/deployment-broker-fixture",
    )
    item = service.create_work_item(
        database,
        project_id="deployment-project",
        title="Deploy static artifact",
        description="Exercise the persistent deployment broker",
        acceptance_criteria=["Persist a verified deployment lifecycle"],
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


def _approve(database, broker, output, work_item_id, environment, *, commit="a" * 40, previous=None):
    plan = broker.plan_static(
        output,
        environment=environment,
        branch="main" if environment != "preview" else "feature/demo",
        commit_sha=commit,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
        previous_deployment_id=previous,
    )
    request = service.request_approval(
        database,
        work_item_id=work_item_id,
        action=plan["action"],
        subject_digest=plan["subject_digest"],
        scope=plan["scope"],
    )
    private_key, trust_store = _owner_identity(database)
    broker.owner_trust_store_path = trust_store
    assertion = sign_approval_decision(
        owner_id="owner-test",
        private_key_path=private_key,
        trust_store_path=trust_store,
        passphrase="test-owner-passphrase-long",
        approval_id=request["approval_id"],
        action=plan["action"],
        subject_digest=plan["subject_digest"],
        scope=plan["scope"],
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
    return request["approval_id"]


def test_broker_persists_healthy_preview_and_prevents_duplicate_provider_calls(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    output = _output(tmp_path)
    transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": PREVIEW_ID,
            "url": "https://preview.factory-preview.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"healthy"),
    ])
    broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=transport),
        qualification_check=lambda: True,
    )
    approval_id = _approve(database, broker, output, work_item_id, "preview")

    result = broker.deploy_static(
        output,
        environment="preview",
        branch="feature/demo",
        commit_sha="a" * 40,
        approval_id=approval_id,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    assert result["status"] == "Healthy"
    assert result["run"]["status"] == "Healthy"
    assert result["run"]["provider_deployment_id"] == PREVIEW_ID
    assert result["run"]["health_status"] == "healthy"
    assert len(transport.calls) == 6

    retry = broker.deploy_static(
        output,
        environment="preview",
        branch="feature/demo",
        commit_sha="a" * 40,
        approval_id=approval_id,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    assert retry["idempotent"] is True
    assert retry["run"]["deployment_id"] == result["run"]["deployment_id"]
    assert len(transport.calls) == 6


def test_broker_requires_preview_and_rolls_back_unhealthy_staging_release(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    output = _output(tmp_path)

    preview_transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": PREVIEW_ID,
            "url": "https://preview.factory-preview.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"preview healthy"),
    ])
    preview_broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=preview_transport),
        qualification_check=lambda: True,
    )
    preview_approval = _approve(database, preview_broker, output, work_item_id, "preview")
    preview = preview_broker.deploy_static(
        output,
        environment="preview",
        branch="feature/demo",
        commit_sha="a" * 40,
        approval_id=preview_approval,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    assert preview["status"] == "Healthy"

    first_staging_transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": STAGING_ID,
            "url": "https://first.factory-staging.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"staging healthy"),
    ])
    first_staging_broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=first_staging_transport),
        qualification_check=lambda: True,
    )
    first_approval = _approve(database, first_staging_broker, output, work_item_id, "staging")
    first_staging = first_staging_broker.deploy_static(
        output,
        environment="staging",
        branch="main",
        commit_sha="a" * 40,
        approval_id=first_approval,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    assert first_staging["status"] == "Healthy"

    second_staging_transport = FakeTransport([
        _response({"latest_stage": {"status": "success"}, "url": "https://first.factory-staging.pages.dev"}),
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": STAGING_NEXT_ID,
            "url": "https://next.factory-staging.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(503, {"content-type": "text/plain"}, b"unhealthy"),
        _response({
            "id": STAGING_ID,
            "url": "https://first.factory-staging.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"restored"),
    ])
    second_staging_broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=second_staging_transport),
        qualification_check=lambda: True,
    )
    second_approval = _approve(
        database, second_staging_broker, output, work_item_id, "staging",
        previous=STAGING_ID,
    )
    rolled_back = second_staging_broker.deploy_static(
        output,
        environment="staging",
        branch="main",
        commit_sha="a" * 40,
        approval_id=second_approval,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
        previous_deployment_id=STAGING_ID,
    )
    assert rolled_back["status"] == "RolledBack"
    assert rolled_back["run"]["rollback_status"] == "succeeded"
    assert rolled_back["run"]["health_status"] == "healthy"
    persisted = get_deployment_run(
        database, deployment_id=rolled_back["run"]["deployment_id"]
    )
    assert persisted["status"] == "RolledBack"


def test_broker_marks_production_recovery_required_when_no_previous_release_exists(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    output = _output(tmp_path)

    preview_transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": PREVIEW_ID,
            "url": "https://preview.factory-preview.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"preview healthy"),
    ])
    preview_broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=preview_transport),
        qualification_check=lambda: True,
    )
    preview_approval = _approve(database, preview_broker, output, work_item_id, "preview", commit="b" * 40)
    preview = preview_broker.deploy_static(
        output,
        environment="preview",
        branch="feature/demo",
        commit_sha="b" * 40,
        approval_id=preview_approval,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    assert preview["status"] == "Healthy"

    staging_transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": STAGING_ID,
            "url": "https://staging.factory-staging.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"staging healthy"),
    ])
    staging_broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=staging_transport),
        qualification_check=lambda: True,
    )
    staging_approval = _approve(database, staging_broker, output, work_item_id, "staging", commit="b" * 40)
    staging = staging_broker.deploy_static(
        output,
        environment="staging",
        branch="main",
        commit_sha="b" * 40,
        approval_id=staging_approval,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    assert staging["status"] == "Healthy"

    production_transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": "44444444-4444-4444-8444-444444444444",
            "url": "https://production.factory-production.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(500, {"content-type": "text/plain"}, b"unhealthy"),
    ])
    production_broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=production_transport),
        qualification_check=lambda: True,
    )
    production_approval = _approve(
        database, production_broker, output, work_item_id, "production", commit="b" * 40
    )
    result = production_broker.deploy_static(
        output,
        environment="production",
        branch="main",
        commit_sha="b" * 40,
        approval_id=production_approval,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    assert result["status"] == "RecoveryRequired"
    assert result["run"]["rollback_status"] == "unavailable_no_previous_release"
    assert result["run"]["health_status"] == "unhealthy"



def test_broker_blocks_unqualified_host_before_consuming_approval(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    output = _output(tmp_path)
    transport = FakeTransport([])
    broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=transport)
    )
    approval_id = _approve(database, broker, output, work_item_id, "preview")

    with pytest.raises(CloudflarePagesError, match="sandbox environment is not qualified"):
        broker.deploy_static(
            output,
            environment="preview",
            branch="feature/demo",
            commit_sha="a" * 40,
            approval_id=approval_id,
            factory_project_id="deployment-project",
            work_item_id=work_item_id,
        )

    approval = service.list_approvals(database, work_item_id=work_item_id)[0]
    assert approval["status"] == "Approved"
    assert list_deployment_runs(database, project_id="deployment-project") == []
    assert transport.calls == []



def test_broker_marks_recovery_required_when_staging_rollback_fails(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    output = _output(tmp_path)
    commit = "d" * 40

    preview_transport = FakeTransport([
        _response({"jwt": "jwt"}), _response([]), _response({}),
        _response({"id": PREVIEW_ID, "url": "https://preview.factory-preview.pages.dev", "latest_stage": {"status": "queued"}}),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"preview"),
    ])
    preview_broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=preview_transport),
        qualification_check=lambda: True,
    )
    preview_approval = _approve(database, preview_broker, output, work_item_id, "preview", commit=commit)
    preview = preview_broker.deploy_static(
        output, environment="preview", branch="feature/demo", commit_sha=commit,
        approval_id=preview_approval, factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    assert preview["status"] == "Healthy"

    staging_transport = FakeTransport([
        _response({"jwt": "jwt"}), _response([]), _response({}),
        _response({"id": STAGING_ID, "url": "https://old.factory-staging.pages.dev", "latest_stage": {"status": "queued"}}),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"staging"),
    ])
    staging_broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=staging_transport),
        qualification_check=lambda: True,
    )
    staging_approval = _approve(database, staging_broker, output, work_item_id, "staging", commit=commit)
    staging = staging_broker.deploy_static(
        output, environment="staging", branch="main", commit_sha=commit,
        approval_id=staging_approval, factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    assert staging["status"] == "Healthy"

    failed_transport = FakeTransport([
        _response({"latest_stage": {"status": "success"}, "url": "https://old.factory-staging.pages.dev"}),
        _response({"jwt": "jwt"}), _response([]), _response({}),
        _response({"id": STAGING_NEXT_ID, "url": "https://next.factory-staging.pages.dev", "latest_stage": {"status": "queued"}}),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(503, {"content-type": "text/plain"}, b"unhealthy"),
        HttpResponse(500, {"content-type": "application/json"}, b'{"success":false,"errors":[{"message":"rollback failed"}]}'),
    ])
    failed_broker = CloudflarePagesDeploymentBroker(
        database, CloudflarePagesClient(_config(), transport=failed_transport),
        qualification_check=lambda: True,
    )
    failed_approval = _approve(
        database, failed_broker, output, work_item_id, "staging",
        commit=commit, previous=STAGING_ID,
    )
    result = failed_broker.deploy_static(
        output, environment="staging", branch="main", commit_sha=commit,
        approval_id=failed_approval, factory_project_id="deployment-project",
        work_item_id=work_item_id, previous_deployment_id=STAGING_ID,
    )
    assert result["status"] == "RecoveryRequired"
    assert result["run"]["rollback_status"] == "failed"
    assert result["run"]["health_status"] == "unhealthy"



def test_broker_blocks_when_deployment_approval_has_no_owner_attestation(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    output = _output(tmp_path)
    transport = FakeTransport([])
    broker = CloudflarePagesDeploymentBroker(
        database,
        CloudflarePagesClient(_config(), transport=transport),
        qualification_check=lambda: True,
    )
    plan = broker.plan_static(
        output,
        environment="preview",
        branch="feature/demo",
        commit_sha="a" * 40,
        factory_project_id="deployment-project",
        work_item_id=work_item_id,
    )
    request = service.request_approval(
        database,
        work_item_id=work_item_id,
        action=plan["action"],
        subject_digest=plan["subject_digest"],
        scope=plan["scope"],
    )
    with pytest.raises(ValueError, match="passphrase-protected local owner identity"):
        service.decide_approval(
            database,
            approval_id=request["approval_id"],
            decision="Approved",
            expected_version=0,
        )

    with pytest.raises(DeploymentLedgerError, match="local owner attestation"):
        broker.deploy_static(
            output,
            environment="preview",
            branch="feature/demo",
            commit_sha="a" * 40,
            approval_id=request["approval_id"],
            factory_project_id="deployment-project",
            work_item_id=work_item_id,
        )
    assert service.list_approvals(database, work_item_id=work_item_id)[0]["status"] == "Pending"
    assert list_deployment_runs(database, project_id="deployment-project") == []
    assert transport.calls == []




def test_revoked_owner_signing_key_blocks_deployment_before_provider_calls(tmp_path):
    database, work_item_id = _fixture(tmp_path)
    output = _output(tmp_path)
    transport = FakeTransport([])
    broker = CloudflarePagesDeploymentBroker(
        database,
        CloudflarePagesClient(_config(), transport=transport),
        qualification_check=lambda: True,
    )
    approval_id = _approve(database, broker, output, work_item_id, "preview")
    trust_store = broker.owner_trust_store_path
    store = json.loads(trust_store.read_text(encoding="utf-8"))
    store["trusted_signers"]["local-owner:owner-test"]["status"] = "revoked"
    trust_store.write_text(json.dumps(store), encoding="utf-8")

    with pytest.raises(DeploymentLedgerError, match="no longer trusted"):
        broker.deploy_static(
            output,
            environment="preview",
            branch="feature/demo",
            commit_sha="a" * 40,
            approval_id=approval_id,
            factory_project_id="deployment-project",
            work_item_id=work_item_id,
        )

    approval = next(
        item for item in service.list_approvals(database, work_item_id=work_item_id)
        if item["approval_id"] == approval_id
    )
    assert approval["status"] == "Approved"
    assert list_deployment_runs(database, project_id="deployment-project") == []
    assert transport.calls == []
