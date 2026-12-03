"""Fail-closed ACA Sandbox runtime adapter contract.

No Azure SDK or CLI dependency is imported here. A concrete provider must
implement the client protocol in an isolated, pinned environment.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from software_factory.artifacts import ArtifactStore
from software_factory.dispatch import DispatchContractError, validate_dispatch_contract
from software_factory.runtime import ExecutionResult, RuntimeNotQualified
from software_factory.workspace import verify_workspace_artifact
from software_factory.sandbox import load_attestation_trust_store, load_proof_report_file, validate_proof_report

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
_MAX_ARGV_TOTAL_CHARS = 8_192
_MAX_OUTPUT_BYTES = 1024 * 1024


class AcaSandboxError(RuntimeError):
    """Raised when ACA Sandbox execution fails closed."""


class AcaSandboxCleanupError(AcaSandboxError):
    """Raised when the sandbox cannot be confirmed deleted."""


class QualificationGate(Protocol):
    def assert_qualified(self, adapter_id: str) -> None: ...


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
    def adapter_id(self) -> str:
        return (
            f"aca-sandbox:{self.region}:{self.image_digest}:"
            f"{self.cpu_millicores}m:{self.memory_mib}Mi"
        )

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
    verify_disk_image checks the Ready resource's exact pinned OCI base digest.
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


class IndependentAttestationGate:
    """Require a signed report from a pinned independent reviewer for one exact adapter."""

    def __init__(
        self,
        *,
        report_path: str | Path,
        trust_store_path: str | Path,
        expected_host_fingerprint: str,
        independent_signers: Mapping[str, str],
        owner_signer_ids: set[str],
    ) -> None:
        if not isinstance(expected_host_fingerprint, str) or not _HEX_DIGEST.fullmatch(
            expected_host_fingerprint
        ):
            raise ValueError("expected_host_fingerprint must be a lowercase SHA-256 digest")
        if not isinstance(independent_signers, Mapping) or not independent_signers:
            raise ValueError("at least one independently pinned reviewer key is required")
        if not isinstance(owner_signer_ids, set) or not owner_signer_ids:
            raise ValueError("owner_signer_ids must explicitly identify owner approval keys")
        if set(independent_signers) & owner_signer_ids:
            raise ValueError("owner approval signers cannot also be independent reviewers")
        for signer_id, fingerprint in independent_signers.items():
            if not isinstance(signer_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", signer_id):
                raise ValueError("independent signer IDs must be safe identifiers")
            if not isinstance(fingerprint, str) or not _HEX_DIGEST.fullmatch(fingerprint):
                raise ValueError("independent signer fingerprints must be lowercase SHA-256 digests")
        self.report_path = Path(report_path).expanduser()
        self.trust_store_path = Path(trust_store_path).expanduser()
        self.expected_host_fingerprint = expected_host_fingerprint
        self.independent_signers = dict(independent_signers)
        self.owner_signer_ids = set(owner_signer_ids)

    def assert_qualified(self, adapter_id: str) -> None:
        report = load_proof_report_file(self.report_path)
        if report.get("adapter_id") != adapter_id:
            raise RuntimeNotQualified("sandbox proof report is for a different adapter, region, image, or tier")
        if report.get("host_fingerprint") != self.expected_host_fingerprint:
            raise RuntimeNotQualified("sandbox proof report host fingerprint does not match the pinned environment")
        verifier = load_attestation_trust_store(self.trust_store_path)
        validation = validate_proof_report(
            report,
            expected_host_fingerprint=self.expected_host_fingerprint,
            attestation_verifier=verifier,
        )
        if validation.get("qualified") is not True:
            raise RuntimeNotQualified(
                f"sandbox proof report is not qualified: {validation.get('reason', 'unknown')}"
            )
        signer_id = report["attestation"]["signer_id"]
        expected_fingerprint = self.independent_signers.get(signer_id)
        if signer_id in self.owner_signer_ids or expected_fingerprint is None:
            raise RuntimeNotQualified("sandbox proof must be signed by a separately pinned independent reviewer")
        public_key = verifier.public_key_for(signer_id)
        if public_key is None or hashlib.sha256(public_key).hexdigest() != expected_fingerprint:
            raise RuntimeNotQualified("independent reviewer public-key fingerprint does not match the pinned value")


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
        command_provider: Callable[[dict[str, Any]], list[str]],
    ) -> None:
        self.client = client
        self.qualification_gate = qualification_gate
        self.artifact_store = artifact_store
        self.spec = spec
        self.command_provider = command_provider

    def assert_qualified(self) -> None:
        self.qualification_gate.assert_qualified(self.spec.adapter_id)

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
        try:
            normalized_contract = validate_dispatch_contract(contract)
        except DispatchContractError as error:
            raise AcaSandboxError("dispatch contract failed strict validation") from error
        workspace = normalized_contract.get("workspace")
        if not isinstance(workspace, dict):
            raise ValueError("dispatch contract must include a verified workspace descriptor")
        if not isinstance(workspace.get("source_repository"), str) or not isinstance(
            workspace.get("source_revision"), str
        ):
            raise ValueError("ACA Sandbox execution requires repository-bound immutable source provenance")

        capabilities = normalized_contract["capabilities"]
        process_capability = capabilities["process"]
        allowed_argv = process_capability["allowed_argv"]
        max_processes = process_capability["max_processes"]
        if (
            capabilities["network"] != "deny"
            or capabilities["model"] != "none"
            or capabilities["git"] != "none"
            or capabilities["deployment"] != "none"
        ):
            raise AcaSandboxError("ACA build runtime only permits deny-network, no-model, no-git, no-deployment contracts")
        if not allowed_argv or type(max_processes) is not int or not 1 <= max_processes <= 128:
            raise AcaSandboxError("dispatch contract does not authorize a bounded process execution")
        limits = normalized_contract["limits"]
        if (
            limits["wall_seconds"] > self.spec.max_runtime_seconds
            or limits["cpu_seconds"] > self.spec.max_runtime_seconds
            or limits["memory_mb"] > self.spec.memory_mib
            or limits["max_output_bytes"] > _MAX_OUTPUT_BYTES
        ):
            raise AcaSandboxError("dispatch resource limits exceed the pinned ACA sandbox specification")

        argv = self.command_provider(normalized_contract)
        if (
            not isinstance(argv, list)
            or not argv
            or len(argv) > 128
            or any(not isinstance(item, str) or not item or "\x00" in item or len(item) > 4096 for item in argv)
            or sum(len(item) for item in argv) > _MAX_ARGV_TOTAL_CHARS
            or argv not in allowed_argv
        ):
            raise AcaSandboxError("command_provider must return one exact argv authorized by the dispatch contract")

        verify_workspace_artifact(self.artifact_store, workspace)
        archive = self.artifact_store.get_bytes(workspace["artifact_digest"])
        runner_payload = {
            "argv": argv,
            "allowed_argv": allowed_argv,
            "limits": {
                "wall_seconds": limits["wall_seconds"],
                "cpu_seconds": limits["cpu_seconds"],
                "memory_mb": limits["memory_mb"],
                "max_output_bytes": limits["max_output_bytes"],
            },
            "max_processes": max_processes,
            "workspace": "/tmp/sf-workspace",
        }
        encoded_payload = base64.urlsafe_b64encode(
            json.dumps(runner_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        command = (
            "PYTHONPATH=/tmp/sf-lib python -m software_factory.sandbox_command_runner "
            "--payload-base64 " + encoded_payload
        )
        if len(command) > _MAX_COMMAND_CHARS:
            raise AcaSandboxError("sandbox runner payload exceeds the bounded command length")
        if self.client.verify_disk_image(self.spec.disk_image_id, self.spec.image_digest) is not True:
            raise AcaSandboxError("disk image content digest does not match the pinned image digest")

        sandbox_id: str | None = None
        try:
            created_sandbox_id = self.client.create_sandbox(self.spec.create_request)
            if not isinstance(created_sandbox_id, str) or not created_sandbox_id:
                raise AcaSandboxError("ACA Sandbox client returned an invalid sandbox ID")
            sandbox_id = created_sandbox_id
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

            outer_result = self.client.execute(
                sandbox_id,
                command,
                timeout_seconds=limits["wall_seconds"],
            )
            if not isinstance(outer_result, ExecutionResult) or outer_result.exit_code != 0:
                raise AcaSandboxError("trusted sandbox command runner could not be started")
            if len(outer_result.stdout.encode("utf-8")) + len(outer_result.stderr.encode("utf-8")) > limits["max_output_bytes"] + 4096:
                raise AcaSandboxError("sandbox command runner response exceeded its bounded output envelope")
            try:
                execution = json.loads(outer_result.stdout)
            except json.JSONDecodeError as error:
                raise AcaSandboxError("sandbox command runner returned invalid JSON") from error
            if not isinstance(execution, dict) or set(execution) != {
                "exit_code", "stdout", "stderr", "timed_out", "output_limited"
            }:
                raise AcaSandboxError("sandbox command runner returned an invalid result schema")
            if (
                type(execution["exit_code"]) is not int
                or not isinstance(execution["stdout"], str)
                or not isinstance(execution["stderr"], str)
                or type(execution["timed_out"]) is not bool
                or type(execution["output_limited"]) is not bool
            ):
                raise AcaSandboxError("sandbox command runner returned invalid result fields")
            output_size = len(execution["stdout"].encode("utf-8")) + len(execution["stderr"].encode("utf-8"))
            if output_size > limits["max_output_bytes"]:
                raise AcaSandboxError("sandbox command runner exceeded the authorized output limit")
            if (
                execution["timed_out"] and execution["output_limited"]
                or execution["timed_out"] and execution["exit_code"] != 124
                or execution["output_limited"] and execution["exit_code"] != 125
            ):
                raise AcaSandboxError("sandbox command runner termination flags are inconsistent")
            return ExecutionResult(
                exit_code=execution["exit_code"],
                stdout=execution["stdout"],
                stderr=execution["stderr"],
            )
        finally:
            if sandbox_id is not None and self.client.delete_sandbox(sandbox_id) is not True:
                raise AcaSandboxCleanupError("ACA Sandbox deletion was not confirmed")
