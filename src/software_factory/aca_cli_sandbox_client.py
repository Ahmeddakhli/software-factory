"""Pinned, fail-closed Azure Container Apps Sandboxes CLI adapter.

This adapter never installs the CLI, logs in, provisions a sandbox group, or
changes Azure resources other than the one sandbox requested by AcaSandboxRuntime.
It requires an already-installed, version-pinned Microsoft `aca` CLI and an
already-authenticated Azure CLI session.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from software_factory.aca_sandbox_runtime import (
    AcaSandboxCleanupError,
    AcaSandboxError,
    ExecutionResult,
    WorkspaceTransferResult,
)
from software_factory.workspace_extract import safe_extract_workspace_archive

ACA_CLI_EXPECTED_VERSION = "aca 1.0.0-preview.5"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RESOURCE_ID = re.compile(
    r"^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft\.App/"
    r"sandboxGroups/[^/]+/diskImages/[^/]+$",
    re.IGNORECASE,
)
_SANDBOX_ID = re.compile(r"^[A-Za-z0-9-]{8,128}$")
_MAX_ARCHIVE_BYTES = 25 * 1024 * 1024
_MAX_COMMAND_CHARS = 32_768
_RUNNER_COMMAND = re.compile(
    r"^PYTHONPATH=/tmp/sf-lib python -m software_factory\.sandbox_command_runner "
    r"--payload-base64 [A-Za-z0-9_-]+={0,2}$"
)


class CliRunner(Protocol):
    def __call__(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        env: Mapping[str, str],
    ) -> subprocess.CompletedProcess[str]: ...


def _default_runner(
    argv: Sequence[str],
    *,
    timeout: float,
    env: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        close_fds=True,
        timeout=timeout,
        env=dict(env),
        check=False,
    )


@dataclass(frozen=True)
class AcaCliConfig:
    subscription_id: str
    resource_group: str
    sandbox_group: str
    region: str
    executable: str
    expected_version: str = ACA_CLI_EXPECTED_VERSION
    command_timeout_seconds: int = 30
    delete_timeout_seconds: int = 15

    def __post_init__(self) -> None:
        for field_name in ("subscription_id", "resource_group", "sandbox_group", "region"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value or any(ord(ch) < 32 for ch in value):
                raise ValueError(f"{field_name} must be a non-empty string without control characters")
        if self.region != self.region.lower():
            raise ValueError("region must be lowercase")
        try:
            uuid.UUID(self.subscription_id)
        except (ValueError, AttributeError) as error:
            raise ValueError("subscription_id must be a UUID") from error
        if self.expected_version != ACA_CLI_EXPECTED_VERSION:
            raise ValueError("only the pinned ACA CLI preview.5 release is supported")
        if (
            not isinstance(self.executable, str)
            or not self.executable
            or not Path(self.executable).is_absolute()
            or ".." in Path(self.executable).parts
        ):
            raise ValueError("executable must be an absolute, traversal-free ACA CLI path")
        if type(self.command_timeout_seconds) is not int or not 1 <= self.command_timeout_seconds <= 120:
            raise ValueError("command_timeout_seconds must be between 1 and 120")
        if type(self.delete_timeout_seconds) is not int or not 1 <= self.delete_timeout_seconds <= 60:
            raise ValueError("delete_timeout_seconds must be between 1 and 60")


class AcaCliSandboxClient:
    """Implements AcaSandboxClient using the pinned Microsoft `aca` CLI.

    The CLI is an external trusted-host executable. Commands are passed as argv
    with shell=False; only the project command is interpreted inside the remote
    sandbox. No debug/verbose flags are used because they can disclose secrets.
    """

    def __init__(
        self,
        config: AcaCliConfig,
        *,
        runner: CliRunner | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.runner = runner or _default_runner
        self.sleep = sleep
        self._version_verified = False
        self._verified_images: dict[str, str] = {}
        if self.runner is _default_runner:
            executable = Path(self.config.executable)
            if not executable.is_file() or executable.is_symlink():
                raise AcaSandboxError("configured ACA CLI path must be an existing regular non-symlink file")
            if executable.stat().st_mode & 0o022:
                raise AcaSandboxError("configured ACA CLI binary must not be group- or world-writable")

    def _environment(self) -> dict[str, str]:
        allowed = (
            "PATH",
            "HOME",
            "USERPROFILE",
            "AZURE_CONFIG_DIR",
            "XDG_CONFIG_HOME",
            "TMPDIR",
            "TEMP",
            "TMP",
            "LANG",
            "SYSTEMROOT",
        )
        env = {key: os.environ[key] for key in allowed if key in os.environ}
        env.update(
            {
                "ACA_SUBSCRIPTION": self.config.subscription_id,
                "ACA_RESOURCE_GROUP": self.config.resource_group,
                "ACA_SANDBOX_GROUP": self.config.sandbox_group,
                "ACA_REGION": self.config.region,
            }
        )
        return env

    def _run(
        self,
        args: Sequence[str],
        *,
        timeout: float | None = None,
        allow_failure: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        if not isinstance(args, (list, tuple)) or not args or any(
            not isinstance(arg, str) or "\x00" in arg for arg in args
        ):
            raise AcaSandboxError("ACA CLI arguments must be a non-empty list of safe strings")
        try:
            result = self.runner(
                [self.config.executable, *args],
                timeout=timeout or self.config.command_timeout_seconds,
                env=self._environment(),
            )
        except subprocess.TimeoutExpired as error:
            raise AcaSandboxError("ACA CLI command exceeded its host-side timeout") from error
        except OSError as error:
            raise AcaSandboxError("ACA CLI executable could not be started") from error
        if result.returncode != 0 and not allow_failure:
            # Never include raw stderr: provider errors can contain credentials or request data.
            raise AcaSandboxError(f"ACA CLI command failed with exit code {result.returncode}")
        return result

    def _run_json(
        self,
        args: Sequence[str],
        *,
        timeout: float | None = None,
    ) -> Any:
        result = self._run([*args, "-o", "json"], timeout=timeout)
        try:
            return json.loads(result.stdout)
        except (TypeError, json.JSONDecodeError) as error:
            raise AcaSandboxError("ACA CLI returned invalid JSON for a machine-readable operation") from error

    def _ensure_cli_and_auth(self) -> None:
        if self._version_verified:
            return
        version = self._run(["--version"], timeout=10).stdout.strip()
        if version != self.config.expected_version:
            raise AcaSandboxError(
                f"ACA CLI version mismatch; expected {self.config.expected_version!r}"
            )
        self._run(["auth", "status"], timeout=20)
        self._run(["doctor"], timeout=45)
        self._version_verified = True

    @staticmethod
    def _normalize_digest(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        value = value.strip().lower()
        if value.startswith("sha256:"):
            value = value[7:]
        return value if _SHA256.fullmatch(value) else None

    def verify_disk_image(self, disk_image_id: str, expected_digest: str) -> bool:
        if not isinstance(disk_image_id, str) or not _RESOURCE_ID.fullmatch(disk_image_id):
            return False
        if not isinstance(expected_digest, str) or not expected_digest.startswith("sha256:"):
            return False
        expected = self._normalize_digest(expected_digest)
        if expected is None:
            return False
        self._ensure_cli_and_auth()
        detail = self._run_json(
            ["sandboxgroup", "disk", "get", "--id", disk_image_id],
            timeout=45,
        )
        returned_id = detail.get("id") if isinstance(detail, dict) else None
        if not isinstance(returned_id, str) or returned_id.lower() != disk_image_id.lower():
            return False
        status = detail.get("status")
        if isinstance(status, dict):
            state = status.get("state")
        else:
            state = status
        if not isinstance(state, str) or state.lower() != "ready":
            return False
        image = detail.get("image")
        candidates: list[Any] = []
        if isinstance(image, dict):
            candidates.extend((image.get("base"), image.get("digest"), image.get("imageDigest")))
        candidates.extend((detail.get("imageDigest"), detail.get("contentDigest"), detail.get("digest")))
        for candidate in candidates:
            if not isinstance(candidate, str):
                continue
            if candidate.strip().lower().endswith("@sha256:" + expected):
                self._verified_images[disk_image_id] = expected_digest
                return True
            if self._normalize_digest(candidate) == expected:
                self._verified_images[disk_image_id] = expected_digest
                return True
        return False

    @staticmethod
    def _validate_create_request(request: dict[str, Any]) -> tuple[str, int, int]:
        if not isinstance(request, dict):
            raise AcaSandboxError("sandbox create request must be an object")
        allowed_keys = {
            "region", "disk_image_id", "image_digest", "cpu_millicores",
            "memory_mib", "max_runtime_seconds", "egress_policy",
            "vnet_connection_name", "inbound_ports", "managed_identity",
            "secrets", "volumes", "auto_suspend_seconds",
        }
        if set(request) != allowed_keys:
            raise AcaSandboxError("sandbox create request has an unexpected or missing field")
        disk_id = request.get("disk_image_id")
        if not isinstance(disk_id, str) or not _RESOURCE_ID.fullmatch(disk_id):
            raise AcaSandboxError("sandbox create request has an invalid private disk image ID")
        if not isinstance(request.get("region"), str) or request["region"] != request["region"].lower():
            raise AcaSandboxError("sandbox create request has an invalid region")
        if not isinstance(request.get("image_digest"), str) or not request["image_digest"].startswith("sha256:") or AcaCliSandboxClient._normalize_digest(request["image_digest"]) is None:
            raise AcaSandboxError("sandbox create request has an invalid pinned image digest")
        runtime = request.get("max_runtime_seconds")
        if type(runtime) is not int or not 1 <= runtime <= 600:
            raise AcaSandboxError("sandbox create request has an invalid maximum runtime")
        cpu = request.get("cpu_millicores")
        memory = request.get("memory_mib")
        if type(cpu) is not int or type(memory) is not int:
            raise AcaSandboxError("sandbox create request has invalid resource limits")
        if (cpu, memory) not in {(250, 512), (500, 1024), (1000, 2048), (2000, 4096), (4000, 8192)}:
            raise AcaSandboxError("sandbox create request exceeds approved resource tiers")
        if request.get("vnet_connection_name") is not None:
            raise AcaSandboxError("VNet connections are not permitted for untrusted project execution")
        if request.get("inbound_ports") != [] or request.get("managed_identity") is not None:
            raise AcaSandboxError("inbound ports and managed identity must remain disabled")
        if request.get("secrets") != [] or request.get("volumes") != []:
            raise AcaSandboxError("sandbox secrets and persistent volumes must remain disabled")
        if request.get("auto_suspend_seconds") is not None:
            raise AcaSandboxError("auto-suspend must remain disabled during one-shot execution")
        expected = {
            "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
            "tds": {"default_action": "Deny", "rules": []},
            "transport": {"default_action": "Deny", "rules": []},
        }
        if request.get("egress_policy") != expected:
            raise AcaSandboxError("sandbox create request must use exact deny-by-default egress")
        return disk_id, cpu, memory

    @staticmethod
    def _manifest_disk_field(schema: Any) -> str:
        """Select only a schema-declared private disk ID field; never guess."""
        properties: list[dict[str, Any]] = []

        def visit(value: Any) -> None:
            if isinstance(value, dict):
                candidate = value.get("properties")
                if isinstance(candidate, dict):
                    properties.append(candidate)
                for nested in value.values():
                    visit(nested)
            elif isinstance(value, list):
                for nested in value:
                    visit(nested)

        visit(schema)
        for props in properties:
            for key in ("diskId", "disk_id"):
                definition = props.get(key)
                if isinstance(definition, dict) and definition.get("type") == "string":
                    return key
        for props in properties:
            definition = props.get("disk")
            if isinstance(definition, dict):
                description = str(definition.get("description", "")).lower()
                if any(term in description for term in ("resource id", "private disk", "disk image id")):
                    return "disk"
        raise AcaSandboxError(
            "pinned ACA CLI manifest schema does not declare a private disk resource ID field"
        )

    def create_sandbox(self, create_request: dict[str, Any]) -> str:
        self._ensure_cli_and_auth()
        disk_id, cpu, memory = self._validate_create_request(create_request)
        if create_request["region"] != self.config.region:
            raise AcaSandboxError("sandbox create request region does not match the configured provider region")
        if self._verified_images.get(disk_id) != create_request["image_digest"]:
            raise AcaSandboxError("sandbox disk image must be verified against its pinned digest before creation")
        schema_result = self._run(["sandbox", "schema"], timeout=30)
        try:
            schema = json.loads(schema_result.stdout)
        except json.JSONDecodeError as error:
            raise AcaSandboxError("ACA CLI sandbox schema is not valid JSON") from error
        disk_field = self._manifest_disk_field(schema)
        attempt_label = uuid.uuid4().hex
        manifest = {
            disk_field: disk_id,
            "resources": {"cpu": f"{cpu}m", "memory": f"{memory}Mi"},
            "lifecycle": {"autoSuspendPolicy": {"enabled": False}},
            "egressPolicy": {
                "defaultAction": "Deny",
                "trafficInspection": "Full",
                "rules": [],
            },
            "labels": {
                "software-factory": "managed",
                "sf-attempt": attempt_label,
            },
        }
        with tempfile.TemporaryDirectory(prefix="sf-aca-manifest-") as directory:
            manifest_path = Path(directory) / "sandbox.yaml"
            descriptor = os.open(
                manifest_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(json.dumps(manifest, sort_keys=True, separators=(",", ":")))
                stream.flush()
                os.fsync(stream.fileno())
            self._run(["sandbox", "validate", "--file", str(manifest_path)], timeout=45)
            try:
                created = self._run_json(
                    ["sandbox", "apply", "--file", str(manifest_path)],
                    timeout=120,
                )
                sandbox_id = self._find_sandbox_id(created)
                if sandbox_id is None:
                    raise AcaSandboxError("ACA CLI did not return a sandbox ID")
                return sandbox_id
            except Exception:
                self._cleanup_by_attempt_label(attempt_label)
                raise

    @staticmethod
    def _find_sandbox_id(value: Any) -> str | None:
        if not isinstance(value, dict):
            return None
        for key in ("id", "sandboxId", "sandbox_id"):
            candidate = value.get(key)
            if isinstance(candidate, str) and _SANDBOX_ID.fullmatch(candidate):
                return candidate
        sandbox = value.get("sandbox")
        if isinstance(sandbox, dict):
            candidate = sandbox.get("id")
            if isinstance(candidate, str) and _SANDBOX_ID.fullmatch(candidate):
                return candidate
        return None

    @staticmethod
    def _list_items(value: Any) -> list[dict[str, Any]]:
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            for key in ("items", "sandboxes", "value"):
                if isinstance(value.get(key), list):
                    return [item for item in value[key] if isinstance(item, dict)]
        raise AcaSandboxError("ACA CLI returned an unrecognized sandbox list")

    def _cleanup_by_attempt_label(self, attempt_label: str) -> None:
        try:
            deadline = time.monotonic() + 5
            items: list[dict[str, Any]] = []
            while time.monotonic() <= deadline:
                items = self._list_items(
                    self._run_json(
                        ["sandbox", "list", "-l", f"sf-attempt={attempt_label}"],
                        timeout=30,
                    )
                )
                if items:
                    break
                self.sleep(0.25)
            for item in items:
                sandbox_id = item.get("id")
                if not isinstance(sandbox_id, str) or not _SANDBOX_ID.fullmatch(sandbox_id):
                    raise AcaSandboxCleanupError(
                        "ACA sandbox cleanup listing contained an invalid sandbox ID"
                    )
                if not self.delete_sandbox(sandbox_id):
                    raise AcaSandboxCleanupError(
                        "ACA sandbox creation failed and provider deletion was not confirmed"
                    )
        except AcaSandboxCleanupError:
            raise
        except Exception as error:
            raise AcaSandboxCleanupError(
                "ACA sandbox creation failed and cleanup by attempt label was not confirmed"
            ) from error

    def get_sandbox_state(self, sandbox_id: str) -> str:
        if not _SANDBOX_ID.fullmatch(sandbox_id):
            raise AcaSandboxError("invalid sandbox ID")
        self._ensure_cli_and_auth()
        value = self._run_json(["sandbox", "get", "--id", sandbox_id], timeout=30)
        state = value.get("state") if isinstance(value, dict) else None
        if state is None and isinstance(value, dict) and isinstance(value.get("status"), dict):
            state = value["status"].get("state")
        if not isinstance(state, str):
            raise AcaSandboxError("ACA CLI sandbox response omitted its lifecycle state")
        return state[:1].upper() + state[1:].lower()

    def get_effective_egress_policy(self, sandbox_id: str) -> Mapping[str, Any]:
        if not _SANDBOX_ID.fullmatch(sandbox_id):
            raise AcaSandboxError("invalid sandbox ID")
        self._ensure_cli_and_auth()
        value = self._run_json(["sandbox", "egress", "show", "--id", sandbox_id], timeout=30)
        policy = value.get("egressPolicy", value.get("policy", value)) if isinstance(value, dict) else None
        if not isinstance(policy, dict):
            raise AcaSandboxError("ACA CLI egress response omitted its policy")
        default_action = policy.get("defaultAction", policy.get("default_action"))
        inspection = policy.get("trafficInspection", policy.get("traffic_inspection"))
        rules = policy.get("rules")
        if not isinstance(default_action, str) or not isinstance(inspection, str) or not isinstance(rules, list):
            raise AcaSandboxError("ACA CLI egress policy has an invalid shape")
        action = default_action[:1].upper() + default_action[1:].lower()
        inspection = inspection[:1].upper() + inspection[1:].lower()
        non_http_action = "Deny" if inspection == "Full" else "Allow"
        return {
            "http": {
                "default_action": action,
                "traffic_inspection": inspection,
                "rules": rules,
            },
            "tds": {"default_action": non_http_action, "rules": []},
            "transport": {"default_action": non_http_action, "rules": []},
        }

    def _upload_file(self, sandbox_id: str, remote_path: str, local_path: Path) -> None:
        self._run(
            ["sandbox", "fs", "write", "--id", sandbox_id, "--path", remote_path, "--file", str(local_path)],
            timeout=60,
        )

    def transfer_workspace(
        self,
        sandbox_id: str,
        archive: bytes,
        descriptor: dict[str, Any],
    ) -> WorkspaceTransferResult:
        if not _SANDBOX_ID.fullmatch(sandbox_id):
            raise AcaSandboxError("invalid sandbox ID")
        self._ensure_cli_and_auth()
        if not isinstance(archive, bytes) or not archive or len(archive) > _MAX_ARCHIVE_BYTES:
            raise AcaSandboxError("workspace archive is empty or exceeds the bounded transfer size")
        required = {
            "artifact_digest",
            "manifest_digest",
            "file_count",
            "source_repository",
            "source_revision",
        }
        if not isinstance(descriptor, dict) or not required.issubset(descriptor):
            raise AcaSandboxError("workspace descriptor is incomplete")
        if hashlib.sha256(archive).hexdigest() != descriptor["artifact_digest"]:
            raise AcaSandboxError("workspace archive does not match its dispatch digest")

        with tempfile.TemporaryDirectory(prefix="sf-aca-transfer-") as directory:
            root = Path(directory)
            verified = safe_extract_workspace_archive(
                archive,
                root / "verified",
                expected_archive_digest=descriptor["artifact_digest"],
                expected_manifest_digest=descriptor["manifest_digest"],
                expected_source_revision=descriptor["source_revision"],
                expected_source_repository=descriptor["source_repository"],
            )
            if verified.file_count != descriptor["file_count"]:
                raise AcaSandboxError("workspace archive file count does not match the dispatch descriptor")
            archive_path = root / "workspace.tar.gz"
            archive_path.write_bytes(archive)
            os.chmod(archive_path, 0o600)

            package_dir = Path(__file__).resolve().parent
            remote_root = "/tmp/sf-lib"
            remote_package = remote_root + "/software_factory"
            self._run(["sandbox", "fs", "mkdir", "--id", sandbox_id, "--path", remote_root], timeout=30)
            self._run(["sandbox", "fs", "mkdir", "--id", sandbox_id, "--path", remote_package], timeout=30)
            self._upload_file(sandbox_id, remote_root + "/workspace.tar.gz", archive_path)

            for module_name in (
                "__init__.py",
                "workspace_archive.py",
                "workspace_extract.py",
                "sandbox_command_runner.py",
            ):
                source = package_dir / module_name
                if not source.is_file() or source.is_symlink():
                    raise AcaSandboxError("trusted workspace extractor module is missing or unsafe")
                self._upload_file(sandbox_id, remote_package + "/" + module_name, source)

            parameters = {
                "archive": remote_root + "/workspace.tar.gz",
                "destination": "/tmp/sf-workspace",
                "archive_digest": descriptor["artifact_digest"],
                "manifest_digest": descriptor["manifest_digest"],
                "source_repository": descriptor["source_repository"],
                "source_revision": descriptor["source_revision"],
            }
            payload = json.dumps(parameters, sort_keys=True, separators=(",", ":"))
            script = (
                "import json,pathlib,sys;"
                f"sys.path.insert(0,{remote_root!r});"
                "from software_factory.workspace_extract import safe_extract_workspace_archive;"
                f"p=json.loads({payload!r});"
                "r=safe_extract_workspace_archive(pathlib.Path(p['archive']).read_bytes(),"
                "p['destination'],expected_archive_digest=p['archive_digest'],"
                "expected_manifest_digest=p['manifest_digest'],"
                "expected_source_revision=p['source_revision'],"
                "expected_source_repository=p['source_repository']);"
                "print(json.dumps({'manifest_digest':r.manifest_digest,'file_count':r.file_count,"
                "'source_repository':r.source_repository,'source_revision':r.source_revision},"
                "sort_keys=True,separators=(',',':')))"
            )
            command = "python -c " + shlex.quote(script)
            response = self._run_json(
                ["sandbox", "exec", "--id", sandbox_id, "-c", command],
                timeout=65,
            )
            if not isinstance(response, dict):
                raise AcaSandboxError("sandbox-side workspace extractor returned an invalid response")
            exit_code = response.get("exitCode", response.get("exit_code"))
            stdout = response.get("stdout", "")
            if exit_code != 0 or not isinstance(stdout, str):
                raise AcaSandboxError("sandbox-side workspace verification/extraction failed")
            try:
                evidence = json.loads(stdout.strip().splitlines()[-1])
            except (IndexError, json.JSONDecodeError) as error:
                raise AcaSandboxError("sandbox workspace extractor returned invalid evidence") from error
            expected = {
                "manifest_digest": descriptor["manifest_digest"],
                "file_count": descriptor["file_count"],
                "source_repository": descriptor["source_repository"],
                "source_revision": descriptor["source_revision"],
            }
            if evidence != expected:
                raise AcaSandboxError("sandbox-side workspace extraction evidence does not match dispatch")
        return WorkspaceTransferResult(
            archive_digest=descriptor["artifact_digest"],
            manifest_digest=descriptor["manifest_digest"],
            file_count=descriptor["file_count"],
            source_repository=descriptor["source_repository"],
            source_revision=descriptor["source_revision"],
        )

    def execute(
        self,
        sandbox_id: str,
        command: str,
        *,
        timeout_seconds: int,
    ) -> ExecutionResult:
        if not _SANDBOX_ID.fullmatch(sandbox_id):
            raise AcaSandboxError("invalid sandbox ID")
        self._ensure_cli_and_auth()
        if (
            not isinstance(command, str)
            or len(command) > _MAX_COMMAND_CHARS
            or not _RUNNER_COMMAND.fullmatch(command)
        ):
            raise AcaSandboxError("only the fixed argv-only sandbox command runner may be executed")
        encoded_payload = command.rsplit(" ", 1)[-1]
        try:
            payload = json.loads(base64.urlsafe_b64decode(encoded_payload.encode("ascii")))
        except (UnicodeEncodeError, ValueError, json.JSONDecodeError) as error:
            raise AcaSandboxError("sandbox command runner payload is invalid") from error
        if (
            not isinstance(payload, dict)
            or set(payload) != {"argv", "allowed_argv", "limits", "max_processes", "workspace"}
            or payload.get("workspace") != "/tmp/sf-workspace"
            or not isinstance(payload.get("argv"), list)
            or not isinstance(payload.get("allowed_argv"), list)
            or payload.get("argv") not in payload.get("allowed_argv")
            or not isinstance(payload.get("limits"), dict)
            or set(payload["limits"]) != {"wall_seconds", "cpu_seconds", "memory_mb", "max_output_bytes"}
            or type(payload.get("max_processes")) is not int
            or not 1 <= payload["max_processes"] <= 128
            or any(
                type(payload["limits"].get(key)) is not int
                or not minimum <= payload["limits"][key] <= maximum
                for key, minimum, maximum in (
                    ("wall_seconds", 1, 600),
                    ("cpu_seconds", 1, 600),
                    ("memory_mb", 128, 8192),
                    ("max_output_bytes", 256, 1024 * 1024),
                )
            )
        ):
            raise AcaSandboxError("sandbox command runner payload does not bind exact authorized argv and limits")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 600:
            raise AcaSandboxError("sandbox execution timeout is outside the allowed range")
        value = self._run_json(
            ["sandbox", "exec", "--id", sandbox_id, "-c", command],
            timeout=timeout_seconds + 20,
        )
        if not isinstance(value, dict):
            raise AcaSandboxError("ACA CLI execution response must be an object")
        exit_code = value.get("exitCode", value.get("exit_code"))
        stdout = value.get("stdout", "")
        stderr = value.get("stderr", "")
        if type(exit_code) is not int or not isinstance(stdout, str) or not isinstance(stderr, str):
            raise AcaSandboxError("ACA CLI execution response has an invalid schema")
        return ExecutionResult(exit_code=exit_code, stdout=stdout, stderr=stderr)

    def delete_sandbox(self, sandbox_id: str) -> bool:
        if not _SANDBOX_ID.fullmatch(sandbox_id):
            return False
        try:
            self._ensure_cli_and_auth()
            self._run(["sandbox", "delete", "--id", sandbox_id, "--yes"], timeout=45, allow_failure=True)
        except AcaSandboxError:
            return False
        deadline = time.monotonic() + self.config.delete_timeout_seconds
        while time.monotonic() <= deadline:
            try:
                items = self._list_items(self._run_json(["sandbox", "list"], timeout=20))
            except AcaSandboxError:
                return False
            if not any(item.get("id") == sandbox_id for item in items):
                return True
            self.sleep(0.5)
        return False
