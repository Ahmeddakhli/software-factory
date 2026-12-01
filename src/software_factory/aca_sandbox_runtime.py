"""Fail-closed ACA Sandbox runtime adapter contract.

No Azure SDK or CLI dependency is imported here. A concrete provider must
implement the client protocol in an isolated, pinned environment.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from software_factory.artifacts import ArtifactStore
from software_factory.runtime import ExecutionResult, RuntimeNotQualified
from software_factory.workspace import verify_workspace_artifact

_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_HEX_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_RESOURCE_ID = re.compile(
    r"^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft\.App/"
    r"sandboxGroups/[^/]+/diskImages/[^/]+$",
    re.IGNORECASE,
)
_TIER_RESOURCES = {(250, 512), (500, 1024), (1000, 2048), (2000, 4096), (4000, 8192)}
_MAX_RUNTIME_SECONDS = 600
_MAX_COMMAND_CHARS = 32_768


class AcaSandboxError(RuntimeError):
    """Raised when ACA Sandbox execution fails closed."""


class AcaSandboxCleanupError(AcaSandboxError):
    """Raised when the sandbox cannot be confirmed deleted."""


class QualificationGate(Protocol):
    def assert_qualified(self) -> None: ...


@dataclass(frozen=True)
class AcaSandboxSpec:
    """Immutable one-attempt sandbox limits; unsafe options are not configurable."""

    region: str
    disk_image_id: str
    image_digest: str
    cpu_millicores: int
    memory_mib: int
    max_runtime_seconds: int = 600

    def __post_init__(self) -> None:
        if not isinstance(self.region, str) or not self.region or self.region != self.region.lower():
            raise ValueError("region must be a lowercase ACA Sandboxes region")
        if not isinstance(self.disk_image_id, str) or not _RESOURCE_ID.fullmatch(self.disk_image_id):
            raise ValueError("disk_image_id must be a sandbox-group disk image resource ID")
        if not isinstance(self.image_digest, str) or not _SHA256.fullmatch(self.image_digest):
            raise ValueError("image_digest must be sha256:<64 lowercase hex>")
        if (self.cpu_millicores, self.memory_mib) not in _TIER_RESOURCES:
            raise ValueError("CPU and memory must match an approved pilot tier")
        if type(self.max_runtime_seconds) is not int or not 1 <= self.max_runtime_seconds <= _MAX_RUNTIME_SECONDS:
            raise ValueError(f"max_runtime_seconds must be between 1 and {_MAX_RUNTIME_SECONDS}")

    @property
    def expected_egress_policy(self) -> dict[str, Any]:
        """Canonical policy shape returned by the concrete client adapter."""
        return {
            "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
            "tds": {"default_action": "Deny", "rules": []},
            "transport": {"default_action": "Deny", "rules": []},
        }

    @property
    def create_request(self) -> dict[str, Any]:
        """Canonical create request. The provider must apply deny egress at creation."""
        return {
            "region": self.region,
            "disk_image_id": self.disk_image_id,
            "image_digest": self.image_digest,
            "cpu_millicores": self.cpu_millicores,
            "memory_mib": self.memory_mib,
            "max_runtime_seconds": self.max_runtime_seconds,
            "egress_policy": self.expected_egress_policy,
            "vnet_connection_name": None,
            "inbound_ports": [],
            "managed_identity": None,
            "secrets": [],
            "volumes": [],
            "auto_suspend_seconds": None,
        }


@dataclass(frozen=True)
class WorkspaceTransferResult:
    archive_digest: str
    manifest_digest: str
    file_count: int
    source_repository: str
    source_revision: str

    def __post_init__(self) -> None:
        if not isinstance(self.archive_digest, str) or not _HEX_DIGEST.fullmatch(self.archive_digest):
            raise ValueError("archive_digest must be a lowercase SHA-256 digest")
        if not isinstance(self.manifest_digest, str) or not _HEX_DIGEST.fullmatch(self.manifest_digest):
            raise ValueError("manifest_digest must be a lowercase SHA-256 digest")
        if type(self.file_count) is not int or self.file_count < 0:
            raise ValueError("file_count must be a non-negative integer")
        if not isinstance(self.source_repository, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.source_repository
        ):
            raise ValueError("source_repository must be an owner/repository identifier")
        if not isinstance(self.source_revision, str) or not re.fullmatch(
            r"(?:[0-9a-f]{40}|[0-9a-f]{64})", self.source_revision
        ):
            raise ValueError("source_revision must be a lowercase Git commit SHA")


class AcaSandboxClient(Protocol):
    """Normalized data-plane contract; no Azure SDK types cross this boundary.

    create_sandbox must apply the complete create_request and wait until Running.
    verify_disk_image checks the resource's actual immutable content digest.
    get_effective_egress_policy normalizes HTTP, TDS, and transport policy.
    transfer_workspace runs the sandbox-side safe extractor and returns verified
    archive, manifest, file-count, repository, and commit values.
    delete_sandbox returns True only after deletion is confirmed.
    """

    def verify_disk_image(self, disk_image_id: str, expected_digest: str) -> bool: ...

    def create_sandbox(self, create_request: dict[str, Any]) -> str: ...

    def get_sandbox_state(self, sandbox_id: str) -> str: ...

    def get_effective_egress_policy(self, sandbox_id: str) -> Mapping[str, Any]: ...

    def transfer_workspace(
        self,
        sandbox_id: str,
        archive: bytes,
        descriptor: dict[str, Any],
    ) -> WorkspaceTransferResult: ...

    def execute(
        self,
        sandbox_id: str,
        command: str,
        *,
        timeout_seconds: int,
    ) -> ExecutionResult: ...

    def delete_sandbox(self, sandbox_id: str) -> bool: ...


class AcaSandboxRuntime:
    """RuntimeAdapter that cannot provision or execute before an external G-A/G-B gate."""

    runtime_name = "aca-sandbox"

    def __init__(
        self,
        *,
        client: AcaSandboxClient,
        qualification_gate: QualificationGate,
        artifact_store: ArtifactStore,
        spec: AcaSandboxSpec,
        command_provider: Callable[[dict[str, Any]], str],
    ) -> None:
        self.client = client
        self.qualification_gate = qualification_gate
        self.artifact_store = artifact_store
        self.spec = spec
        self.command_provider = command_provider

    def assert_qualified(self) -> None:
        self.qualification_gate.assert_qualified()

    def execute(
        self,
        contract: dict[str, Any],
        *,
        fixture_id: str | None = None,
    ) -> ExecutionResult:
        if fixture_id is not None:
            raise ValueError("AcaSandboxRuntime does not accept fixture IDs")
        self.assert_qualified()
        if not isinstance(contract, dict):
            raise ValueError("dispatch contract must be an object")
        workspace = contract.get("workspace")
        if not isinstance(workspace, dict):
            raise ValueError("dispatch contract must include a verified workspace descriptor")
        if not isinstance(workspace.get("source_repository"), str) or not isinstance(
            workspace.get("source_revision"), str
        ):
            raise ValueError("ACA Sandbox execution requires repository-bound immutable source provenance")

        verify_workspace_artifact(self.artifact_store, workspace)
        archive = self.artifact_store.get_bytes(workspace["artifact_digest"])
        command = self.command_provider(contract)
        if not isinstance(command, str) or not command.strip() or "\x00" in command:
            raise ValueError("command_provider must return a non-empty command without NUL bytes")
        if len(command) > _MAX_COMMAND_CHARS:
            raise ValueError("command exceeds the bounded ACA Sandbox command length")
        if self.client.verify_disk_image(self.spec.disk_image_id, self.spec.image_digest) is not True:
            raise AcaSandboxError("disk image content digest does not match the pinned image digest")

        sandbox_id: str | None = None
        try:
            sandbox_id = self.client.create_sandbox(self.spec.create_request)
            if not isinstance(sandbox_id, str) or not sandbox_id:
                raise AcaSandboxError("ACA Sandbox client returned an invalid sandbox ID")
            if self.client.get_sandbox_state(sandbox_id) != "Running":
                raise AcaSandboxError("ACA Sandbox did not reach Running state")

            effective_policy = self.client.get_effective_egress_policy(sandbox_id)
            if dict(effective_policy) != self.spec.expected_egress_policy:
                raise AcaSandboxError(
                    "effective HTTP/TDS/transport egress policy is not exact deny-by-default"
                )

            transfer = self.client.transfer_workspace(sandbox_id, archive, workspace)
            if not isinstance(transfer, WorkspaceTransferResult):
                raise AcaSandboxError("workspace transfer did not return verified transfer evidence")
            expected = {
                "archive_digest": workspace["artifact_digest"],
                "manifest_digest": workspace["manifest_digest"],
                "file_count": workspace["file_count"],
                "source_repository": workspace["source_repository"],
                "source_revision": workspace["source_revision"],
            }
            actual = {
                "archive_digest": transfer.archive_digest,
                "manifest_digest": transfer.manifest_digest,
                "file_count": transfer.file_count,
                "source_repository": transfer.source_repository,
                "source_revision": transfer.source_revision,
            }
            if actual != expected:
                raise AcaSandboxError("sandbox workspace transfer evidence does not match the approved dispatch")

            result = self.client.execute(
                sandbox_id,
                command,
                timeout_seconds=self.spec.max_runtime_seconds,
            )
            if not isinstance(result, ExecutionResult):
                raise TypeError("ACA Sandbox client must return ExecutionResult")
            return result
        finally:
            if sandbox_id is not None and self.client.delete_sandbox(sandbox_id) is not True:
                raise AcaSandboxCleanupError("ACA Sandbox deletion was not confirmed")
