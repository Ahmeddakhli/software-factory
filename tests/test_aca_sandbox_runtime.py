from __future__ import annotations

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.aca_sandbox_runtime import (
    AcaSandboxCleanupError,
    AcaSandboxError,
    AcaSandboxRuntime,
    AcaSandboxSpec,
    WorkspaceTransferResult,
)
from software_factory.runtime import ExecutionResult, RuntimeNotQualified
from software_factory.workspace import WorkspaceSnapshotBuilder


DIGEST = "sha256:" + "a" * 64
RESOURCE_ID = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/grp/diskImages/worker"


class FakeGate:
    def __init__(self, qualified=True):
        self.qualified = qualified

    def assert_qualified(self):
        if not self.qualified:
            raise RuntimeNotQualified("G-A/G-B not qualified")


class FakeClient:
    def __init__(self, *, policy=None, transfer_mismatch=False, delete_ok=True, image_ok=True, state="Running"):
        self.calls = []
        self.policy = policy or {
            "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
            "tds": {"default_action": "Deny", "rules": []},
            "transport": {"default_action": "Deny", "rules": []},
        }
        self.transfer_mismatch = transfer_mismatch
        self.delete_ok = delete_ok
        self.image_ok = image_ok
        self.state = state

    def verify_disk_image(self, disk_image_id, expected_digest):
        self.calls.append(("image", disk_image_id, expected_digest))
        return self.image_ok

    def create_sandbox(self, create_request):
        self.calls.append(("create", create_request))
        return "sandbox-123"

    def get_sandbox_state(self, sandbox_id):
        self.calls.append(("state", sandbox_id))
        return self.state

    def get_effective_egress_policy(self, sandbox_id):
        self.calls.append(("policy", sandbox_id))
        return self.policy

    def transfer_workspace(self, sandbox_id, archive, descriptor):
        self.calls.append(("transfer", sandbox_id))
        return WorkspaceTransferResult(
            archive_digest=("0" * 64) if self.transfer_mismatch else descriptor["artifact_digest"],
            manifest_digest=descriptor["manifest_digest"],
            file_count=descriptor["file_count"],
            source_repository=descriptor["source_repository"],
            source_revision=descriptor["source_revision"],
        )

    def execute(self, sandbox_id, command, *, timeout_seconds):
        self.calls.append(("execute", sandbox_id, command, timeout_seconds))
        return ExecutionResult(0, "probe-ok", "")

    def delete_sandbox(self, sandbox_id):
        self.calls.append(("delete", sandbox_id))
        return self.delete_ok


def make_runtime(tmp_path, *, gate=None, client=None):
    root = tmp_path / "workspace-root"
    root.mkdir()
    source = root / "checkout"
    source.mkdir()
    (source / "app.php").write_text("<?php echo 'not executed';", encoding="utf-8")
    store = ArtifactStore(tmp_path / "artifacts")
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=root).build(
        source,
        source_revision="b" * 40,
        source_repository="Ahmeddakhli/TransitX",
    )
    contract = {"workspace": snapshot.to_dispatch_descriptor()}
    spec = AcaSandboxSpec(
        region="uaenorth",
        disk_image_id=RESOURCE_ID,
        image_digest=DIGEST,
        cpu_millicores=1000,
        memory_mib=2048,
        max_runtime_seconds=120,
    )
    client = client or FakeClient()
    runtime = AcaSandboxRuntime(
        client=client,
        qualification_gate=gate or FakeGate(),
        artifact_store=store,
        spec=spec,
        command_provider=lambda _: "python -V",
    )
    return runtime, client, contract, spec


def test_aca_sandbox_runtime_checks_qualification_before_any_client_call(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, gate=FakeGate(False))
    with pytest.raises(RuntimeNotQualified, match="G-A/G-B"):
        runtime.execute(contract)
    assert client.calls == []


def test_aca_sandbox_runtime_verifies_image_before_provisioning(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(image_ok=False))
    with pytest.raises(AcaSandboxError, match="image content digest"):
        runtime.execute(contract)
    assert [call[0] for call in client.calls] == ["image"]


def test_aca_sandbox_runtime_requires_running_state_before_policy_or_transfer(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(state="Creating"))
    with pytest.raises(AcaSandboxError, match="Running state"):
        runtime.execute(contract)
    assert [call[0] for call in client.calls] == ["image", "create", "state", "delete"]


def test_aca_sandbox_runtime_verifies_all_egress_sections_before_workspace_transfer(tmp_path):
    policy = {
        "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
        "tds": {"default_action": "Allow", "rules": []},
        "transport": {"default_action": "Deny", "rules": []},
    }
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(policy=policy))
    with pytest.raises(AcaSandboxError, match="deny-by-default"):
        runtime.execute(contract)
    assert [call[0] for call in client.calls] == ["image", "create", "state", "policy", "delete"]


def test_aca_sandbox_runtime_transfers_verified_workspace_then_executes_and_deletes(tmp_path):
    runtime, client, contract, spec = make_runtime(tmp_path)
    result = runtime.execute(contract)
    assert result == ExecutionResult(0, "probe-ok", "")
    assert [call[0] for call in client.calls] == ["image", "create", "state", "policy", "transfer", "execute", "delete"]
    assert client.calls[1][1]["egress_policy"] == spec.expected_egress_policy
    assert client.calls[1][1]["vnet_connection_name"] is None
    assert client.calls[1][1]["inbound_ports"] == []
    assert client.calls[1][1]["managed_identity"] is None
    assert client.calls[1][1]["volumes"] == []
    assert client.calls[1][1]["auto_suspend_seconds"] is None
    assert client.calls[5][3] == 120


def test_aca_sandbox_runtime_rejects_transfer_digest_mismatch_and_deletes(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(transfer_mismatch=True))
    with pytest.raises(AcaSandboxError, match="transfer evidence"):
        runtime.execute(contract)
    assert [call[0] for call in client.calls] == ["image", "create", "state", "policy", "transfer", "delete"]


def test_aca_sandbox_runtime_fails_if_cleanup_is_not_confirmed(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(delete_ok=False))
    with pytest.raises(AcaSandboxCleanupError, match="deletion was not confirmed"):
        runtime.execute(contract)
    assert client.calls[-1] == ("delete", "sandbox-123")


def test_aca_sandbox_spec_rejects_unpinned_image_and_unapproved_resources():
    with pytest.raises(ValueError, match="image_digest"):
        AcaSandboxSpec("uaenorth", RESOURCE_ID, "latest", 1000, 2048)
    with pytest.raises(ValueError, match="CPU and memory"):
        AcaSandboxSpec("uaenorth", RESOURCE_ID, DIGEST, 1000, 8192)
    with pytest.raises(ValueError, match="max_runtime_seconds"):
        AcaSandboxSpec("uaenorth", RESOURCE_ID, DIGEST, 1000, 2048, 601)
