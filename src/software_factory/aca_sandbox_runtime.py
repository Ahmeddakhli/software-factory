"""Fail-closed ACA Sandbox runtime adapter contract.

No Azure SDK or CLI dependency is imported here. A concrete provider must
implement the client protocol in an isolated, pinned environment.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Protocol

from software_factory.artifacts import ArtifactStore
from software_factory.build_artifacts import BuildArtifactError, validate_static_build_tree
from software_factory.runtime import ExecutionResult, RuntimeNotQualified
from software_factory.workspace import verify_workspace_artifact
from software_factory.sandbox import load_attestation_trust_store, load_proof_report_file, validate_proof_report
from software_factory.workspace_extract import safe_extract_workspace_archive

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


@dataclass(frozen=True)
class BuildArtifactTransferResult:
    """Untrusted build-output archive returned by the sandbox data plane."""

    archive_bytes: bytes
    manifest_digest: str
    file_count: int
    source_repository: str
    source_revision: str

    def __post_init__(self) -> None:
        if not isinstance(self.archive_bytes, bytes) or not self.archive_bytes:
            raise ValueError("build output archive must be non-empty bytes")
        if len(self.archive_bytes) > 25 * 1024 * 1024:
            raise ValueError("build output archive exceeds the 25 MiB handoff limit")
        if not isinstance(self.manifest_digest, str) or not _HEX_DIGEST.fullmatch(self.manifest_digest):
            raise ValueError("build output manifest_digest must be a lowercase SHA-256 digest")
        if type(self.file_count) is not int or not 1 <= self.file_count <= 20_000:
            raise ValueError("build output file_count must be between 1 and 20,000")
        if not isinstance(self.source_repository, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.source_repository
        ):
            raise ValueError("build output source_repository must be an owner/repository identifier")
        if not isinstance(self.source_revision, str) or not re.fullmatch(
            r"(?:[0-9a-f]{40}|[0-9a-f]{64})", self.source_revision
        ):
            raise ValueError("build output source_revision must be a lowercase Git commit SHA")


def _validate_build_output_request(value: Any) -> str:
    if not isinstance(value, dict) or set(value) != {"directory"}:
        raise ValueError("build_output must contain exactly one relative directory field")
    directory = value["directory"]
    if not isinstance(directory, str) or not directory or "\\" in directory:
        raise ValueError("build output directory must be a safe relative POSIX path")
    path = PurePosixPath(directory)
    if (
        path.is_absolute()
        or not path.parts
        or len(directory) > 256
        or path.as_posix() != directory
        or any(part in {"", ".", ".."} for part in path.parts)
        or any(part.lower() in {".git", ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".docker", ".config", ".terraform", "secrets"} or part.lower().startswith(".env") for part in path.parts)
        or any(ord(char) < 32 for char in directory)
    ):
        raise ValueError("build output directory must be a safe relative POSIX path")
    return directory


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

    def execute_argv(
        self,
        sandbox_id: str,
        argv: list[str],
        *,
        timeout_seconds: int,
        cpu_seconds: int,
        max_output_bytes: int,
    ) -> ExecutionResult: ...

    def collect_build_output(
        self,
        sandbox_id: str,
        output_directory: str,
        *,
        source_repository: str,
        source_revision: str,
    ) -> BuildArtifactTransferResult: ...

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
        command_provider: Callable[[dict[str, Any]], str],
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
        workspace = contract.get("workspace")
        if not isinstance(workspace, dict):
            raise ValueError("dispatch contract must include a verified workspace descriptor")
        if not isinstance(workspace.get("source_repository"), str) or not isinstance(
            workspace.get("source_revision"), str
        ):
            raise ValueError("ACA Sandbox execution requires repository-bound immutable source provenance")
        build_output_request = contract.get("build_output")
        output_directory = (
            _validate_build_output_request(build_output_request)
            if build_output_request is not None else None
        )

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

            result = self.client.execute_argv(
                sandbox_id,
                ["/bin/bash", "-lc", command],
                timeout_seconds=max(1, self.spec.max_runtime_seconds - 5),
                cpu_seconds=self.spec.max_runtime_seconds,
                max_output_bytes=64 * 1024,
            )
            if not isinstance(result, ExecutionResult):
                raise TypeError("ACA Sandbox client must return ExecutionResult")

            if output_directory is None or result.exit_code != 0:
                return result

            collector = getattr(self.client, "collect_build_output", None)
            if not callable(collector):
                raise AcaSandboxError("ACA Sandbox client does not support verified build-output collection")
            build_output = collector(
                sandbox_id,
                output_directory,
                source_repository=workspace["source_repository"],
                source_revision=workspace["source_revision"],
            )
            if not isinstance(build_output, BuildArtifactTransferResult):
                raise AcaSandboxError("build-output collection returned an invalid transfer result")
            if (
                build_output.source_repository != workspace["source_repository"]
                or build_output.source_revision != workspace["source_revision"]
            ):
                raise AcaSandboxError("build output provenance does not match the approved source revision")

            archive_digest = hashlib.sha256(build_output.archive_bytes).hexdigest()
            with tempfile.TemporaryDirectory(prefix="sf-build-output-") as temporary:
                extracted = Path(temporary) / "output"
                extraction = safe_extract_workspace_archive(
                    build_output.archive_bytes,
                    extracted,
                    expected_archive_digest=archive_digest,
                    expected_manifest_digest=build_output.manifest_digest,
                    expected_source_repository=workspace["source_repository"],
                    expected_source_revision=workspace["source_revision"],
                )
                if extraction.file_count != build_output.file_count:
                    raise AcaSandboxError("build-output file count does not match its verified manifest")
                try:
                    tree = validate_static_build_tree(extracted)
                except BuildArtifactError as error:
                    raise AcaSandboxError(str(error)) from error
                if tree["file_count"] != build_output.file_count:
                    raise AcaSandboxError("static build output file count does not match its verified manifest")

            archive_record = self.artifact_store.put_bytes(build_output.archive_bytes)
            descriptor = {
                "schema_version": 1,
                "format": "software-factory-static-build",
                "profile": "static_spa",
                "output_directory": output_directory,
                "archive_digest": archive_record["digest"],
                "manifest_digest": build_output.manifest_digest,
                "file_count": build_output.file_count,
                "source_repository": build_output.source_repository,
                "source_revision": build_output.source_revision,
                "entrypoint": "index.html",
            }
            descriptor_bytes = json.dumps(
                descriptor, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
            descriptor_record = self.artifact_store.put_bytes(descriptor_bytes)
            return ExecutionResult(
                result.exit_code,
                result.stdout,
                result.stderr,
                (*result.artifacts, descriptor_record["digest"]),
            )
        finally:
            if sandbox_id is not None and self.client.delete_sandbox(sandbox_id) is not True:
                raise AcaSandboxCleanupError("ACA Sandbox deletion was not confirmed")
