from __future__ import annotations

import hashlib
import json

import pytest

from software_factory.cloudflare_pages import (
    CloudflarePagesClient,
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
        return {"consumed": True, "status": "Consumed", "deployment_run_id": DEPLOYMENT}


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


def test_pages_plan_excludes_internal_factory_provenance_manifest(tmp_path):
    output = tmp_path / "dist"
    output.mkdir()
    index = b"<html>public</html>"
    (output / "index.html").write_bytes(index)
    metadata = output / "__software_factory__"
    metadata.mkdir()
    (metadata / "manifest.json").write_text(
        json.dumps({"source_repository": "private/internal", "source_revision": "d" * 40}),
        encoding="utf-8",
    )

    client = CloudflarePagesClient(
        PagesConfig(ACCOUNT, {
            "preview": "factory-preview",
            "staging": "factory-staging",
            "production": "factory-production",
        }, "test-token"),
    )
    plan = client.plan_static(
        output,
        environment="preview",
        branch="feature/demo",
        commit_sha="b" * 40,
        factory_project_id="project-1",
        work_item_id="work-item-1",
    )
    expected_manifest = {"index.html": hashlib.sha256(index).hexdigest()}
    expected_digest = __import__("hashlib").sha256(
        json.dumps(expected_manifest, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert plan["artifact_digest"] == expected_digest


def test_static_output_rejects_unexpected_factory_metadata(tmp_path):
    output = tmp_path / "dist"
    output.mkdir()
    (output / "index.html").write_text("<html>public</html>", encoding="utf-8")
    metadata = output / "__software_factory__"
    metadata.mkdir()
    (metadata / "unexpected.txt").write_text("must not publish", encoding="utf-8")
    client = CloudflarePagesClient(
        PagesConfig(ACCOUNT, {
            "preview": "factory-preview",
            "staging": "factory-staging",
            "production": "factory-production",
        }, "test-token"),
    )
    with pytest.raises(CloudflarePagesError, match="unexpected Factory metadata"):
        client.plan_static(
            output,
            environment="preview",
            branch="feature/demo",
            commit_sha="b" * 40,
            factory_project_id="project-1",
            work_item_id="work-item-1",
        )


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
