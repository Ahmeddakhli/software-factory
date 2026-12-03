from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from software_factory.aca_sandbox_runtime import (
    AcaSandboxError,
    AcaSandboxSpec,
    BuildArtifactTransferResult,
)
from software_factory.aca_sandbox_sdk_client import AcaSandboxSDKClient


SUBSCRIPTION = "subscription-123"
RESOURCE_GROUP = "factory-rg"
SANDBOX_GROUP = "factory-workers"
REGION = "uaenorth"
DISK_IMAGE_ID = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}/"
    f"providers/Microsoft.App/sandboxGroups/{SANDBOX_GROUP}/diskImages/worker"
)
IMAGE_DIGEST = "sha256:" + "a" * 64
SOURCE_REPOSITORY = "Ahmeddakhli/TransitX"
SOURCE_REVISION = "b" * 40


class Poller:
    def __init__(self, callback):
        self.callback = callback

    def result(self, timeout=None):
        return self.callback()


class FakeSandbox:
    def __init__(self, *, force_open_egress=False, exec_responses=None, build_archive=b"build-archive"):
        self.id = "sandbox-123"
        self.force_open_egress = force_open_egress
        self.policy = {
            "http": {"default_action": "Allow", "traffic_inspection": "None", "rules": ["allow"]},
            "tds": {"default_action": "Allow", "rules": ["allow"]},
            "transport_rules": {"default_action": "Allow", "rules": ["allow"]},
        }
        self.exec_responses = list(exec_responses or [])
        self.build_archive = build_archive
        self.commands = []
        self.files = {}
        self.directories = []

    def get(self):
        return SimpleNamespace(status="Running")

    def get_egress_policy(self):
        return self.policy

    def set_egress_policy(self, policy):
        self.policy = policy
        if self.force_open_egress:
            self.policy["http"]["default_action"] = "Allow"

    def exec(self, command):
        self.commands.append(command)
        if not self.exec_responses:
            return SimpleNamespace(exit_code=0, stdout="", stderr="")
        return self.exec_responses.pop(0)

    def mkdir(self, path):
        self.directories.append(path)

    def write_file(self, path, data, create_dirs=False):
        self.files[path] = data

    def read_file(self, path):
        assert path.endswith("/output.tar.gz")
        return self.build_archive


def _tempdir_response(prefix):
    return SimpleNamespace(
        exit_code=0,
        stdout=json.dumps({"path": f"/home/sfproject/{prefix}test", "home": "/home/sfproject", "mode": 0o700, "home_mode": 0o700, "home_uid": 10001, "home_gid": 10001}),
        stderr="",
    )


class FakeGroupClient:
    def __init__(self, sandbox=None, *, remove_on_delete=True):
        self.sandbox = sandbox
        self.remove_on_delete = remove_on_delete
        self.create_kwargs = None
        self.deleted = False

    def get_disk_image(self, disk_image_id):
        assert disk_image_id == DISK_IMAGE_ID
        return SimpleNamespace(
            status="Ready",
            image=SimpleNamespace(base=f"registry.example/worker@{IMAGE_DIGEST}"),
        )

    def begin_create_sandbox(self, **kwargs):
        self.create_kwargs = kwargs
        self.sandbox = self.sandbox or FakeSandbox()
        return Poller(lambda: self.sandbox)

    def begin_delete_sandbox(self, sandbox_id):
        assert sandbox_id == "sandbox-123"

        def delete():
            self.deleted = True
            if self.remove_on_delete:
                self.sandbox = None
            return None

        return Poller(delete)

    def list_sandboxes(self):
        return [] if self.sandbox is None else [self.sandbox]

    def close(self):
        return None


def _client(sandbox=None, *, remove_on_delete=True):
    group = FakeGroupClient(sandbox, remove_on_delete=remove_on_delete)
    client = AcaSandboxSDKClient(
        group,
        region=REGION,
        subscription_id=SUBSCRIPTION,
        resource_group=RESOURCE_GROUP,
        sandbox_group=SANDBOX_GROUP,
    )
    return client, group


def _spec():
    return AcaSandboxSpec(
        region=REGION,
        disk_image_id=DISK_IMAGE_ID,
        image_digest=IMAGE_DIGEST,
        cpu_millicores=250,
        memory_mib=512,
    )


def test_sdk_adapter_verifies_image_creates_deny_all_sandbox_and_transfers_workspace():
    archive = b"workspace-archive"
    digest = hashlib.sha256(archive).hexdigest()
    transfer = {
        "archive_digest": digest,
        "manifest_digest": "c" * 64,
        "file_count": 2,
        "source_repository": SOURCE_REPOSITORY,
        "source_revision": SOURCE_REVISION,
    }
    sandbox = FakeSandbox(exec_responses=[
        SimpleNamespace(exit_code=0, stdout="", stderr=""),
        _tempdir_response("sf-workspace-"),
        SimpleNamespace(exit_code=0, stdout=json.dumps(transfer), stderr=""),
    ])
    client, group = _client(sandbox)
    spec = _spec()

    assert client.verify_disk_image(DISK_IMAGE_ID, IMAGE_DIGEST) is True
    sandbox_id = client.create_sandbox(spec.create_request)

    assert sandbox_id == "sandbox-123"
    assert group.create_kwargs["disk_id"] == DISK_IMAGE_ID
    assert group.create_kwargs["cpu"] == "250m"
    assert group.create_kwargs["memory"] == "512Mi"
    assert group.create_kwargs["ports"] == []
    assert "pwd.getpwnam" in sandbox.commands[0]
    assert "os.geteuid()" in sandbox.commands[0]
    assert "10001" in sandbox.commands[0]
    assert "setpriv" in sandbox.commands[0]
    assert client.get_sandbox_state(sandbox_id) == "Running"
    assert client.get_effective_egress_policy(sandbox_id) == spec.expected_egress_policy

    descriptor = {
        "artifact_digest": digest,
        "manifest_digest": "c" * 64,
        "file_count": 2,
        "source_repository": SOURCE_REPOSITORY,
        "source_revision": SOURCE_REVISION,
    }
    result = client.transfer_workspace(sandbox_id, archive, descriptor)
    assert result.archive_digest == digest
    assert result.file_count == 2
    assert any(path.endswith("workspace.tar.gz") for path in sandbox.files)


def test_sdk_adapter_executes_only_inside_created_sandbox_with_timeout_wrapper():
    sandbox = FakeSandbox(exec_responses=[
        SimpleNamespace(exit_code=0, stdout="", stderr=""),
        SimpleNamespace(exit_code=0, stdout="build complete", stderr=""),
    ])
    client, _ = _client(sandbox)
    sandbox_id = client.create_sandbox(_spec().create_request)

    result = client.execute(sandbox_id, "python -m build", timeout_seconds=42)

    assert result.exit_code == 0
    assert result.stdout == "build complete"
    assert "timeout --signal=TERM --kill-after=5s 42s setpriv" in sandbox.commands[-1]
    assert "--no-new-privs" in sandbox.commands[-1]
    assert "env -i" in sandbox.commands[-1]
    assert "HOME=/home/sfproject" in sandbox.commands[-1]
    assert "--reuid" not in sandbox.commands[-1]
    assert "cd /workspace/project" in sandbox.commands[-1]


def test_sdk_adapter_collects_bounded_build_archive_and_checks_digest():
    archive = b"verified-build-archive"
    metadata = {
        "archive_digest": hashlib.sha256(archive).hexdigest(),
        "manifest_digest": "d" * 64,
        "file_count": 3,
        "source_repository": SOURCE_REPOSITORY,
        "source_revision": SOURCE_REVISION,
        "archive_path": "/tmp/sf-build/output.tar.gz",
        "archive_size_bytes": len(archive),
    }
    sandbox = FakeSandbox(exec_responses=[
        SimpleNamespace(exit_code=0, stdout="", stderr=""),
        _tempdir_response("sf-build-"),
        SimpleNamespace(exit_code=0, stdout=json.dumps(metadata), stderr=""),
    ], build_archive=archive)
    client, _ = _client(sandbox)
    sandbox_id = client.create_sandbox(_spec().create_request)

    result = client.collect_build_output(
        sandbox_id,
        "dist",
        source_repository=SOURCE_REPOSITORY,
        source_revision=SOURCE_REVISION,
    )

    assert isinstance(result, BuildArtifactTransferResult)
    assert result.archive_bytes == archive
    assert result.manifest_digest == "d" * 64
    assert result.file_count == 3


def test_sdk_adapter_rejects_build_archive_digest_mismatch():
    archive = b"changed-archive"
    metadata = {
        "archive_digest": hashlib.sha256(b"original-archive").hexdigest(),
        "manifest_digest": "d" * 64,
        "file_count": 3,
        "source_repository": SOURCE_REPOSITORY,
        "source_revision": SOURCE_REVISION,
        "archive_path": "/tmp/sf-build/output.tar.gz",
        "archive_size_bytes": len(archive),
    }
    sandbox = FakeSandbox(exec_responses=[
        SimpleNamespace(exit_code=0, stdout="", stderr=""),
        _tempdir_response("sf-build-"),
        SimpleNamespace(exit_code=0, stdout=json.dumps(metadata), stderr=""),
    ], build_archive=archive)
    client, _ = _client(sandbox)
    sandbox_id = client.create_sandbox(_spec().create_request)

    with pytest.raises(AcaSandboxError, match="archive digest mismatch"):
        client.collect_build_output(
            sandbox_id,
            "dist",
            source_repository=SOURCE_REPOSITORY,
            source_revision=SOURCE_REVISION,
        )


def test_sdk_adapter_rejects_wrong_image_digest_and_resource_scope():
    client, _ = _client()
    assert client.verify_disk_image(DISK_IMAGE_ID, "sha256:" + "f" * 64) is False
    other = DISK_IMAGE_ID.replace(SUBSCRIPTION, "other-subscription")
    assert client.verify_disk_image(other, IMAGE_DIGEST) is False


def test_sdk_adapter_fails_closed_if_egress_policy_cannot_be_set_and_deletes_sandbox():
    sandbox = FakeSandbox(force_open_egress=True)
    client, group = _client(sandbox)

    with pytest.raises(AcaSandboxError, match="egress policy"):
        client.create_sandbox(_spec().create_request)

    assert group.deleted is True
    assert group.sandbox is None


def test_sdk_adapter_confirms_deletion_in_group_inventory():
    client, group = _client(remove_on_delete=False)
    sandbox_id = client.create_sandbox(_spec().create_request)

    assert client.delete_sandbox(sandbox_id) is False
    assert group.sandbox is not None


@pytest.mark.parametrize("directory", ["../dist", "/dist", ".env", "secrets/output"])
def test_sdk_adapter_rejects_unsafe_build_output_directory(directory):
    client, _ = _client()

    with pytest.raises(ValueError, match="safe relative POSIX path"):
        client.collect_build_output(
            "not-created",
            directory,
            source_repository=SOURCE_REPOSITORY,
            source_revision=SOURCE_REVISION,
        )


def test_sdk_adapter_deletes_sandbox_when_worker_image_preflight_fails():
    sandbox = FakeSandbox(exec_responses=[
        SimpleNamespace(exit_code=1, stdout="", stderr="missing sfproject user"),
    ])
    client, group = _client(sandbox)

    with pytest.raises(AcaSandboxError, match="runtime dependencies"):
        client.create_sandbox(_spec().create_request)

    assert group.deleted is True
    assert group.sandbox is None


def test_sdk_adapter_rejects_public_or_non_private_temp_directory():
    sandbox = FakeSandbox(exec_responses=[
        SimpleNamespace(exit_code=0, stdout="", stderr=""),
        SimpleNamespace(
            exit_code=0,
            stdout=json.dumps({
                "path": "/home/sfproject/sf-workspace-test",
                "home": "/home/sfproject",
                "mode": 0o755,
                "home_mode": 0o700,
                "home_uid": 10001,
                "home_gid": 10001,
            }),
            stderr="",
        ),
    ])
    client, _ = _client(sandbox)
    sandbox_id = client.create_sandbox(_spec().create_request)

    with pytest.raises(AcaSandboxError, match="private temporary directory"):
        client.transfer_workspace(
            sandbox_id,
            b"workspace",
            {
                "artifact_digest": hashlib.sha256(b"workspace").hexdigest(),
                "manifest_digest": "c" * 64,
                "file_count": 1,
                "source_repository": SOURCE_REPOSITORY,
                "source_revision": SOURCE_REVISION,
            },
        )
