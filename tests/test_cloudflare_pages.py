from __future__ import annotations

import json

import pytest

from software_factory.cloudflare_pages import (
    CloudflarePagesClient,
    DatabaseApprovalAuthorizer,
    CloudflarePagesError,
    HttpResponse,
    PagesConfig,
)
from software_factory import service


ACCOUNT = "a" * 32
DEPLOYMENT = "12345678-1234-4234-8234-123456789abc"
APPROVAL = "87654321-4321-4321-8321-cba987654321"


class FakeAuthorizer:
    def __init__(self):
        self.calls = []

    def consume(self, *, approval_id, action, subject_digest, scope):
        self.calls.append({
            "approval_id": approval_id,
            "action": action,
            "subject_digest": subject_digest,
            "scope": scope,
        })
        return {"consumed": True, "status": "Consumed"}


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, *, headers, body, timeout):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": headers,
            "body": body,
            "timeout": timeout,
        })
        if not self.responses:
            raise AssertionError("unexpected HTTP request")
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


def _client(transport, authorizer=None):
    return CloudflarePagesClient(
        _config(), transport=transport,
        authorizer=authorizer if authorizer is not None else FakeAuthorizer(),
        qualification_check=lambda: True,
    )


def _output(tmp_path):
    root = tmp_path / "dist"
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text("<html>ok</html>")
    assets = root / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "app.js").write_text("console.log('ok')")
    return root


def _deploy(client, output, environment):
    return client.deploy_static(
        output,
        environment=environment,
        branch="feature/demo" if environment == "preview" else "main",
        commit_sha="a" * 40,
        approval_id=APPROVAL,
        factory_project_id="factory-project",
        work_item_id="work-item-1",
    )


def test_pages_direct_upload_uses_short_lived_token_and_prebuilt_manifest(tmp_path):
    transport = FakeTransport([
        _response({"jwt": "short-lived-upload-jwt"}),
        _response(["62ef4bdcb9af85d34e0afaecd218a19b"]),
        _response({}),
        _response({}),
        _response({
            "id": DEPLOYMENT,
            "url": "https://preview.factory-preview.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
    ])
    authorizer = FakeAuthorizer()
    client = _client(transport, authorizer)
    result = _deploy(client, _output(tmp_path), "preview")

    assert result["provider"] == "cloudflare_pages"
    assert result["environment"] == "preview"
    assert result["project"] == "factory-preview"
    assert result["build_executed_by_provider"] is False
    assert result["asset_count"] == 2
    assert result["uploaded_asset_count"] == 1
    assert len(transport.calls) == 5
    assert authorizer.calls[0]["action"] == "deploy.preview"
    assert authorizer.calls[0]["approval_id"] == APPROVAL
    assert authorizer.calls[0]["subject_digest"] == result["plan_digest"]
    assert authorizer.calls[0]["scope"]["target_id"] == "factory-preview"
    assert transport.calls[0]["headers"]["Authorization"] == "Bearer test-token"
    assert transport.calls[1]["headers"]["Authorization"] == "Bearer short-lived-upload-jwt"
    assert transport.calls[2]["url"].endswith("/pages/assets/upload")
    assert transport.calls[3]["url"].endswith("/pages/assets/upsert-hashes")
    form = transport.calls[4]["body"].decode()
    assert 'name="environment"\r\n\r\npreview' in form
    assert 'name="branch"\r\n\r\nfeature/demo' in form
    assert "npm" not in form and "build_command" not in form


def test_staging_and_production_use_separate_projects_and_production_api_environment(tmp_path):
    for environment, expected_project in [
        ("staging", "factory-staging"),
        ("production", "factory-production"),
    ]:
        transport = FakeTransport([
            _response({"jwt": "jwt"}),
            _response([]),
            _response({}),
            _response({
                "id": DEPLOYMENT,
                "url": f"https://release.{expected_project}.pages.dev",
                "latest_stage": {"status": "queued"},
            }),
        ])
        result = _deploy(
            _client(transport), _output(tmp_path / environment), environment
        )
        assert result["project"] == expected_project
        assert len(transport.calls) == 4
        assert transport.calls[2]["url"].endswith("/pages/assets/upsert-hashes")
        form = transport.calls[-1]["body"].decode()
        assert 'name="environment"\r\n\r\nproduction' in form


def test_provider_does_not_upload_assets_already_present(tmp_path):
    transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": DEPLOYMENT,
            "url": "https://release.factory-preview.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
    ])
    result = _deploy(_client(transport), _output(tmp_path), "preview")
    assert result["uploaded_asset_count"] == 0
    assert len(transport.calls) == 4
    assert transport.calls[2]["url"].endswith("/pages/assets/upsert-hashes")


def test_deployment_is_disabled_without_approval_authorizer(tmp_path):
    transport = FakeTransport([])
    client = CloudflarePagesClient(
        _config(), transport=transport, qualification_check=lambda: True
    )
    with pytest.raises(CloudflarePagesError, match="without an approval authorizer"):
        _deploy(client, _output(tmp_path), "preview")
    assert transport.calls == []


def test_static_output_rejects_missing_index_and_secret_files(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    client = _client(FakeTransport([]))
    with pytest.raises(CloudflarePagesError, match="index.html"):
        _deploy(client, empty, "preview")

    root = tmp_path / "secret"
    root.mkdir()
    (root / "index.html").write_text("ok")
    (root / ".env.production").write_text("secret")
    with pytest.raises(CloudflarePagesError, match="unsafe path"):
        _deploy(client, root, "preview")


def test_static_output_rejects_symlinks(tmp_path):
    root = _output(tmp_path)
    target = tmp_path / "outside.txt"
    target.write_text("outside")
    (root / "leak.txt").symlink_to(target)
    client = _client(FakeTransport([]))
    with pytest.raises(CloudflarePagesError, match="symlinks"):
        _deploy(client, root, "preview")


def test_pages_config_requires_three_distinct_project_names():
    with pytest.raises(ValueError, match="three separate"):
        PagesConfig(
            account_id=ACCOUNT,
            project_names={"preview": "same", "staging": "same", "production": "prod"},
            api_token="test-token",
        )


def test_deployment_status_polling_stops_on_success():
    transport = FakeTransport([
        _response({"latest_stage": {"status": "active"}}),
        _response({"latest_stage": {"status": "success"}}),
    ])
    client = _client(transport)
    result = client.wait_for_deployment(
        "factory-preview", DEPLOYMENT, timeout_seconds=10, poll_interval_seconds=1
    )
    assert result["latest_stage"]["status"] == "success"


def test_deployment_status_polling_stops_on_failure():
    transport = FakeTransport([_response({"latest_stage": {"status": "failure"}})])
    client = _client(transport)
    with pytest.raises(CloudflarePagesError, match="failure"):
        client.wait_for_deployment(
            "factory-preview", DEPLOYMENT, timeout_seconds=10, poll_interval_seconds=1
        )


def test_rollback_uses_only_fixed_api_origin_and_exact_deployment_id():
    transport = FakeTransport([_response({"id": DEPLOYMENT})])
    client = _client(transport)
    result = client.rollback("production", DEPLOYMENT)
    assert result["id"] == DEPLOYMENT
    assert transport.calls[0]["method"] == "POST"
    assert transport.calls[0]["url"].startswith("https://api.cloudflare.com/client/v4/")
    with pytest.raises(CloudflarePagesError, match="UUID"):
        client.rollback("production", "not-a-uuid")
    with pytest.raises(CloudflarePagesError, match="only for staging and production"):
        client.rollback("preview", DEPLOYMENT)


def test_health_check_refuses_non_pages_urls_and_does_not_follow_redirects():
    transport = FakeTransport([HttpResponse(302, {"location": "https://evil.example"}, b"")])
    client = _client(transport)
    with pytest.raises(CloudflarePagesError, match="outside the Pages domain"):
        client.health_check("https://evil.example")
    result = client.health_check("https://preview.factory-preview.pages.dev")
    assert result["healthy"] is False
    assert result["status_code"] == 302


def test_deployment_create_refuses_unsafe_branch_and_unknown_environment(tmp_path):
    client = _client(FakeTransport([]))
    with pytest.raises(CloudflarePagesError, match="branch is invalid"):
        client.deploy_static(
            _output(tmp_path), environment="preview", branch="../main",
            commit_sha="a" * 40, approval_id=APPROVAL,
            factory_project_id="factory-project", work_item_id="work-item-1",
        )
    with pytest.raises(CloudflarePagesError, match="environment"):
        client.deploy_static(
            _output(tmp_path), environment="production-like", branch="main",
            commit_sha="a" * 40, approval_id=APPROVAL,
            factory_project_id="factory-project", work_item_id="work-item-1",
        )


def test_deployment_plan_is_bound_to_and_consumes_exact_factory_approval(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database, project_id="factory-project", name="Factory project",
        repository="owner/factory-project",
    )
    item = service.create_work_item(
        database,
        project_id="factory-project",
        title="Deploy static release",
        description="Approve a prebuilt static release",
        acceptance_criteria=["Deployment uses exact artifact digest"],
    )
    output = _output(tmp_path)
    transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": DEPLOYMENT,
            "url": "https://release.factory-preview.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
    ])
    planner = _client(FakeTransport([]))
    plan = planner.plan_static(
        output,
        environment="preview",
        branch="feature/demo",
        commit_sha="d" * 40,
        factory_project_id="factory-project",
        work_item_id=item["work_item_id"],
    )
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action=plan["action"],
        subject_digest=plan["subject_digest"],
        scope=plan["scope"],
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )

    client = CloudflarePagesClient(
        _config(), transport=transport,
        authorizer=DatabaseApprovalAuthorizer(database),
        qualification_check=lambda: True,
    )
    result = client.deploy_static(
        output,
        environment="preview",
        branch="feature/demo",
        commit_sha="d" * 40,
        approval_id=approval["approval_id"],
        factory_project_id="factory-project",
        work_item_id=item["work_item_id"],
    )

    assert result["plan_digest"] == plan["plan_digest"]
    approvals = service.list_approvals(database, work_item_id=item["work_item_id"])
    assert approvals[0]["status"] == "Consumed"


def test_failed_approval_stops_before_any_provider_request(tmp_path):
    class RejectingAuthorizer:
        def consume(self, **kwargs):
            raise ValueError("approval expired")

    transport = FakeTransport([])
    client = CloudflarePagesClient(
        _config(), transport=transport, authorizer=RejectingAuthorizer(),
        qualification_check=lambda: True,
    )
    with pytest.raises(CloudflarePagesError, match="approval could not be consumed"):
        client.deploy_static(
            _output(tmp_path),
            environment="preview",
            branch="feature/demo",
            commit_sha="e" * 40,
            approval_id=APPROVAL,
            factory_project_id="factory-project",
            work_item_id="work-item-1",
        )
    assert transport.calls == []



def test_deploy_and_verify_returns_healthy_after_provider_success(tmp_path):
    transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": DEPLOYMENT,
            "url": "https://release.factory-preview.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"ok"),
    ])
    client = _client(transport)
    result = client.deploy_and_verify(
        _output(tmp_path),
        environment="preview",
        branch="feature/demo",
        commit_sha="f" * 40,
        approval_id=APPROVAL,
        factory_project_id="factory-project",
        work_item_id="work-item-1",
    )
    assert result["status"] == "healthy"
    assert result["health_check"]["healthy"] is True
    assert result["rollback_status"] == "not_needed"


def test_deploy_and_verify_rolls_back_staging_when_health_check_fails(tmp_path):
    previous_id = "11111111-1111-4111-8111-111111111111"
    transport = FakeTransport([
        _response({"latest_stage": {"status": "success"}, "url": "https://old.factory-staging.pages.dev"}),
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": DEPLOYMENT,
            "url": "https://new.factory-staging.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(503, {"content-type": "text/plain"}, b"unhealthy"),
        _response({
            "id": previous_id,
            "url": "https://old.factory-staging.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(200, {"content-type": "text/html"}, b"restored"),
    ])
    client = _client(transport)
    result = client.deploy_and_verify(
        _output(tmp_path),
        environment="staging",
        branch="main",
        commit_sha="1" * 40,
        approval_id=APPROVAL,
        factory_project_id="factory-project",
        work_item_id="work-item-1",
        previous_deployment_id=previous_id,
    )
    assert result["status"] == "rolled_back"
    assert result["rollback_status"] == "success"
    assert result["rollback_deployment_id"] == previous_id
    assert result["rollback_health_check"]["healthy"] is True


def test_deploy_and_verify_marks_production_recovery_required_without_previous_release(tmp_path):
    transport = FakeTransport([
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": DEPLOYMENT,
            "url": "https://new.factory-production.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(500, {"content-type": "text/plain"}, b"unhealthy"),
    ])
    result = _client(transport).deploy_and_verify(
        _output(tmp_path),
        environment="production",
        branch="main",
        commit_sha="2" * 40,
        approval_id=APPROVAL,
        factory_project_id="factory-project",
        work_item_id="work-item-1",
    )
    assert result["status"] == "recovery_required"
    assert result["rollback_status"] == "unavailable_no_previous_release"



def test_deploy_and_verify_marks_recovery_required_when_rollback_fails(tmp_path):
    previous_id = "11111111-1111-4111-8111-111111111111"
    transport = FakeTransport([
        _response({"latest_stage": {"status": "success"}, "url": "https://old.factory-production.pages.dev"}),
        _response({"jwt": "jwt"}),
        _response([]),
        _response({}),
        _response({
            "id": DEPLOYMENT,
            "url": "https://new.factory-production.pages.dev",
            "latest_stage": {"status": "queued"},
        }),
        _response({"latest_stage": {"status": "success"}}),
        HttpResponse(503, {"content-type": "text/plain"}, b"unhealthy"),
        HttpResponse(500, {"content-type": "application/json"}, b'{"success":false,"errors":[{"message":"rollback failed"}]}'),
    ])
    result = _client(transport).deploy_and_verify(
        _output(tmp_path),
        environment="production",
        branch="main",
        commit_sha="3" * 40,
        approval_id=APPROVAL,
        factory_project_id="factory-project",
        work_item_id="work-item-1",
        previous_deployment_id=previous_id,
    )
    assert result["status"] == "recovery_required"
    assert result["rollback_status"] == "failed"
    assert result["rollback_error"] == "CloudflarePagesError"


def test_plan_static_is_deterministic_and_performs_no_network(tmp_path):
    transport = FakeTransport([])
    client = _client(transport)
    output = _output(tmp_path)
    arguments = {
        "environment": "staging",
        "branch": "main",
        "commit_sha": "4" * 40,
        "factory_project_id": "factory-project",
        "work_item_id": "work-item-1",
        "previous_deployment_id": None,
    }
    first = client.plan_static(output, **arguments)
    second = client.plan_static(output, **arguments)
    assert first == second
    assert first["action"] == "deploy.staging"
    assert first["scope"]["target_id"] == "factory-staging"
    assert first["scope"]["previous_deployment_id"] == "none"
    assert transport.calls == []



def test_unqualified_host_stops_pages_deployment_before_approval_or_provider_calls(tmp_path):
    transport = FakeTransport([])
    authorizer = FakeAuthorizer()
    client = CloudflarePagesClient(
        _config(), transport=transport, authorizer=authorizer
    )
    with pytest.raises(CloudflarePagesError, match="sandbox environment is not qualified"):
        _deploy(client, _output(tmp_path), "preview")
    assert authorizer.calls == []
    assert transport.calls == []
