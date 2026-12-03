from __future__ import annotations

import json

import pytest

from software_factory import service
from software_factory.aca_sandbox_runtime import AcaSandboxRuntime, AcaSandboxSpec
from software_factory.artifacts import ArtifactStore
from software_factory.backup import create_backup, create_backup_key, restore_backup
from software_factory.cloudflare_pages import (
    CloudflarePagesClient,
    CloudflarePagesError,
    HttpResponse,
    PagesConfig,
)
from software_factory.deployment_broker import CloudflarePagesDeploymentBroker
from software_factory.deployment_store import list_deployment_runs
from software_factory.runtime import RuntimeNotQualified


class _NoProviderCalls:
    def __init__(self):
        self.calls = []

    def request(self, method, url, *, headers, body, timeout):
        self.calls.append((method, url))
        raise AssertionError("provider transport must not be called in the safe acceptance scenario")


class _UnqualifiedGate:
    def assert_qualified(self, adapter_id):
        raise RuntimeNotQualified("G-A/G-B not qualified")


def test_safe_acceptance_keeps_approvals_backup_runtime_and_deployment_fail_closed(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="safe-acceptance",
        name="Safe Acceptance",
        repository="owner/safe-acceptance",
    )
    item = service.create_work_item(
        database,
        project_id="safe-acceptance",
        title="Safe acceptance deployment",
        description="Exercise approvals, backup, and execution/deployment gates without running project code",
        acceptance_criteria=["No unqualified execution or unapproved provider side effect occurs"],
    )

    artifact_root = tmp_path / "artifacts"
    store = ArtifactStore(artifact_root)
    artifact = store.put_bytes(b"immutable acceptance fixture")

    output = tmp_path / "dist"
    output.mkdir()
    (output / "index.html").write_text("<html>safe acceptance</html>", encoding="utf-8")
    transport = _NoProviderCalls()
    config = PagesConfig(
        account_id="a" * 32,
        project_names={
            "preview": "factory-preview",
            "staging": "factory-staging",
            "production": "factory-production",
        },
        api_token="fixture-token",
    )
    base_client = CloudflarePagesClient(config, transport=transport)
    broker = CloudflarePagesDeploymentBroker(
        database,
        base_client,
        qualification_check=lambda: True,
    )
    plan = broker.plan_static(
        output,
        environment="preview",
        branch="feature/safe-acceptance",
        commit_sha="b" * 40,
        factory_project_id="safe-acceptance",
        work_item_id=item["work_item_id"],
    )
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action=plan["action"],
        subject_digest=plan["subject_digest"],
        scope=plan["scope"],
    )
    approved = service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    assert approved["status"] == "Approved"

    with pytest.raises(
        CloudflarePagesError,
        match="trusted owner approval identity provider is not configured",
    ):
        broker.deploy_static(
            output,
            environment="preview",
            branch="feature/safe-acceptance",
            commit_sha="b" * 40,
            approval_id=approval["approval_id"],
            factory_project_id="safe-acceptance",
            work_item_id=item["work_item_id"],
        )

    runtime = AcaSandboxRuntime(
        client=object(),
        qualification_gate=_UnqualifiedGate(),
        artifact_store=store,
        spec=AcaSandboxSpec(
            region="uaenorth",
            disk_image_id=(
                "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/"
                "sandboxGroups/grp/diskImages/worker"
            ),
            image_digest="sha256:" + "c" * 64,
            cpu_millicores=250,
            memory_mib=512,
            max_runtime_seconds=60,
        ),
        command_provider=lambda _: "python -c 'raise SystemExit(0)'",
    )
    with pytest.raises(RuntimeNotQualified, match="G-A/G-B not qualified"):
        runtime.execute({})

    assert transport.calls == []
    assert list_deployment_runs(database, project_id="safe-acceptance") == []
    persisted_approval = service.list_approvals(
        database, work_item_id=item["work_item_id"]
    )[0]
    assert persisted_approval["status"] == "Approved"

    key_file = tmp_path / "offline-backup-key.bin"
    backup_file = tmp_path / "factory-safe-acceptance.sfb"
    restore_dir = tmp_path / "restored"
    create_backup_key(key_file)
    backup_result = create_backup(database, artifact_root, backup_file, key_file)
    assert backup_result["encrypted"] is True
    assert backup_result["format_version"] == 2
    restored = restore_backup(backup_file, key_file, restore_dir)
    assert restored["restored"] is True

    restored_db = restore_dir / "database.sqlite3"
    restored_approval = service.list_approvals(
        restored_db, work_item_id=item["work_item_id"]
    )[0]
    assert restored_approval["status"] == "Approved"
    assert list_deployment_runs(restored_db, project_id="safe-acceptance") == []
    restored_store = ArtifactStore(restore_dir / "artifacts")
    assert restored_store.get_bytes(artifact["digest"]) == b"immutable acceptance fixture"
