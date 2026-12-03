from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from software_factory import dispatch_store, service
from software_factory.aca_sandbox_runtime import (
    AcaSandboxError,
    AcaSandboxSpec,
    WorkspaceTransferResult,
)
from software_factory.aca_sandbox_tool_runtime import AcaSandboxToolRuntime
from software_factory.artifacts import ArtifactStore
from software_factory.runtime import ExecutionResult, RuntimeNotQualified
from software_factory.tool_execution import execute_tool_call
from software_factory.tool_gateway import (
    ToolGatewayError,
    issue_capability,
    resource_for_argv,
)
from software_factory.workspace import WorkspaceSnapshotBuilder


DIGEST = "sha256:" + "a" * 64
RESOURCE_ID = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/grp/diskImages/worker"
REPOSITORY = "Ahmeddakhli/TransitX"
REVISION = "b" * 40


class FakeGate:
    def __init__(self, qualified=True):
        self.qualified = qualified

    def assert_qualified(self, adapter_id):
        if not self.qualified:
            raise RuntimeNotQualified("G-A/G-B not qualified")


class FakeToolClient:
    def __init__(self, spec):
        self.spec = spec
        self.calls = []
        self.deleted = False
        self.release_command = threading.Event()
        self.block_process = False

    def verify_disk_image(self, disk_image_id, image_digest):
        self.calls.append(("image", disk_image_id, image_digest))
        return True

    def create_sandbox(self, request):
        self.calls.append(("create", request))
        return "sandbox-tool-1"

    def get_sandbox_state(self, sandbox_id):
        self.calls.append(("state", sandbox_id))
        return "Running"

    def get_effective_egress_policy(self, sandbox_id):
        self.calls.append(("policy", sandbox_id))
        return self.spec.expected_egress_policy

    def transfer_workspace(self, sandbox_id, archive, descriptor):
        self.calls.append(("transfer", sandbox_id))
        return WorkspaceTransferResult(
            archive_digest=descriptor["artifact_digest"],
            manifest_digest=descriptor["manifest_digest"],
            file_count=descriptor["file_count"],
            source_repository=descriptor["source_repository"],
            source_revision=descriptor["source_revision"],
        )

    def execute_argv(self, sandbox_id, argv, *, allowed_argv, timeout_seconds, cpu_seconds, max_output_bytes):
        self.calls.append(("execute_argv", sandbox_id, argv, allowed_argv, timeout_seconds, cpu_seconds, max_output_bytes))
        if self.block_process:
            self.release_command.wait(timeout=5)
        return ExecutionResult(0, "tool-output", "")

    def read_workspace_file(self, sandbox_id, resource, *, max_bytes=512 * 1024):
        self.calls.append(("read", sandbox_id, resource))
        return b"file-content"

    def write_workspace_file(self, sandbox_id, resource, payload):
        self.calls.append(("write", sandbox_id, resource, payload))
        return hashlib.sha256(payload).hexdigest()

    def delete_sandbox(self, sandbox_id):
        self.calls.append(("delete", sandbox_id))
        self.deleted = True
        self.release_command.set()
        return True


def make_tool_runtime(tmp_path, *, gate=None, client=None, output_limit=1048576):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="transitx",
        name="TransitX",
        repository=REPOSITORY,
    )
    item = service.create_work_item(
        database,
        project_id="transitx",
        title="Build project",
        description="Run approved project tools in a qualified sandbox",
        acceptance_criteria=["Only lease-bound tools can access the workspace"],
    )
    for version, target in enumerate(["Clarifying", "Specified", "Planned", "Ready"]):
        service.transition_work_item(
            database,
            work_item_id=item["work_item_id"],
            target_status=target,
            expected_version=version,
        )

    workspace_root = tmp_path / "workspace-root"
    checkout = workspace_root / "checkout"
    checkout.mkdir(parents=True)
    (checkout / "app.php").write_text("<?php echo 'not executed';", encoding="utf-8")
    artifact_store = ArtifactStore(tmp_path / "artifacts")
    snapshot = WorkspaceSnapshotBuilder(artifact_store, allowed_root=workspace_root).build(
        checkout,
        source_revision=REVISION,
        source_repository=REPOSITORY,
    )
    workspace = snapshot.to_dispatch_descriptor()

    dispatch_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    task_digest = "c" * 64
    policy_digest = "d" * 64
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
            "workspace_artifact_digest": workspace["artifact_digest"],
            "workspace_manifest_digest": workspace["manifest_digest"],
            "workspace_source_revision": workspace["source_revision"],
            "workspace_source_repository": workspace["source_repository"],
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
            "max_output_bytes": output_limit,
        },
        "workspace": workspace,
    }
    dispatch_store.create_dispatch_attempt(database, contract, artifact_store=artifact_store)
    lease = dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=attempt_id,
        worker_id="implementer-01",
        lease_seconds=60,
    )
    spec = AcaSandboxSpec(
        region="uaenorth",
        disk_image_id=RESOURCE_ID,
        image_digest=DIGEST,
        cpu_millicores=1000,
        memory_mib=2048,
        max_runtime_seconds=600,
    )
    client = client or FakeToolClient(spec)
    runtime = AcaSandboxToolRuntime(
        database,
        client=client,
        qualification_gate=gate or FakeGate(),
        artifact_store=artifact_store,
        spec=spec,
        attempt_id=attempt_id,
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
    )
    return database, runtime, client, attempt_id, lease


def test_tool_runtime_requires_qualification_before_any_provider_call(tmp_path):
    database, runtime, client, _attempt_id, _lease = make_tool_runtime(
        tmp_path, gate=FakeGate(qualified=False),
    )
    with pytest.raises(RuntimeNotQualified, match="G-A/G-B"):
        runtime.open()
    assert client.calls == []


def test_tool_runtime_executes_only_exact_capability_inside_sandbox(tmp_path):
    database, runtime, client, attempt_id, lease = make_tool_runtime(tmp_path)
    with runtime:
        argv = ["python", "-m", "pytest"]
        issued = issue_capability(
            database,
            attempt_id=attempt_id,
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="process.exec",
            resource=resource_for_argv(argv),
        )
        result = execute_tool_call(
            database,
            runtime=runtime,
            capability_token=issued["capability_token"],
            attempt_id=attempt_id,
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="process.exec",
            resource=resource_for_argv(argv),
        )
        assert result["authorized"] is True
        assert result["executed"] is True
        assert result["stdout"] == b"tool-output"
        assert any(call[0] == "execute_argv" and call[2] == ["python", "-m", "pytest"] for call in client.calls)
    assert client.deleted is True


def test_tool_runtime_performs_capability_scoped_filesystem_read_and_write(tmp_path):
    database, runtime, client, attempt_id, lease = make_tool_runtime(tmp_path)
    with runtime:
        read_token = issue_capability(
            database,
            attempt_id=attempt_id,
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.read",
            resource="src/app.php",
        )
        read_result = execute_tool_call(
            database,
            runtime=runtime,
            capability_token=read_token["capability_token"],
            attempt_id=attempt_id,
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.read",
            resource="src/app.php",
        )
        assert read_result["read_bytes"] == b"file-content"

        payload = b"<?php echo 'updated';"
        write_token = issue_capability(
            database,
            attempt_id=attempt_id,
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.write",
            resource="src/new.php",
        )
        write_result = execute_tool_call(
            database,
            runtime=runtime,
            capability_token=write_token["capability_token"],
            attempt_id=attempt_id,
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.write",
            resource="src/new.php",
            payload=payload,
        )
        assert write_result["written_digest"] == hashlib.sha256(payload).hexdigest()
    assert client.deleted is True


def test_tool_runtime_terminates_sandbox_when_dispatch_lease_is_revoked(tmp_path):
    database, runtime, client, attempt_id, lease = make_tool_runtime(tmp_path)
    client.block_process = True
    runtime.open()
    argv = ["python", "-m", "pytest"]
    issued = issue_capability(
        database,
        attempt_id=attempt_id,
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="process.exec",
        resource=resource_for_argv(argv),
    )

    def revoke():
        time.sleep(0.4)
        dispatch_store.cancel_dispatch_attempt(database, attempt_id=attempt_id, reason="test lease revocation")

    revoker = threading.Thread(target=revoke, daemon=True)
    revoker.start()
    with pytest.raises(ToolGatewayError, match="lease was revoked or expired"):
        execute_tool_call(
            database,
            runtime=runtime,
            capability_token=issued["capability_token"],
            attempt_id=attempt_id,
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="process.exec",
            resource=resource_for_argv(argv),
        )
    revoker.join(timeout=2)
    assert client.deleted is True


def test_tool_runtime_closes_sandbox_if_independent_qualification_is_withdrawn(tmp_path):
    gate = FakeGate()
    database, runtime, client, attempt_id, lease = make_tool_runtime(tmp_path, gate=gate)
    runtime.open()
    gate.qualified = False
    argv = ["python", "-m", "pytest"]
    issued = issue_capability(
        database,
        attempt_id=attempt_id,
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="process.exec",
        resource=resource_for_argv(argv),
    )
    with pytest.raises(RuntimeNotQualified, match="G-A/G-B"):
        execute_tool_call(
            database,
            runtime=runtime,
            capability_token=issued["capability_token"],
            attempt_id=attempt_id,
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="process.exec",
            resource=resource_for_argv(argv),
        )
    assert client.deleted is True



def test_tool_runtime_enforces_cumulative_dispatch_output_budget(tmp_path):
    database, runtime, client, attempt_id, lease = make_tool_runtime(
        tmp_path,
        output_limit=8,
    )
    runtime.open()
    issued = issue_capability(
        database,
        attempt_id=attempt_id,
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/app.php",
    )
    with pytest.raises(AcaSandboxError, match="remaining dispatch output budget"):
        execute_tool_call(
            database,
            runtime=runtime,
            capability_token=issued["capability_token"],
            attempt_id=attempt_id,
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.read",
            resource="src/app.php",
        )
    assert client.deleted is True
