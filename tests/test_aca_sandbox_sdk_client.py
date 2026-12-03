from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from software_factory.aca_sandbox_runtime import AcaSandboxError, AcaSandboxSpec
from software_factory.aca_sandbox_sdk_client import AcaSandboxSdkClient, _argv_runner_script, _manifest_script, _workspace_file_script
from software_factory.artifacts import ArtifactStore
from software_factory.workspace import WorkspaceSnapshotBuilder


DIGEST = "sha256:" + "a" * 64
RESOURCE_ID = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/grp/diskImages/worker"
REPOSITORY = "Ahmeddakhli/TransitX"
REVISION = "b" * 40


class FakeSandbox:
    def __init__(self, sandbox_id="sandbox-1", *, policy=None):
        self.sandbox_id = sandbox_id
        self.status = SimpleNamespace(state="Running")
        self.policy = policy or {
            "http": {"default_action": "Allow", "traffic_inspection": "None", "rules": [{"host": "*"}]},
            "tds": {"default_action": "Allow", "rules": [{"port": 1433}]},
            "transport_rules": {"default_action": "Allow", "rules": [{"port": 443}]},
        }
        self.files = {}
        self.directories = set()
        self.commands = []
        self.build_archive = b""
        self.deleted = False

    def get_egress_policy(self):
        return self.policy

    def set_egress_policy(self, policy):
        self.policy = policy

    def mkdir(self, path):
        self.directories.add(path)

    def write_file(self, path, content):
        self.files[path] = content

    def read_file(self, path):
        assert path == "/run/sf-private/software-factory-build-output.tar.gz"
        return self.build_archive

    def exec(self, command):
        self.commands.append(command)
        if "printf worker-ready" in command:
            return SimpleNamespace(exit_code=0, stdout="worker-ready", stderr="")
        if "SF_ARGV_RUNNER_V1" in command:
            return SimpleNamespace(
                exit_code=0,
                stdout=json.dumps({
                    "exit_code": 0,
                    "timed_out": False,
                    "output_exceeded": False,
                    "stdout_base64": base64.b64encode(b"argv-ok").decode("ascii"),
                    "stderr_base64": "",
                }),
                stderr="",
            )
        if "base64.b64decode" in command:
            return SimpleNamespace(
                exit_code=0,
                stdout=json.dumps({
                    "manifest_digest": "c" * 64,
                    "file_count": 1,
                    "archive_size_bytes": len(self.build_archive),
                }),
                stderr="",
            )
        return SimpleNamespace(exit_code=0, stdout="command-output", stderr="")

    def delete(self):
        self.deleted = True


class FakeGroupClient:
    def __init__(self, sandbox):
        self.sandbox = sandbox
        self.create_kwargs = None

    def get_disk_image(self, disk_id):
        assert disk_id == RESOURCE_ID
        return SimpleNamespace(
            status=SimpleNamespace(state="Ready"),
            image=SimpleNamespace(base=f"ghcr.io/example/factory@{DIGEST}"),
        )

    def begin_create_sandbox(self, **kwargs):
        self.create_kwargs = kwargs
        return SimpleNamespace(result=lambda timeout: self.sandbox)

    def get_sandbox_client(self, sandbox_id):
        assert sandbox_id == self.sandbox.sandbox_id
        return self.sandbox

    def list_sandboxes(self):
        return [] if self.sandbox.deleted else [self.sandbox]


def _spec():
    return AcaSandboxSpec(
        region="uaenorth",
        disk_image_id=RESOURCE_ID,
        image_digest=DIGEST,
        cpu_millicores=1000,
        memory_mib=2048,
        max_runtime_seconds=120,
    )


def _workspace(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "app.php").write_text("<?php echo 'not executed';", encoding="utf-8")
    executable = root / "build.sh"
    executable.write_text("#!/bin/sh\necho build\n", encoding="utf-8")
    executable.chmod(0o755)
    store = ArtifactStore(tmp_path / "artifacts")
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=tmp_path).build(
        root,
        source_revision=REVISION,
        source_repository=REPOSITORY,
    )
    return store.get_bytes(snapshot.artifact_digest), snapshot.to_dispatch_descriptor()


def test_sdk_client_verifies_digest_pinned_ready_image():
    sandbox = FakeSandbox()
    client = AcaSandboxSdkClient(FakeGroupClient(sandbox), spec=_spec())
    assert client.verify_disk_image(RESOURCE_ID, DIGEST) is True
    assert client.verify_disk_image(RESOURCE_ID, "sha256:" + "d" * 64) is False


def test_sdk_client_creates_sandbox_and_applies_all_deny_egress_sections():
    sandbox = FakeSandbox()
    group = FakeGroupClient(sandbox)
    client = AcaSandboxSdkClient(group, spec=_spec())

    sandbox_id = client.create_sandbox(_spec().create_request)

    assert sandbox_id == "sandbox-1"
    assert group.create_kwargs["disk_id"] == RESOURCE_ID
    assert group.create_kwargs["ports"] == []
    assert group.create_kwargs["auto_suspend_seconds"] is None
    assert client.get_sandbox_state(sandbox_id) == "Running"
    assert client.get_effective_egress_policy(sandbox_id) == _spec().expected_egress_policy


def test_sdk_client_cleans_up_if_complete_egress_policy_cannot_be_applied():
    sandbox = FakeSandbox(policy={"http": {}, "tds": {}})
    group = FakeGroupClient(sandbox)
    client = AcaSandboxSdkClient(group, spec=_spec())

    with pytest.raises(AcaSandboxError, match="complete HTTP/TDS/transport"):
        client.create_sandbox(_spec().create_request)

    assert sandbox.deleted is True
    assert group.list_sandboxes() == []


def test_sdk_client_transfers_only_verified_workspace_files_without_execution(tmp_path):
    archive, descriptor = _workspace(tmp_path)
    sandbox = FakeSandbox()
    client = AcaSandboxSdkClient(FakeGroupClient(sandbox), spec=_spec())
    client._sandboxes[sandbox.sandbox_id] = sandbox

    result = client.transfer_workspace(sandbox.sandbox_id, archive, descriptor)

    assert result.archive_digest == descriptor["artifact_digest"]
    assert result.manifest_digest == descriptor["manifest_digest"]
    assert result.file_count == descriptor["file_count"]
    assert sandbox.files["/workspace/app.php"] == b"<?php echo 'not executed';"
    assert sandbox.files["/workspace/build.sh"] == b"#!/bin/sh\necho build\n"
    assert 'test "$(id -u)" = "10001"' in sandbox.commands[0]
    assert "getcap /opt/software-factory/supervisor/setpriv" in sandbox.commands[0]
    assert "/run/sf-private" in sandbox.commands[1]
    assert sandbox.commands[2] == "mkdir -p -- /workspace /workspace/__software_factory__"
    assert sandbox.commands[3] == "/opt/software-factory/supervisor/chown -R 10001:10002 /workspace"
    assert sandbox.commands[4] == "chmod 2770 -- /workspace /workspace/__software_factory__"
    assert sandbox.commands[5] == "chmod 0660 -- /workspace/__software_factory__/manifest.json /workspace/app.php"
    assert sandbox.commands[6] == "chmod 0770 -- /workspace/build.sh"


def test_sdk_client_executes_only_inside_sandbox_with_bounded_timeout():
    sandbox = FakeSandbox()
    client = AcaSandboxSdkClient(FakeGroupClient(sandbox), spec=_spec())
    client._sandboxes[sandbox.sandbox_id] = sandbox

    result = client.execute(sandbox.sandbox_id, "phpunit --testsuite Unit", timeout_seconds=60, cpu_seconds=30)

    assert result.exit_code == 0
    assert result.stdout == "argv-ok"
    assert 'test "$(id -u)" = "10001"' in sandbox.commands[0]
    assert "getcap /opt/software-factory/supervisor/setpriv" in sandbox.commands[0]
    assert "SF_ARGV_RUNNER_V1" in sandbox.commands[1]
    assert "prlimit --cpu=30:30" in sandbox.commands[1]
    assert "--nproc=256:256" in sandbox.commands[1]
    assert "--nofile=512:512" in sandbox.commands[1]
    assert "--fsize=209715200:209715200" in sandbox.commands[1]
    assert "/opt/software-factory/supervisor/setpriv --reuid=65534 --regid=10002 --clear-groups --no-new-privs --" in sandbox.commands[1]
    assert "env -i HOME=/tmp/sf-nobody-home USER=nobody LOGNAME=nobody" in sandbox.commands[1]
    assert "su -s /bin/bash nobody" not in sandbox.commands[1]
    with pytest.raises(ValueError, match="immutable sandbox limit"):
        client.execute(sandbox.sandbox_id, "echo unsafe", timeout_seconds=121)


def test_sdk_client_collects_build_output_with_source_provenance(tmp_path):
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<h1>Preview</h1>", encoding="utf-8")
    store = ArtifactStore(tmp_path / "build-artifacts")
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=tmp_path).build(
        build,
        source_revision=REVISION,
        source_repository=REPOSITORY,
    )
    archive = store.get_bytes(snapshot.artifact_digest)
    sandbox = FakeSandbox()
    sandbox.build_archive = archive
    group = FakeGroupClient(sandbox)
    client = AcaSandboxSdkClient(group, spec=_spec())
    client._sandboxes[sandbox.sandbox_id] = sandbox

    result = client.collect_build_output(
        sandbox.sandbox_id,
        "dist",
        source_repository=REPOSITORY,
        source_revision=REVISION,
    )

    assert result.archive_bytes == archive
    assert result.file_count == snapshot.file_count
    assert result.source_repository == REPOSITORY
    assert result.source_revision == REVISION
    assert 'test "$(id -u)" = "10001"' in sandbox.commands[0]
    assert "getcap /opt/software-factory/supervisor/setpriv" in sandbox.commands[0]
    assert "base64.b64decode" in sandbox.commands[2]
    assert "timeout --signal=TERM" in sandbox.commands[2]
    assert "su -s /bin/bash nobody" not in sandbox.commands[2]



def test_sandbox_build_collector_creates_a_manifest_verified_archive(tmp_path):
    workspace = tmp_path / "workspace"
    output = workspace / "dist"
    output.mkdir(parents=True)
    (output / "index.html").write_text("<h1>Preview</h1>", encoding="utf-8")
    archive_path = tmp_path / "build-output.tar.gz"
    payload = {
        "directory": "dist",
        "source_repository": REPOSITORY,
        "source_revision": REVISION,
        "archive_path": str(archive_path),
    }
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    script_path = tmp_path / "collector.py"
    script_source = _manifest_script().replace('workspace = "/workspace"', f"workspace = {str(workspace)!r}").replace(
        'archive_path = "/run/sf-private/software-factory-build-output.tar.gz"',
        f"archive_path = {str(archive_path)!r}",
    )
    script_path.write_text(script_source, encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(script_path), encoded],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert completed.returncode == 0, completed.stderr
    metadata = json.loads(completed.stdout)
    archive_bytes = archive_path.read_bytes()
    from software_factory.workspace_extract import safe_extract_workspace_archive

    extracted = tmp_path / "verified"
    result = safe_extract_workspace_archive(
        archive_bytes,
        extracted,
        expected_archive_digest=hashlib.sha256(archive_bytes).hexdigest(),
        expected_manifest_digest=metadata["manifest_digest"],
        expected_source_repository=REPOSITORY,
        expected_source_revision=REVISION,
    )
    assert metadata["file_count"] == 1
    assert result.file_count == 1
    assert (extracted / "index.html").read_text(encoding="utf-8") == "<h1>Preview</h1>"



def test_workspace_file_helper_uses_no_follow_and_descriptor_relative_paths(tmp_path):
    workspace = tmp_path / "workspace"
    source = workspace / "src"
    source.mkdir(parents=True)
    (source / "readme.txt").write_text("read-safe", encoding="utf-8")
    script_path = tmp_path / "file-helper.py"
    temp_file = Path("/tmp") / f".sf-tool-write-{uuid.uuid4().hex}"
    script_source = _workspace_file_script().replace('workspace = "/workspace"', f"workspace = {str(workspace)!r}").replace(
        'temp_path = "/run/sf-private/tool-write-payload"',
        f"temp_path = {str(temp_file)!r}",
    )
    script_path.write_text(script_source, encoding="utf-8")

    def invoke(payload):
        encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
        return subprocess.run(
            [sys.executable, str(script_path), encoded],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )

    read_result = invoke({
        "operation": "read",
        "path": "src/readme.txt",
        "max_bytes": 512 * 1024,
    })
    assert read_result.returncode == 0, read_result.stderr
    read_metadata = json.loads(read_result.stdout)
    assert base64.b64decode(read_metadata["content_base64"]) == b"read-safe"

    payload = b"write-safe"
    temp_file.write_bytes(payload)
    write_result = invoke({
        "operation": "write",
        "path": "src/new.txt",
        "sha256": hashlib.sha256(payload).hexdigest(),
        "max_bytes": 1024 * 1024,
        "owner_uid": os.getuid(),
        "owner_gid": os.getgid(),
        "temp_owner_uid": os.getuid(),
    })
    assert write_result.returncode == 0, write_result.stderr
    assert (source / "new.txt").read_bytes() == payload
    assert not temp_file.exists()

    outside = tmp_path / "outside.txt"
    outside.write_text("must-not-change", encoding="utf-8")
    (source / "link.txt").symlink_to(outside)
    rejected_read = invoke({
        "operation": "read",
        "path": "src/link.txt",
        "max_bytes": 512 * 1024,
    })
    assert rejected_read.returncode != 0

    replacement = b"must-not-write"
    replacement_file = temp_file
    replacement_file.write_bytes(replacement)
    rejected_write = invoke({
        "operation": "write",
        "path": "src/link.txt",
        "sha256": hashlib.sha256(replacement).hexdigest(),
        "max_bytes": 1024 * 1024,
        "owner_uid": os.getuid(),
        "owner_gid": os.getgid(),
        "temp_owner_uid": os.getuid(),
    })
    assert rejected_write.returncode != 0
    assert outside.read_text(encoding="utf-8") == "must-not-change"
    replacement_file.unlink(missing_ok=True)



def test_sdk_client_executes_only_exact_argv_allowlist():
    sandbox = FakeSandbox()
    client = AcaSandboxSdkClient(FakeGroupClient(sandbox), spec=_spec())
    client._sandboxes[sandbox.sandbox_id] = sandbox
    argv = ["python", "-m", "pytest"]
    result = client.execute_argv(
        sandbox.sandbox_id,
        argv,
        allowed_argv=[argv],
        timeout_seconds=60,
        cpu_seconds=30,
        max_output_bytes=1024,
    )
    assert result.stdout == "argv-ok"
    with pytest.raises(ValueError, match="exact dispatch allowlist"):
        client.execute_argv(
            sandbox.sandbox_id,
            ["python", "-c", "print('not-allowed')"],
            allowed_argv=[argv],
            timeout_seconds=60,
            cpu_seconds=30,
            max_output_bytes=1024,
        )


def test_shell_free_argv_runner_bounds_execution_time_and_output(tmp_path):
    script_path = tmp_path / "argv-runner.py"
    script_source = _argv_runner_script().replace('cwd="/workspace"', f"cwd={str(tmp_path)!r}")
    script_path.write_text(script_source, encoding="utf-8")

    def invoke(argv, *, timeout_seconds=5, max_output_bytes=1024):
        payload = base64.b64encode(json.dumps({
            "argv": argv,
            "allowed_argv": [argv],
            "timeout_seconds": timeout_seconds,
            "max_output_bytes": max_output_bytes,
        }).encode("utf-8")).decode("ascii")
        return subprocess.run(
            [sys.executable, str(script_path), payload, "SF_ARGV_RUNNER_V1"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )

    safe = invoke([sys.executable, "-c", "print('safe-output')"])
    assert safe.returncode == 0, safe.stderr
    safe_metadata = json.loads(safe.stdout)
    assert base64.b64decode(safe_metadata["stdout_base64"]) == b"safe-output\n"
    assert safe_metadata["exit_code"] == 0
    assert safe_metadata["timed_out"] is False
    assert safe_metadata["output_exceeded"] is False

    overflow = invoke(
        [sys.executable, "-c", "print('x' * 5000)"],
        max_output_bytes=100,
    )
    overflow_metadata = json.loads(overflow.stdout)
    assert overflow_metadata["output_exceeded"] is True
    assert len(base64.b64decode(overflow_metadata["stdout_base64"])) <= 100

    timed_out = invoke(
        [sys.executable, "-c", "import time; time.sleep(2)"],
        timeout_seconds=1,
    )
    timeout_metadata = json.loads(timed_out.stdout)
    assert timeout_metadata["timed_out"] is True
    assert timeout_metadata["exit_code"] == 124
