from __future__ import annotations

import base64
import json
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from software_factory.aca_cli_sandbox_client import (
    ACA_CLI_EXPECTED_VERSION,
    AcaCliConfig,
    AcaCliSandboxClient,
)
from software_factory.aca_sandbox_runtime import AcaSandboxError
from software_factory.artifacts import ArtifactStore
from software_factory.runtime import ExecutionResult
from software_factory.workspace import WorkspaceSnapshotBuilder


SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
DISK_ID = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg/providers/Microsoft.App/"
    "sandboxGroups/grp/diskImages/worker"
)
DIGEST = "sha256:" + "a" * 64


class FakeRunner:
    def __init__(self, *, disk_base=None, transfer_evidence=None, version=None, schema=None):
        self.calls = []
        self.disk_base = disk_base or f"docker.io/library/python:3.12@{DIGEST}"
        self.transfer_evidence = transfer_evidence or {}
        self.version = version or ACA_CLI_EXPECTED_VERSION
        self.manifest = None
        self.schema = schema or {"properties": {"diskId": {"type": "string"}}}

    def __call__(self, argv, *, timeout, env):
        self.calls.append((list(argv), timeout, dict(env)))
        args = list(argv[1:])
        if args == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, self.version + "\n", "")
        if args[:2] == ["auth", "status"] or args == ["doctor"]:
            return subprocess.CompletedProcess(argv, 0, "ok", "")
        if args[:3] == ["sandboxgroup", "disk", "get"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps({
                    "id": DISK_ID,
                    "status": {"state": "Ready"},
                    "image": {"base": self.disk_base},
                }),
                "",
            )
        if args == ["sandbox", "schema"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.schema), "")
        if args[:2] == ["sandbox", "validate"]:
            file_index = args.index("--file") + 1
            self.manifest = json.loads(Path(args[file_index]).read_text(encoding="utf-8"))
            return subprocess.CompletedProcess(argv, 0, "valid", "")
        if args[:2] == ["sandbox", "apply"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": "sandbox-123"}), "")
        if args[:2] == ["sandbox", "get"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": "sandbox-123", "state": "Running"}), "")
        if args[:3] == ["sandbox", "egress", "show"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps({"defaultAction": "Deny", "trafficInspection": "Full", "rules": []}),
                "",
            )
        if args[:3] == ["sandbox", "fs", "mkdir"] or args[:3] == ["sandbox", "fs", "write"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if args[:2] == ["sandbox", "exec"]:
            command = args[args.index("-c") + 1]
            stdout = (
                json.dumps(self.transfer_evidence)
                if "sandbox_workspace_extractor" in command
                else json.dumps({
                    "exit_code": 0,
                    "stdout": "build ok",
                    "stderr": "",
                    "timed_out": False,
                    "output_limited": False,
                })
            )
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps({"exitCode": 0, "stdout": stdout, "stderr": ""}),
                "",
            )
        if args[:2] == ["sandbox", "delete"]:
            return subprocess.CompletedProcess(argv, 0, "deleted", "")
        if args[:2] == ["sandbox", "list"]:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        raise AssertionError(f"unexpected ACA CLI argv: {args}")


def _client(runner):
    return AcaCliSandboxClient(
        AcaCliConfig(
            subscription_id=SUBSCRIPTION,
            resource_group="rg",
            sandbox_group="grp",
            region="uaenorth",
            executable="/usr/local/bin/aca",
        ),
        runner=runner,
        sleep=lambda _: None,
    )


def test_cli_client_pins_cli_authenticates_and_verifies_digest_pinned_disk():
    runner = FakeRunner()
    client = _client(runner)

    assert client.verify_disk_image(DISK_ID, DIGEST) is True
    assert [call[0][1:] for call in runner.calls[:3]] == [
        ["--version"],
        ["auth", "status"],
        ["doctor"],
    ]
    assert runner.calls[3][0][1:4] == ["sandboxgroup", "disk", "get"]


def test_cli_client_rejects_disk_image_without_exact_pinned_oci_digest():
    runner = FakeRunner(disk_base="docker.io/library/python:3.12")
    client = _client(runner)

    assert client.verify_disk_image(DISK_ID, DIGEST) is False


def test_cli_client_clears_previous_disk_verification_when_recheck_fails():
    runner = FakeRunner()
    client = _client(runner)
    assert client.verify_disk_image(DISK_ID, DIGEST) is True

    runner.disk_base = "docker.io/library/python:3.12"
    assert client.verify_disk_image(DISK_ID, DIGEST) is False
    assert client._verified_images == {}


def test_cli_client_rejects_unpinned_cli_version_before_auth_or_resource_calls():
    runner = FakeRunner(version="aca 1.0.0-preview.4")
    client = _client(runner)

    with pytest.raises(AcaSandboxError, match="version mismatch"):
        client.verify_disk_image(DISK_ID, DIGEST)
    assert [call[0][1:] for call in runner.calls] == [["--version"]]


def test_cli_client_creates_only_deny_egress_sandbox_and_normalizes_policy():
    runner = FakeRunner()
    client = _client(runner)
    client.verify_disk_image(DISK_ID, DIGEST)
    request = {
        "region": "uaenorth",
        "disk_image_id": DISK_ID,
        "image_digest": DIGEST,
        "cpu_millicores": 250,
        "max_runtime_seconds": 120,
        "memory_mib": 512,
        "egress_policy": {
            "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
            "tds": {"default_action": "Deny", "rules": []},
            "transport": {"default_action": "Deny", "rules": []},
        },
        "vnet_connection_name": None,
        "inbound_ports": [],
        "managed_identity": None,
        "secrets": [],
        "volumes": [],
        "auto_suspend_seconds": None,
    }

    assert client.create_sandbox(request) == "sandbox-123"
    assert runner.manifest["diskId"] == DISK_ID
    assert runner.manifest["resources"] == {"cpu": "250m", "memory": "512Mi"}
    assert runner.manifest["egressPolicy"] == {
        "defaultAction": "Deny",
        "trafficInspection": "Full",
        "rules": [],
    }
    assert client.get_sandbox_state("sandbox-123") == "Running"
    assert client.get_effective_egress_policy("sandbox-123") == {
        "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
        "tds": {"default_action": "Deny", "rules": []},
        "transport": {"default_action": "Deny", "rules": []},
    }


def test_cli_client_transfers_verified_workspace_and_returns_execution_result(tmp_path):
    workspace_root = tmp_path / "source-root"
    workspace_root.mkdir()
    source = workspace_root / "repo"
    source.mkdir()
    (source / "main.py").write_text("print('not executed on host')", encoding="utf-8")
    store = ArtifactStore(tmp_path / "artifacts")
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=workspace_root).build(
        source,
        source_revision="b" * 40,
        source_repository="owner/project",
    )
    descriptor = snapshot.to_dispatch_descriptor()
    archive = store.get_bytes(snapshot.artifact_digest)
    evidence = {
        "manifest_digest": descriptor["manifest_digest"],
        "file_count": descriptor["file_count"],
        "source_repository": descriptor["source_repository"],
        "source_revision": descriptor["source_revision"],
    }
    runner = FakeRunner(transfer_evidence=evidence)
    client = _client(runner)

    transfer = client.transfer_workspace("sandbox-123", archive, descriptor)
    assert transfer.archive_digest == descriptor["artifact_digest"]
    assert transfer.manifest_digest == descriptor["manifest_digest"]
    assert transfer.file_count == descriptor["file_count"]
    assert transfer.source_repository == "owner/project"
    assert transfer.source_revision == "b" * 40

    runner_payload = {
        "argv": ["python", "-V"],
        "allowed_argv": [["python", "-V"]],
        "limits": {
            "wall_seconds": 60,
            "cpu_seconds": 30,
            "memory_mb": 512,
            "max_output_bytes": 65536,
        },
        "max_processes": 4,
        "workspace": "/tmp/sf-workspace",
    }
    encoded = base64.urlsafe_b64encode(
        json.dumps(runner_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    command = (
        "PYTHONPATH=/tmp/sf-lib python -m software_factory.sandbox_command_runner "
        "--payload-base64 " + encoded
    )
    result = client.execute("sandbox-123", command, timeout_seconds=60)
    assert result == ExecutionResult(
        0,
        json.dumps({
            "exit_code": 0,
            "stdout": "build ok",
            "stderr": "",
            "timed_out": False,
            "output_limited": False,
        }),
        "",
    )
    assert client.delete_sandbox("sandbox-123") is True
    assert any("workspace_extract.py" in str(call[0]) for call in runner.calls)


def test_cli_provider_drives_runtime_lifecycle_without_host_project_execution(tmp_path):
    workspace_root = tmp_path / "runtime-source-root"
    workspace_root.mkdir()
    source = workspace_root / "repo"
    source.mkdir()
    (source / "main.py").write_text("print('sandbox only')", encoding="utf-8")
    store = ArtifactStore(tmp_path / "runtime-artifacts")
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=workspace_root).build(
        source,
        source_revision="c" * 40,
        source_repository="owner/runtime-project",
    )
    descriptor = snapshot.to_dispatch_descriptor()
    runner = FakeRunner(
        transfer_evidence={
            "manifest_digest": descriptor["manifest_digest"],
            "file_count": descriptor["file_count"],
            "source_repository": descriptor["source_repository"],
            "source_revision": descriptor["source_revision"],
        }
    )
    client = _client(runner)

    from software_factory.aca_sandbox_runtime import AcaSandboxRuntime, AcaSandboxSpec

    class QualifiedGate:
        def assert_qualified(self, adapter_id):
            assert adapter_id.startswith("aca-sandbox:uaenorth:")

    spec = AcaSandboxSpec(
        region="uaenorth",
        disk_image_id=DISK_ID,
        image_digest=DIGEST,
        cpu_millicores=250,
        memory_mib=512,
        max_runtime_seconds=60,
    )
    runtime = AcaSandboxRuntime(
        client=client,
        qualification_gate=QualifiedGate(),
        artifact_store=store,
        spec=spec,
        command_provider=lambda _: ["python", "-V"],
    )

    result = runtime.execute(_dispatch_contract(descriptor))
    assert result == ExecutionResult(0, "build ok", "")
    assert any(call[0][1:3] == ["sandbox", "apply"] for call in runner.calls)
    assert any("sandbox_workspace_extractor" in " ".join(call[0]) for call in runner.calls)
    assert any("sandbox_command_runner.py" in " ".join(call[0]) for call in runner.calls)
    assert any("sandbox_workspace_extractor.py" in " ".join(call[0]) for call in runner.calls)
    assert any(call[0][1:3] == ["sandbox", "delete"] for call in runner.calls)


def test_cli_config_rejects_relative_executable_path():
    with pytest.raises(ValueError, match="absolute, traversal-free"):
        AcaCliConfig(
            subscription_id=SUBSCRIPTION,
            resource_group="rg",
            sandbox_group="grp",
            region="uaenorth",
            executable="aca",
        )


def test_cli_client_fails_closed_when_manifest_schema_has_no_private_disk_id():
    runner = FakeRunner(schema={"properties": {"disk": {"type": "string", "description": "Public preset name"}}})
    client = _client(runner)
    client.verify_disk_image(DISK_ID, DIGEST)
    request = {
        "region": "uaenorth",
        "disk_image_id": DISK_ID,
        "image_digest": DIGEST,
        "cpu_millicores": 250,
        "memory_mib": 512,
        "max_runtime_seconds": 120,
        "egress_policy": {
            "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
            "tds": {"default_action": "Deny", "rules": []},
            "transport": {"default_action": "Deny", "rules": []},
        },
        "vnet_connection_name": None,
        "inbound_ports": [],
        "managed_identity": None,
        "secrets": [],
        "volumes": [],
        "auto_suspend_seconds": None,
    }

    with pytest.raises(AcaSandboxError, match="does not declare a private disk resource ID field"):
        client.create_sandbox(request)
    assert not any(call[0][1:3] == ["sandbox", "apply"] for call in runner.calls)


def test_cli_client_rejects_arbitrary_remote_shell_commands():
    client = _client(FakeRunner())
    with pytest.raises(AcaSandboxError, match="fixed argv-only sandbox command runner"):
        client.execute("sandbox-123", "python -V", timeout_seconds=60)


def _dispatch_contract(descriptor):
    now = datetime.now(timezone.utc)
    return {
        "schema_version": 1,
        "dispatch_id": str(uuid.uuid4()),
        "attempt_id": str(uuid.uuid4()),
        "project_id": "runtime-project",
        "work_item_id": str(uuid.uuid4()),
        "work_item_version": 0,
        "worker_id": "worker-1",
        "role": "implementer",
        "task_digest": "d" * 64,
        "policy_digest": "e" * 64,
        "approval_ids": [str(uuid.uuid4())],
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
        "capabilities": {
            "filesystem": {"read_paths": ["main.py"], "write_paths": ["main.py"]},
            "process": {"allowed_argv": [["python", "-V"]], "max_processes": 4},
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": {
            "wall_seconds": 60,
            "cpu_seconds": 30,
            "memory_mb": 512,
            "max_output_bytes": 65536,
        },
        "workspace": descriptor,
    }
