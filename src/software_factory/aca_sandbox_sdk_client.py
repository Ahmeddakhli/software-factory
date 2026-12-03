"""Concrete sync Azure Container Apps Sandbox SDK adapter.

The SDK dependency is optional and imported only by :meth:`connect`. This
adapter never provisions a sandbox group, VNet, identity, secret, or volume.
It creates one ephemeral sandbox only after the runtime's external G-A/G-B
qualification gate has passed.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import uuid
from pathlib import PurePosixPath
from typing import Any

from software_factory.aca_sandbox_runtime import (
    AcaSandboxCleanupError,
    AcaSandboxError,
    BuildArtifactTransferResult,
    WorkspaceTransferResult,
)
from software_factory.runtime import ExecutionResult

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RESOURCE_ID = re.compile(
    r"^/subscriptions/(?P<subscription>[^/]+)/resourceGroups/(?P<resource_group>[^/]+)/"
    r"providers/Microsoft\.App/sandboxGroups/(?P<sandbox_group>[^/]+)/diskImages/(?P<image>[^/]+)$",
    re.IGNORECASE,
)
_APPROVED_TIERS = {(250, 512), (500, 1024), (1000, 2048), (2000, 4096), (4000, 8192)}
_MAX_COMMAND_CHARS = 32_768
_MAX_OUTPUT_BYTES = 1_048_576
_MAX_ARCHIVE_BYTES = 25 * 1024 * 1024
_PROTECTED_PATH_PARTS = {
    ".git", ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".docker",
    ".config", ".terraform", "secrets",
}


def _get(value: Any, *path: str, default: Any = None) -> Any:
    current = value
    for part in path:
        if isinstance(current, dict):
            current = current.get(part, default)
        else:
            current = getattr(current, part, default)
        if current is default:
            return default
    return current


def _first(value: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(value, dict) and name in value:
            return value[name]
        if hasattr(value, name):
            return getattr(value, name)
    return default


def _set(value: Any, name: str, item: Any) -> None:
    if value is None:
        raise AcaSandboxError("Azure SDK returned an incomplete egress policy")
    if isinstance(value, dict):
        value[name] = item
    else:
        setattr(value, name, item)


def _enum_name(value: Any) -> str:
    return str(value).split(".")[-1]


def _safe_rule_presence(section: Any) -> list[str]:
    rules = _get(section, "rules", default=[])
    return [] if rules is None or rules == [] or rules == () else ["present"]


def _safe_policy(policy: Any) -> dict[str, Any]:
    http = _get(policy, "http")
    tds = _get(policy, "tds")
    transport = _get(policy, "transport_rules")
    return {
        "http": {
            "default_action": _enum_name(_get(http, "default_action", default="")),
            "traffic_inspection": _enum_name(_get(http, "traffic_inspection", default="")),
            "rules": _safe_rule_presence(http),
        },
        "tds": {
            "default_action": _enum_name(_get(tds, "default_action", default="")),
            "rules": _safe_rule_presence(tds),
        },
        "transport": {
            "default_action": _enum_name(_get(transport, "default_action", default="")),
            "rules": _safe_rule_presence(transport),
        },
    }


def _configure_deny_all(sandbox: Any) -> dict[str, Any]:
    policy = sandbox.get_egress_policy()
    http = _get(policy, "http")
    tds = _get(policy, "tds")
    transport = _get(policy, "transport_rules")
    _set(http, "default_action", "Deny")
    _set(http, "traffic_inspection", "Full")
    _set(http, "rules", [])
    _set(tds, "default_action", "Deny")
    _set(tds, "rules", [])
    _set(transport, "default_action", "Deny")
    _set(transport, "rules", [])
    sandbox.set_egress_policy(policy)
    return _safe_policy(sandbox.get_egress_policy())


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    return str(value)


def _validate_output_directory(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or len(value) > 256:
        raise ValueError("build output directory must be a safe relative POSIX path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or not path.parts
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or any(
            part.lower() in _PROTECTED_PATH_PARTS or part.lower().startswith(".env")
            for part in path.parts
        )
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError("build output directory must be a safe relative POSIX path")
    return value


class AcaSandboxSDKClient:
    """Implements the Factory runtime protocol with the official sync ACA SDK."""

    def __init__(
        self,
        group_client: Any,
        *,
        region: str,
        subscription_id: str,
        resource_group: str,
        sandbox_group: str,
        credential: Any = None,
        owns_credential: bool = False,
    ) -> None:
        for value, label in (
            (region, "region"),
            (subscription_id, "subscription_id"),
            (resource_group, "resource_group"),
            (sandbox_group, "sandbox_group"),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{label} is required")
        if group_client is None:
            raise ValueError("an authenticated SandboxGroupClient is required")
        self.group_client = group_client
        self.region = region.lower()
        self.subscription_id = subscription_id
        self.resource_group = resource_group
        self.sandbox_group = sandbox_group
        self.credential = credential
        self._owns_credential = owns_credential
        self._sandboxes: dict[str, Any] = {}

    @classmethod
    def connect(
        cls,
        *,
        region: str,
        subscription_id: str,
        resource_group: str,
        sandbox_group: str,
    ) -> "AcaSandboxSDKClient":
        """Connect to an existing sandbox group using DefaultAzureCredential.

        This method does not create Azure resources or assign roles. The
        caller must already have the Container Apps SandboxGroup Data Owner
        role on the specified group.
        """
        try:
            from azure.containerapps.sandbox import SandboxGroupClient, endpoint_for_region
            from azure.identity import DefaultAzureCredential
        except ImportError as error:
            raise RuntimeError(
                "Install the optional 'aca-sandbox' dependencies to use the Azure SDK adapter"
            ) from error

        credential = DefaultAzureCredential()
        try:
            group_client = SandboxGroupClient(
                endpoint_for_region(region.lower()),
                credential,
                subscription_id=subscription_id,
                resource_group=resource_group,
                sandbox_group=sandbox_group,
            )
        except Exception:
            credential.close()
            raise
        return cls(
            group_client,
            region=region,
            subscription_id=subscription_id,
            resource_group=resource_group,
            sandbox_group=sandbox_group,
            credential=credential,
            owns_credential=True,
        )

    def close(self) -> None:
        close_group = getattr(self.group_client, "close", None)
        if callable(close_group):
            close_group()
        if self._owns_credential:
            close_credential = getattr(self.credential, "close", None)
            if callable(close_credential):
                close_credential()

    def __enter__(self) -> "AcaSandboxSDKClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def _sandbox(self, sandbox_id: str) -> Any:
        sandbox = self._sandboxes.get(sandbox_id)
        if sandbox is None:
            raise AcaSandboxError("sandbox ID is not owned by this adapter instance")
        return sandbox

    def _scope_matches(self, disk_image_id: str) -> bool:
        match = _RESOURCE_ID.fullmatch(disk_image_id)
        if match is None:
            return False
        expected = {
            "subscription": self.subscription_id,
            "resource_group": self.resource_group,
            "sandbox_group": self.sandbox_group,
        }
        return all(
            match.group(field).casefold() == value.casefold()
            for field, value in expected.items()
        )

    def verify_disk_image(self, disk_image_id: str, expected_digest: str) -> bool:
        if (
            not self._scope_matches(disk_image_id)
            or not isinstance(expected_digest, str)
            or not expected_digest.startswith("sha256:")
            or not _SHA256.fullmatch(expected_digest.removeprefix("sha256:"))
        ):
            return False
        try:
            image = self.group_client.get_disk_image(disk_image_id)
            status = _enum_name(_first(image, "status", "state", default=""))
            base = _get(image, "image", "base", default="")
            return (
                status.casefold() == "ready"
                and isinstance(base, str)
                and base.endswith("@" + expected_digest)
            )
        except Exception:
            return False

    def create_sandbox(self, create_request: dict[str, Any]) -> str:
        expected_keys = {
            "region", "disk_image_id", "image_digest", "cpu_millicores",
            "memory_mib", "max_runtime_seconds", "egress_policy",
            "vnet_connection_name", "inbound_ports", "managed_identity",
            "secrets", "volumes", "auto_suspend_seconds",
        }
        if not isinstance(create_request, dict) or set(create_request) != expected_keys:
            raise ValueError("ACA sandbox create request schema is invalid")
        if (
            create_request["region"] != self.region
            or not self._scope_matches(create_request["disk_image_id"])
            or type(create_request["cpu_millicores"]) is not int
            or type(create_request["memory_mib"]) is not int
            or (create_request["cpu_millicores"], create_request["memory_mib"]) not in _APPROVED_TIERS
            or type(create_request["max_runtime_seconds"]) is not int
            or not 1 <= create_request["max_runtime_seconds"] <= 600
            or not isinstance(create_request["image_digest"], str)
            or not create_request["image_digest"].startswith("sha256:")
            or not _SHA256.fullmatch(create_request["image_digest"].removeprefix("sha256:"))
            or self.verify_disk_image(create_request["disk_image_id"], create_request["image_digest"]) is not True
            or create_request["egress_policy"] != {
                "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
                "tds": {"default_action": "Deny", "rules": []},
                "transport": {"default_action": "Deny", "rules": []},
            }
            or create_request["vnet_connection_name"] is not None
            or create_request["inbound_ports"] != []
            or create_request["managed_identity"] is not None
            or create_request["secrets"] != []
            or create_request["volumes"] != []
            or create_request["auto_suspend_seconds"] is not None
        ):
            raise ValueError("ACA sandbox create request violates the isolated pilot policy")

        run_id = uuid.uuid4().hex
        try:
            poller = self.group_client.begin_create_sandbox(
                disk_id=create_request["disk_image_id"],
                cpu=f"{create_request['cpu_millicores']}m",
                memory=f"{create_request['memory_mib']}Mi",
                labels={"factory-purpose": "project-worker", "factory-run": run_id},
                entrypoint=["python3", "-c"],
                cmd=["import time; time.sleep(600)"],
                ports=[],
            )
            sandbox = poller.result(timeout=300)
            sandbox_id = _first(sandbox, "id", "sandbox_id", default=None)
            if not isinstance(sandbox_id, str) or not sandbox_id:
                raise AcaSandboxError("Azure did not return a sandbox identifier")
            self._sandboxes[sandbox_id] = sandbox

            effective = _configure_deny_all(sandbox)
            if effective != create_request["egress_policy"]:
                raise AcaSandboxError("Azure sandbox did not apply exact deny-by-default egress policy")

            preflight = self._exec(
                sandbox,
                "python3 -I -c 'import os,pwd,shutil,stat; "
                "u=pwd.getpwnam(\"sfproject\"); "
                "assert os.geteuid() == u.pw_uid == 10001 and os.getegid() == u.pw_gid == 10001; "
                "assert shutil.which(\"setpriv\") and shutil.which(\"timeout\"); "
                "assert not shutil.which(\"sudo\"); "
                "home_stat=os.stat(u.pw_dir, follow_symlinks=False); "
                "assert stat.S_IMODE(home_stat.st_mode) == 0o700 and home_stat.st_uid == u.pw_uid and home_stat.st_gid == u.pw_gid; "
                "workspace_stat=os.stat(\"/workspace\", follow_symlinks=False); "
                "assert stat.S_ISDIR(workspace_stat.st_mode) and workspace_stat.st_uid == u.pw_uid and workspace_stat.st_gid == u.pw_gid; "
                "status=open(\"/proc/self/status\", encoding=\"ascii\").read().splitlines(); "
                "caps={line.split()[0]: int(line.split()[1],16) for line in status if line.startswith((\"CapEff:\",\"CapPrm:\"))}; "
                "assert caps.get(\"CapEff:\") == 0 and caps.get(\"CapPrm:\") == 0; "
                "assert next(line.split()[1] for line in status if line.startswith(\"NoNewPrivs:\")) == \"1\"; "
                "import software_factory.workspace_extract, software_factory.workspace, software_factory.artifacts'",
                timeout_seconds=15,
            )
            if preflight.exit_code != 0:
                raise AcaSandboxError("pinned Worker image lacks required Factory runtime dependencies")
            return sandbox_id
        except Exception as error:
            sandbox_id = locals().get("sandbox_id")
            if isinstance(sandbox_id, str) and sandbox_id:
                try:
                    if self.delete_sandbox(sandbox_id) is not True:
                        raise AcaSandboxCleanupError("failed to delete a sandbox after create/preflight failure")
                except AcaSandboxCleanupError:
                    raise
                except Exception as cleanup_error:
                    raise AcaSandboxCleanupError("failed to clean up sandbox after create/preflight failure") from cleanup_error
            if isinstance(error, AcaSandboxError):
                raise
            raise AcaSandboxError("Azure sandbox creation or preflight failed") from error

    def get_sandbox_state(self, sandbox_id: str) -> str:
        try:
            detail = self._sandbox(sandbox_id).get()
            return _enum_name(_first(detail, "status", "state", default=""))
        except AcaSandboxError:
            raise
        except Exception as error:
            raise AcaSandboxError("Azure sandbox state readback failed") from error

    def get_effective_egress_policy(self, sandbox_id: str) -> dict[str, Any]:
        try:
            return _safe_policy(self._sandbox(sandbox_id).get_egress_policy())
        except AcaSandboxError:
            raise
        except Exception as error:
            raise AcaSandboxError("Azure sandbox egress policy readback failed") from error

    def _run_wrapped(self, sandbox: Any, wrapped: str) -> ExecutionResult:
        try:
            response = sandbox.exec(wrapped)
        except Exception as error:
            raise AcaSandboxError("Azure sandbox command transport failed") from error
        exit_code = _first(response, "exit_code", "returncode", default=None)
        if type(exit_code) is not int:
            raise AcaSandboxError("Azure sandbox returned no valid exit code")
        stdout = _as_text(_get(response, "stdout", default=""))
        stderr = _as_text(_get(response, "stderr", default=""))
        if len(stdout.encode("utf-8")) > _MAX_OUTPUT_BYTES or len(stderr.encode("utf-8")) > _MAX_OUTPUT_BYTES:
            raise AcaSandboxError("Azure sandbox command output exceeded the bounded capture limit")
        return ExecutionResult(exit_code, stdout, stderr)

    def _validate_command(self, command: str, timeout_seconds: int) -> None:
        if not isinstance(command, str) or not command.strip() or len(command) > _MAX_COMMAND_CHARS:
            raise ValueError("sandbox command must be a bounded non-empty string")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 600:
            raise ValueError("sandbox command timeout must be between 1 and 600 seconds")

    def _exec(self, sandbox: Any, command: str, *, timeout_seconds: int) -> ExecutionResult:
        self._validate_command(command, timeout_seconds)
        wrapped = shlex.join([
            "timeout", "--signal=TERM", "--kill-after=5s",
            f"{timeout_seconds}s", "setpriv", "--no-new-privs", "--",
            "env", "-i", "HOME=/home/sfproject", "USER=sfproject",
            "LOGNAME=sfproject", "PATH=/usr/local/bin:/usr/bin:/bin",
            "TMPDIR=/home/sfproject/.tmp", "sh", "-c", command,
        ])
        return self._run_wrapped(sandbox, wrapped)

    def _exec_project(self, sandbox: Any, command: str, *, timeout_seconds: int) -> ExecutionResult:
        self._validate_command(command, timeout_seconds)
        project_command = f"cd /workspace/project && {command}"
        wrapped = shlex.join([
            "timeout", "--signal=TERM", "--kill-after=5s",
            f"{timeout_seconds}s", "setpriv", "--no-new-privs", "--",
            "env", "-i", "HOME=/home/sfproject", "USER=sfproject",
            "LOGNAME=sfproject", "PATH=/usr/local/bin:/usr/bin:/bin",
            "TMPDIR=/home/sfproject/.tmp", "sh", "-c", project_command,
        ])
        return self._run_wrapped(sandbox, wrapped)

    def _python_json(self, sandbox: Any, script: str, *, timeout_seconds: int = 60) -> dict[str, Any]:
        command = shlex.join(["python3", "-I", "-c", script])
        result = self._exec(sandbox, command, timeout_seconds=timeout_seconds)
        if result.exit_code != 0:
            raise AcaSandboxError("trusted sandbox helper command failed")
        if len(result.stdout.encode("utf-8")) > 32 * 1024:
            raise AcaSandboxError("trusted sandbox helper response exceeded 32 KiB")
        try:
            value = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise AcaSandboxError("trusted sandbox helper returned invalid JSON") from error
        if not isinstance(value, dict):
            raise AcaSandboxError("trusted sandbox helper response must be a JSON object")
        return value

    def _create_private_tempdir(self, sandbox: Any, *, prefix: str) -> str:
        if prefix not in {"sf-workspace-", "sf-build-"}:
            raise ValueError("unsupported Factory temporary directory prefix")
        script = chr(10).join([
            "import json, os, stat, tempfile",
            "from pathlib import Path",
            "home=str(Path.home())",
            f"path=tempfile.mkdtemp(prefix={prefix!r}, dir=home)",
            "mode=stat.S_IMODE(os.stat(path, follow_symlinks=False).st_mode)",
            "home_stat=os.stat(home, follow_symlinks=False)",
            "home_mode=stat.S_IMODE(home_stat.st_mode)",
            "print(json.dumps({'path': path, 'home': home, 'mode': mode, 'home_mode': home_mode, 'home_uid': home_stat.st_uid, 'home_gid': home_stat.st_gid}, sort_keys=True))",
        ])
        result = self._python_json(sandbox, script, timeout_seconds=15)
        path = result.get("path")
        home = result.get("home")
        if (
            not isinstance(path, str)
            or not isinstance(home, str)
            or not home.startswith("/")
            or PurePosixPath(home).as_posix() != home
            or PurePosixPath(path).parent != PurePosixPath(home)
            or not PurePosixPath(path).name.startswith(prefix)
            or len(PurePosixPath(path).name) <= len(prefix)
            or result.get("mode") != 0o700
            or type(result.get("home_mode")) is not int
            or result["home_mode"] & 0o077
            or result.get("home_uid") != os.geteuid()
            or result.get("home_gid") != os.getegid()
        ):
            raise AcaSandboxError("sandbox failed to create a private temporary directory")
        return path

    def transfer_workspace(
        self,
        sandbox_id: str,
        archive: bytes,
        descriptor: dict[str, Any],
    ) -> WorkspaceTransferResult:
        sandbox = self._sandbox(sandbox_id)
        if not isinstance(archive, bytes) or not archive or len(archive) > _MAX_ARCHIVE_BYTES:
            raise AcaSandboxError("workspace archive is empty or exceeds the transfer limit")
        digest = hashlib.sha256(archive).hexdigest()
        if (
            not isinstance(descriptor, dict)
            or descriptor.get("artifact_digest") != digest
            or not isinstance(descriptor.get("manifest_digest"), str)
            or not _SHA256.fullmatch(descriptor["manifest_digest"])
            or not isinstance(descriptor.get("source_repository"), str)
            or not isinstance(descriptor.get("source_revision"), str)
            or type(descriptor.get("file_count")) is not int
        ):
            raise AcaSandboxError("workspace transfer descriptor is invalid")

        workdir = self._create_private_tempdir(sandbox, prefix="sf-workspace-")
        archive_path = f"{workdir}/workspace.tar.gz"
        sandbox.write_file(archive_path, archive)
        config = {
            "archive_path": archive_path,
            "destination": "/workspace/project",
            "artifact_digest": digest,
            "manifest_digest": descriptor["manifest_digest"],
            "source_repository": descriptor["source_repository"],
            "source_revision": descriptor["source_revision"],
        }
        script = chr(10).join([
            "import json",
            "from pathlib import Path",
            "from software_factory.workspace_extract import safe_extract_workspace_archive",
            f"cfg=json.loads({json.dumps(json.dumps(config))})",
            "Path('/workspace').mkdir(parents=True, exist_ok=True)",
            "archive=Path(cfg['archive_path']).read_bytes()",
            "result=safe_extract_workspace_archive(",
            "    archive, Path(cfg['destination']),",
            "    expected_archive_digest=cfg['artifact_digest'],",
            "    expected_manifest_digest=cfg['manifest_digest'],",
            "    expected_source_repository=cfg['source_repository'],",
            "    expected_source_revision=cfg['source_revision'],",
            ")",
            "print(json.dumps({",
            "    'archive_digest': cfg['artifact_digest'],",
            "    'manifest_digest': result.manifest_digest,",
            "    'file_count': result.file_count,",
            "    'source_repository': result.source_repository,",
            "    'source_revision': result.source_revision,",
            "}, sort_keys=True))",
        ])
        evidence = self._python_json(sandbox, script)
        try:
            return WorkspaceTransferResult(
                archive_digest=evidence["archive_digest"],
                manifest_digest=evidence["manifest_digest"],
                file_count=evidence["file_count"],
                source_repository=evidence["source_repository"],
                source_revision=evidence["source_revision"],
            )
        except (KeyError, TypeError, ValueError) as error:
            raise AcaSandboxError("sandbox workspace extraction evidence is invalid") from error

    def execute(self, sandbox_id: str, command: str, *, timeout_seconds: int) -> ExecutionResult:
        return self._exec_project(self._sandbox(sandbox_id), command, timeout_seconds=timeout_seconds)

    def collect_build_output(
        self,
        sandbox_id: str,
        output_directory: str,
        *,
        source_repository: str,
        source_revision: str,
    ) -> BuildArtifactTransferResult:
        output_directory = _validate_output_directory(output_directory)
        sandbox = self._sandbox(sandbox_id)
        if not isinstance(source_repository, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", source_repository
        ):
            raise ValueError("source_repository must be an owner/repository identifier")
        if not isinstance(source_revision, str) or not re.fullmatch(
            r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source_revision
        ):
            raise ValueError("source_revision must be a lowercase Git commit SHA")

        workdir = self._create_private_tempdir(sandbox, prefix="sf-build-")
        archive_path = f"{workdir}/output.tar.gz"
        config = {
            "workspace_root": "/workspace/project",
            "output_directory": output_directory,
            "source_repository": source_repository,
            "source_revision": source_revision,
            "workdir": workdir,
            "archive_path": archive_path,
        }
        script = chr(10).join([
            "import json",
            "from pathlib import Path",
            "from software_factory.artifacts import ArtifactStore",
            "from software_factory.workspace import WorkspaceSnapshotBuilder",
            f"cfg=json.loads({json.dumps(json.dumps(config))})",
            "root=Path(cfg['workspace_root'])",
            "store=ArtifactStore(Path(cfg['workdir'])/'store')",
            "snapshot=WorkspaceSnapshotBuilder(store, allowed_root=root).build(",
            "    root/cfg['output_directory'],",
            "    source_repository=cfg['source_repository'],",
            "    source_revision=cfg['source_revision'],",
            ")",
            "archive=store.get_bytes(snapshot.artifact_digest)",
            "Path(cfg['archive_path']).write_bytes(archive)",
            "archive_size_bytes=len(archive)",
            "print(json.dumps({",
            "    'archive_digest': snapshot.artifact_digest,",
            "    'manifest_digest': snapshot.manifest_digest,",
            "    'file_count': snapshot.file_count,",
            "    'source_repository': cfg['source_repository'],",
            "    'source_revision': cfg['source_revision'],",
            "    'archive_path': cfg['archive_path'],",
            "    'archive_size_bytes': archive_size_bytes,",
            "}, sort_keys=True))",
        ])
        metadata = self._python_json(sandbox, script, timeout_seconds=120)
        if type(metadata.get("archive_size_bytes")) is not int or not 0 < metadata["archive_size_bytes"] <= _MAX_ARCHIVE_BYTES:
            raise AcaSandboxError("sandbox build output archive exceeds the transfer limit")
        archive_bytes = sandbox.read_file(archive_path)
        if not isinstance(archive_bytes, bytes):
            raise AcaSandboxError("Azure SDK returned a non-binary build archive")
        if (
            len(archive_bytes) != metadata["archive_size_bytes"]
            or not isinstance(metadata.get("archive_digest"), str)
            or hashlib.sha256(archive_bytes).hexdigest() != metadata["archive_digest"]
        ):
            raise AcaSandboxError("sandbox build output archive digest mismatch")
        try:
            return BuildArtifactTransferResult(
                archive_bytes=archive_bytes,
                manifest_digest=metadata["manifest_digest"],
                file_count=metadata["file_count"],
                source_repository=metadata["source_repository"],
                source_revision=metadata["source_revision"],
            )
        except (KeyError, TypeError, ValueError) as error:
            raise AcaSandboxError("sandbox build output metadata is invalid") from error

    def delete_sandbox(self, sandbox_id: str) -> bool:
        sandbox = self._sandboxes.get(sandbox_id)
        if sandbox is None:
            return False
        try:
            self.group_client.begin_delete_sandbox(sandbox_id).result(timeout=300)
            remaining = self.group_client.list_sandboxes()
            if isinstance(remaining, dict):
                remaining = remaining.get("value", [])
            if any(_first(item, "id", "sandbox_id", default=None) == sandbox_id for item in remaining):
                return False
            self._sandboxes.pop(sandbox_id, None)
            return True
        except Exception:
            return False
