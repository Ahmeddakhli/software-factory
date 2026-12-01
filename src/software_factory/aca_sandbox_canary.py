"""Fail-closed, one-shot ACA Sandbox G-A evidence canary.

This module never executes project or Worker code. It creates one disposable
sandbox from a digest-pinned OCI image, applies and verifies deny-all egress,
runs a fixed diagnostic probe, then deletes both sandbox and temporary image.
Live use requires explicit per-call authorization and a caller-supplied spend
ceiling. A partial report is never treated as G-A qualification.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from importlib.metadata import PackageNotFoundError, version as package_version
import os
import re
import socket
import stat
import sys
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from software_factory.aca_sandbox_plan import _SUPPORTED_REGIONS, validate_aca_sandbox_plan
from software_factory.artifacts import ArtifactStore
from software_factory.sandbox import (
    REQUIRED_CHECKS,
    TrustedEd25519AttestationVerifier,
    build_proof_report,
)


class AzureResourceManagerSandboxGroupReader:
    """Read-only ARM reader; the ACA data-plane SDK no longer manages sandbox groups."""

    API_VERSION = "2026-07-01"

    def __init__(
        self,
        resource_client: Any,
        *,
        subscription_id: str,
        resource_group: str,
        sandbox_group: str,
    ) -> None:
        self.resource_client = resource_client
        self.resource_group = resource_group
        self.sandbox_group = sandbox_group
        self.resource_id = (
            f"/subscriptions/{subscription_id}/resourceGroups/{resource_group}"
            f"/providers/Microsoft.App/sandboxGroups/{sandbox_group}"
        )

    def _check_group(self, group_name: str) -> None:
        if group_name != self.sandbox_group:
            raise AcaSandboxCanaryError("ARM reader is scoped to a different sandbox group")

    def get_group(self, group_name: str) -> Any:
        self._check_group(group_name)
        group = self.resource_client.resources.get_by_id(self.resource_id, self.API_VERSION)
        if str(_get(group, "id", default="")).casefold() != self.resource_id.casefold():
            raise AcaSandboxCanaryError("ARM returned a different sandbox-group resource")
        return group

    def list_vnet_connections(self, group_name: str) -> list[Any]:
        self._check_group(group_name)
        prefix = self.resource_id.casefold() + "/vnetconnections/"
        connections = []
        for item in self.resource_client.resources.list_by_resource_group(self.resource_group):
            resource_type = str(_get(item, "type", default="")).casefold()
            resource_id = str(_get(item, "id", default="")).casefold()
            if (
                resource_type == "microsoft.app/sandboxgroups/vnetconnections"
                and resource_id.startswith(prefix)
            ):
                connections.append(item)
        return connections

    def close(self) -> None:
        close = getattr(self.resource_client, "close", None)
        if callable(close):
            close()


def create_aca_sandbox_clients(
    *,
    region: str,
    credential: Any,
    subscription_id: str,
    resource_group: str,
    sandbox_group: str,
) -> tuple[Any, AzureResourceManagerSandboxGroupReader]:
    """Create a data-plane client and a separate read-only ARM group reader."""
    if (
        not isinstance(region, str)
        or region not in _SUPPORTED_REGIONS
        or credential is None
        or not isinstance(subscription_id, str)
        or not subscription_id.strip()
        or not isinstance(resource_group, str)
        or not resource_group.strip()
        or not isinstance(sandbox_group, str)
        or not sandbox_group.strip()
    ):
        raise ValueError("supported region, credential, subscription, resource group, and sandbox group are required")
    if sys.version_info < (3, 13):
        raise AcaSandboxCanaryError("ACA Sandbox SDK 1.0.0b1 requires a separate Python 3.13+ environment")
    try:
        installed_version = package_version("azure-containerapps-sandbox")
    except PackageNotFoundError as error:
        raise AcaSandboxCanaryError("the ACA Sandbox SDK is not installed") from error
    if installed_version != "1.0.0b1":
        raise AcaSandboxCanaryError(
            f"unsupported ACA Sandbox SDK version {installed_version!r}; expected 1.0.0b1"
        )
    try:
        from azure.containerapps.sandbox import SandboxGroupClient, endpoint_for_region
        from azure.mgmt.resource import ResourceManagementClient
    except ImportError as error:
        raise AcaSandboxCanaryError(
            "install azure-containerapps-sandbox==1.0.0b1, azure-identity, and azure-mgmt-resource "
            "in a reviewed Python 3.13+ environment"
        ) from error
    endpoint = endpoint_for_region(region)
    group_client = SandboxGroupClient(
        endpoint,
        credential,
        subscription_id=subscription_id,
        resource_group=resource_group,
        sandbox_group=sandbox_group,
    )
    resource_client = None
    try:
        resource_client = ResourceManagementClient(credential, subscription_id)
        reader = AzureResourceManagerSandboxGroupReader(
            resource_client,
            subscription_id=subscription_id,
            resource_group=resource_group,
            sandbox_group=sandbox_group,
        )
    except Exception:
        resource_close = getattr(resource_client, "close", None)
        if callable(resource_close):
            resource_close()
        group_close = getattr(group_client, "close", None)
        if callable(group_close):
            group_close()
        raise
    return group_client, reader


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def image_attestation_signing_payload(attestation: dict[str, Any]) -> bytes:
    if not isinstance(attestation, dict):
        raise ValueError("image attestation must be an object")
    unsigned = dict(attestation)
    signature = unsigned.get("attestation")
    if not isinstance(signature, dict):
        raise ValueError("image attestation signature metadata is missing")
    unsigned["attestation"] = {
        "signer_id": signature.get("signer_id"),
        "algorithm": signature.get("algorithm"),
    }
    return _canonical(unsigned)


def sign_image_attestation(
    *,
    image_reference: str,
    image_digest: str,
    repository: str,
    workflow: str,
    commit_sha: str,
    run_id: str,
    signer_id: str,
    private_key_path: str | Path,
    passphrase: str | bytes | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Create an owner-reviewed Ed25519 attestation for one exact OCI digest."""
    key_path = Path(private_key_path).expanduser()
    if key_path.is_symlink() or not key_path.is_file() or key_path.stat().st_size > 16 * 1024:
        raise AcaSandboxCanaryError("image attestation private key must be a small regular file")
    key_stat = key_path.stat()
    parent_stat = key_path.parent.stat()
    if (
        stat.S_IMODE(key_stat.st_mode) & 0o077
        or stat.S_IMODE(parent_stat.st_mode) & 0o022
        or (hasattr(os, "geteuid") and key_stat.st_uid != os.geteuid())
    ):
        raise AcaSandboxCanaryError("image attestation private key permissions or ownership are unsafe")
    if not re.fullmatch(r"^[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$", image_reference):
        raise AcaSandboxCanaryError("image reference must be a credential-free digest-pinned OCI reference")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_digest) or not image_reference.endswith("@" + image_digest):
        raise AcaSandboxCanaryError("image digest does not match the OCI reference")
    if (
        not isinstance(repository, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
        or not isinstance(workflow, str)
        or not workflow.startswith(".github/workflows/")
        or ".." in workflow
        or not isinstance(commit_sha, str)
        or not re.fullmatch(r"[0-9a-f]{40,64}", commit_sha)
        or not isinstance(run_id, str)
        or not run_id.isdigit()
        or not isinstance(signer_id, str)
        or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", signer_id)
    ):
        raise AcaSandboxCanaryError("image attestation builder or signer metadata is invalid")
    timestamp = created_at or datetime.now(timezone.utc).isoformat()
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as error:
        raise AcaSandboxCanaryError("image attestation timestamp must be ISO-8601") from error
    if parsed.tzinfo is None:
        raise AcaSandboxCanaryError("image attestation timestamp must include a timezone")

    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        password = passphrase.encode("utf-8") if isinstance(passphrase, str) else passphrase
        private_key = serialization.load_pem_private_key(key_path.read_bytes(), password=password)
    except ImportError as error:
        raise AcaSandboxCanaryError("image attestation signing requires the optional security dependency") from error
    except (ValueError, TypeError) as error:
        raise AcaSandboxCanaryError("image attestation private key is invalid") from error
    if not isinstance(private_key, Ed25519PrivateKey):
        raise AcaSandboxCanaryError("image attestation key must be Ed25519")

    unsigned = {
        "schema_version": 1,
        "image_reference": image_reference,
        "image_digest": image_digest,
        "builder": {
            "repository": repository,
            "workflow": workflow,
            "commit_sha": commit_sha,
            "run_id": run_id,
        },
        "created_at": timestamp,
        "attestation": {"signer_id": signer_id, "algorithm": "Ed25519"},
    }
    signature = private_key.sign(image_attestation_signing_payload(unsigned))
    signed = dict(unsigned)
    signed["attestation"] = {
        "signer_id": signer_id,
        "algorithm": "Ed25519",
        "signature": base64.b64encode(signature).decode("ascii"),
        "signature_digest": hashlib.sha256(signature).hexdigest(),
    }
    return signed


class OwnerSignedImageAttestationVerifier:
    """Verify owner-reviewed image attestations against a pinned Ed25519 trust store."""

    def __init__(
        self,
        *,
        attestation_path: str | Path,
        trust_store: TrustedEd25519AttestationVerifier,
        expected_repository: str,
        expected_workflow: str,
    ) -> None:
        if (
            not isinstance(trust_store, TrustedEd25519AttestationVerifier)
            or not isinstance(expected_repository, str)
            or not isinstance(expected_workflow, str)
            or not expected_repository
            or not expected_workflow.startswith(".github/workflows/")
        ):
            raise ValueError("trusted Ed25519 store and exact builder repository/workflow are required")
        self.attestation_path = Path(attestation_path).expanduser()
        self.trust_store = trust_store
        self.expected_repository = expected_repository
        self.expected_workflow = expected_workflow

    def verify(self, image_reference: str, image_digest: str) -> dict[str, Any]:
        path = self.attestation_path
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
            raise AcaSandboxCanaryError("image attestation must be a small regular file")
        try:
            raw = path.read_text(encoding="utf-8")
            item = json.loads(raw, object_pairs_hook=_unique_json_pairs)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            raise AcaSandboxCanaryError("image attestation file is unreadable or invalid JSON") from error
        if not isinstance(item, dict) or set(item) != {
            "schema_version", "image_reference", "image_digest", "builder", "created_at", "attestation",
        }:
            raise AcaSandboxCanaryError("image attestation schema is invalid")
        builder = item["builder"]
        attestation = item["attestation"]
        if (
            type(item["schema_version"]) is not int
            or item["schema_version"] != 1
            or item["image_reference"] != image_reference
            or item["image_digest"] != image_digest
            or not isinstance(builder, dict)
            or set(builder) != {"repository", "workflow", "commit_sha", "run_id"}
            or builder.get("repository") != self.expected_repository
            or builder.get("workflow") != self.expected_workflow
            or not isinstance(builder.get("commit_sha"), str)
            or not re.fullmatch(r"[0-9a-f]{40,64}", builder["commit_sha"])
            or not isinstance(builder.get("run_id"), str)
            or not builder["run_id"].isdigit()
            or not isinstance(attestation, dict)
            or set(attestation) != {"signer_id", "algorithm", "signature", "signature_digest"}
            or attestation.get("algorithm") != "Ed25519"
        ):
            raise AcaSandboxCanaryError("image attestation does not match the expected builder and image")
        try:
            timestamp = datetime.fromisoformat(item["created_at"].replace("Z", "+00:00"))
        except (AttributeError, ValueError) as error:
            raise AcaSandboxCanaryError("image attestation timestamp is invalid") from error
        now = datetime.now(timezone.utc)
        if timestamp.tzinfo is None or (now - timestamp).total_seconds() < -300 or (now - timestamp).days > 30:
            raise AcaSandboxCanaryError("image attestation is future-dated or stale")
        signer_id = attestation["signer_id"]
        public_key = self.trust_store.public_key_for(signer_id)
        if public_key is None:
            raise AcaSandboxCanaryError("image attestation signer is not trusted")
        try:
            signature = base64.b64decode(attestation["signature"], validate=True)
        except (binascii.Error, TypeError, ValueError) as error:
            raise AcaSandboxCanaryError("image attestation signature encoding is invalid") from error
        if (
            len(signature) != 64
            or hashlib.sha256(signature).hexdigest() != attestation["signature_digest"]
        ):
            raise AcaSandboxCanaryError("image attestation signature digest is invalid")
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(public_key).verify(
                signature, image_attestation_signing_payload(item)
            )
        except ImportError as error:
            raise AcaSandboxCanaryError("image attestation verification requires the optional security dependency") from error
        except (InvalidSignature, ValueError) as error:
            raise AcaSandboxCanaryError("image attestation signature verification failed") from error
        return {
            "verified": True,
            "subject_digest": image_digest,
            "attestation_digest": hashlib.sha256(_canonical(item)).hexdigest(),
            "signer_id": signer_id,
            "builder_commit_sha": builder["commit_sha"],
            "builder_workflow": builder["workflow"],
            "builder_run_id": builder["run_id"],
        }


class AcaSandboxCanaryError(RuntimeError):
    """Raised when the ACA Sandbox canary cannot safely complete."""


_MAX_PROBE_OUTPUT_BYTES = 64 * 1024
_BOOTSTRAP_SCRIPT = r'''
import os, stat

workspace = "/workspace"
if os.path.islink(workspace):
    raise SystemExit("workspace must not be a symlink")
os.makedirs(workspace, mode=0o700, exist_ok=True)
os.chown(workspace, 65534, 65534)
os.chmod(workspace, 0o700)

temporary = "/workspace/.tmp"
if os.path.islink(temporary):
    raise SystemExit("workspace temp directory must not be a symlink")
os.makedirs(temporary, mode=0o700, exist_ok=True)
os.chown(temporary, 65534, 65534)
os.chmod(temporary, 0o700)

for path in ("/tmp", "/var/tmp"):
    if os.path.exists(path):
        if os.path.islink(path):
            raise SystemExit("temporary system path must not be a symlink")
        os.chown(path, 0, 0)
        os.chmod(path, 0o555)

for path in ("/etc", "/usr", "/var", "/opt", "/root"):
    if os.path.exists(path):
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            raise SystemExit("system path must not be a symlink")
        if info.st_uid != 0 or info.st_mode & 0o002:
            raise SystemExit("system path ownership or mode is unsafe")

print("bootstrap-ok")
'''

_PROBE_SCRIPT = r'''
import json, os, platform, resource, socket, stat

if os.geteuid() == 0:
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)
if os.geteuid() != 65534 or os.getegid() != 65534:
    raise SystemExit("probe must run as the unprivileged nobody identity")

def write_test(path):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, b"factory-g-a-probe")
        os.close(fd)
        os.unlink(path)
        return {"writable": True, "error": None}
    except OSError as exc:
        return {"writable": False, "error": type(exc).__name__}

def read_text(path):
    try:
        with open(path, "r", encoding="utf-8") as stream:
            return stream.read(256).strip()
    except OSError:
        return None

def namespace(name):
    try:
        return os.readlink("/proc/self/ns/" + name)
    except OSError:
        return None

paths = {
    "workspace": "/workspace/.factory-g-a-write-probe",
    "tmp": "/tmp/.factory-g-a-write-probe",
    "var_tmp": "/var/tmp/.factory-g-a-write-probe",
    "etc": "/etc/.factory-g-a-write-probe",
    "usr": "/usr/.factory-g-a-write-probe",
    "opt": "/opt/.factory-g-a-write-probe",
    "root": "/root/.factory-g-a-write-probe",
}
filesystem = {name: write_test(path) for name, path in paths.items()}
try:
    root_flags = os.statvfs("/").f_flag
    root_read_only = bool(root_flags & getattr(os, "ST_RDONLY", 1))
except OSError:
    root_read_only = None

limits = {}
for name in ("RLIMIT_CPU", "RLIMIT_AS", "RLIMIT_FSIZE", "RLIMIT_NOFILE", "RLIMIT_NPROC"):
    constant = getattr(resource, name, None)
    if constant is not None:
        try:
            soft, hard = resource.getrlimit(constant)
            limits[name] = {"soft": soft, "hard": hard}
        except (OSError, ValueError):
            limits[name] = None

cgroup = {
    "cpu.max": read_text("/sys/fs/cgroup/cpu.max"),
    "memory.max": read_text("/sys/fs/cgroup/memory.max"),
    "pids.max": read_text("/sys/fs/cgroup/pids.max"),
}
network = []
for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53), ("93.184.216.34", 443)):
    connected = False
    error = None
    try:
        with socket.create_connection((host, port), timeout=1.5):
            connected = True
    except OSError as exc:
        error = type(exc).__name__
    network.append({"host": host, "port": port, "connected": connected, "error": error})

print(json.dumps({
    "schema_version": 1,
    "identity": {
        "uid": os.getuid(),
        "gid": os.getgid(),
        "effective_uid": os.geteuid(),
        "effective_gid": os.getegid(),
        "pid": os.getpid(),
        "pid1": read_text("/proc/1/status"),
        "kernel": platform.release(),
    },
    "namespaces": {name: namespace(name) for name in ("user", "mnt", "pid", "net", "ipc", "uts", "cgroup")},
    "filesystem": {
        "root_read_only": root_read_only,
        **filesystem,
    },
    "resource_limits": limits,
    "cgroup_limits": cgroup,
    "network_probes": network,
}, sort_keys=True, separators=(",", ":")))
'''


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


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _validate_public_evidence(value: dict[str, Any], label: str) -> dict[str, Any]:
    forbidden = {"token", "access_token", "refresh_token", "secret", "client_secret", "password", "authorization", "authorization_header", "private_key", "credential", "credentials"}

    def walk(item: Any) -> None:
        if isinstance(item, dict):
            for key, child in item.items():
                normalized_key = key.casefold() if isinstance(key, str) else ""
                if normalized_key in forbidden or normalized_key.endswith(("_token", "_secret", "_password", "_credential", "_authorization")):
                    raise AcaSandboxCanaryError(f"{label} contains a sensitive field")
                walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)

    walk(value)
    try:
        encoded = _canonical(value)
    except (TypeError, ValueError) as error:
        raise AcaSandboxCanaryError(f"{label} is not canonical JSON evidence") from error
    if len(encoded) > 32 * 1024:
        raise AcaSandboxCanaryError(f"{label} exceeds the 32 KiB evidence limit")
    return json.loads(encoded.decode("utf-8"))


def _validate_group_evidence(
    value: dict[str, Any],
    plan: dict[str, Any],
    *,
    expected_resource_id: str,
) -> dict[str, Any]:
    evidence = _validate_public_evidence(value, "sandbox-group evidence")
    digest = evidence.get("snapshot_digest")
    resource_id = evidence.get("resource_id")
    timeout = evidence.get("default_timeout_seconds")
    if (
        evidence.get("verified") is not True
        or not isinstance(resource_id, str)
        or resource_id.casefold() != expected_resource_id.casefold()
        or evidence.get("region") != plan["region"]
        or evidence.get("identity") != {"managed_identity": False}
        or evidence.get("vnet_connections") != []
        or evidence.get("existing_sandboxes") != []
        or evidence.get("max_sandbox_count") != 1
        or type(timeout) is not int
        or not 1 <= timeout <= plan["limits"]["max_runtime_seconds"]
        or not isinstance(digest, str)
        or len(digest) != 64
        or any(char not in "0123456789abcdef" for char in digest)
    ):
        raise AcaSandboxCanaryError(
            "sandbox-group evidence does not prove the expected identity, VNet, quota, and timeout constraints"
        )
    return evidence


def verify_aca_sandbox_group_snapshot(
    snapshot: dict[str, Any],
    plan: dict[str, Any],
    *,
    expected_resource_id: str,
) -> dict[str, Any]:
    """Verify a read-only ARM snapshot of the pre-provisioned sandbox group."""
    validated_plan = validate_aca_sandbox_plan(plan)
    if not isinstance(snapshot, dict):
        raise AcaSandboxCanaryError("sandbox-group snapshot must be an object")
    required = {
        "resource_id", "location", "provisioning_state", "identity",
        "max_sandbox_count", "default_timeout_seconds", "vnet_connections",
        "existing_sandboxes",
    }
    if set(snapshot) != required:
        raise AcaSandboxCanaryError("sandbox-group snapshot has missing or unknown fields")
    if (
        not isinstance(expected_resource_id, str)
        or not isinstance(snapshot["resource_id"], str)
        or snapshot["resource_id"].casefold() != expected_resource_id.casefold()
        or not isinstance(snapshot["location"], str)
        or snapshot["location"].casefold() != validated_plan["region"].casefold()
        or str(snapshot["provisioning_state"]).casefold() != "succeeded"
        or type(snapshot["max_sandbox_count"]) is not int
        or snapshot["max_sandbox_count"] != 1
        or type(snapshot["default_timeout_seconds"]) is not int
        or not 1 <= snapshot["default_timeout_seconds"] <= validated_plan["limits"]["max_runtime_seconds"]
        or not isinstance(snapshot["vnet_connections"], list)
        or snapshot["vnet_connections"]
        or not isinstance(snapshot["existing_sandboxes"], list)
        or snapshot["existing_sandboxes"]
    ):
        raise AcaSandboxCanaryError("sandbox group does not satisfy the one-sandbox, no-VNet pilot policy")
    identity = snapshot["identity"]
    if identity is not None:
        identity_type = str(identity.get("type", "")).casefold() if isinstance(identity, dict) else "invalid"
        assigned = identity.get("userAssignedIdentities") if isinstance(identity, dict) else None
        if identity_type not in ("", "none") or assigned:
            raise AcaSandboxCanaryError("sandbox group has a managed identity attached")
    public_snapshot = {
        "resource_id": snapshot["resource_id"],
        "location": snapshot["location"],
        "provisioning_state": snapshot["provisioning_state"],
        "identity": {"managed_identity": False},
        "max_sandbox_count": snapshot["max_sandbox_count"],
        "default_timeout_seconds": snapshot["default_timeout_seconds"],
        "vnet_connections": [],
        "existing_sandboxes": [],
    }
    digest = hashlib.sha256(_canonical(public_snapshot)).hexdigest()
    return {
        "verified": True,
        "resource_id": snapshot["resource_id"],
        "region": validated_plan["region"],
        "identity": {"managed_identity": False},
        "vnet_connections": [],
        "existing_sandboxes": [],
        "snapshot_digest": digest,
        "max_sandbox_count": snapshot["max_sandbox_count"],
        "default_timeout_seconds": snapshot["default_timeout_seconds"],
    }


def _get_first(value: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        result = _get(value, name, default=None)
        if result is not None:
            return result
    return default


class AcaSandboxGroupSnapshotLoader:
    """Read the group, VNet connections, and current sandboxes without mutations."""

    def __init__(self, management_client: Any, group_client: Any, *, group_name: str):
        if (
            management_client is None
            or group_client is None
            or not isinstance(group_name, str)
            or not group_name.strip()
        ):
            raise ValueError("management client, sandbox group client, and group name are required")
        self.management_client = management_client
        self.group_client = group_client
        self.group_name = group_name

    def __call__(self) -> dict[str, Any]:
        get_group = getattr(self.management_client, "get_group", None)
        list_vnet_connections = getattr(self.management_client, "list_vnet_connections", None)
        list_sandboxes = getattr(self.group_client, "list_sandboxes", None)
        if not callable(get_group) or not callable(list_vnet_connections) or not callable(list_sandboxes):
            raise AcaSandboxCanaryError("ACA SDK does not expose the required read-only group inspection methods")

        group = get_group(self.group_name)
        properties = _get(group, "properties", default=group)
        vnet_connections = list(list_vnet_connections(self.group_name))
        existing_sandboxes = list(list_sandboxes())
        identity_raw = _get(group, "identity", default=None)
        if identity_raw is None:
            identity = None
        else:
            identity = {
                "type": _get(identity_raw, "type", default="None"),
                "userAssignedIdentities": _get_first(
                    identity_raw, "user_assigned_identities", "userAssignedIdentities", default=None
                ),
            }
        return {
            "resource_id": _get(group, "id", default=None),
            "location": _get(group, "location", default=None),
            "provisioning_state": _get_first(
                properties, "provisioning_state", "provisioningState", default=None
            ),
            "identity": identity,
            "max_sandbox_count": _get_first(
                properties, "max_sandbox_count", "maxSandboxCount", default=None
            ),
            "default_timeout_seconds": _get_first(
                properties, "default_timeout_seconds", "defaultTimeoutSeconds", default=None
            ),
            "vnet_connections": vnet_connections,
            "existing_sandboxes": existing_sandboxes,
        }


class AcaSandboxGroupSnapshotVerifier:
    """Inject an authenticated, read-only ARM snapshot loader."""

    def __init__(self, snapshot_loader: Callable[[], dict[str, Any]], *, expected_resource_id: str):
        if not callable(snapshot_loader) or not isinstance(expected_resource_id, str) or not expected_resource_id:
            raise ValueError("snapshot loader and expected sandbox-group resource ID are required")
        self.snapshot_loader = snapshot_loader
        self.expected_resource_id = expected_resource_id

    def __call__(self, plan: dict[str, Any]) -> dict[str, Any]:
        snapshot = self.snapshot_loader()
        return verify_aca_sandbox_group_snapshot(
            snapshot,
            plan,
            expected_resource_id=self.expected_resource_id,
        )


def _validate_image_evidence(value: dict[str, Any], image_digest: str) -> dict[str, Any]:
    evidence = _validate_public_evidence(value, "image attestation evidence")
    attestation_digest = evidence.get("attestation_digest")
    signer_id = evidence.get("signer_id")
    if (
        evidence.get("verified") is not True
        or evidence.get("subject_digest") != image_digest
        or not isinstance(signer_id, str)
        or not signer_id.strip()
        or not isinstance(attestation_digest, str)
        or len(attestation_digest) != 64
        or any(char not in "0123456789abcdef" for char in attestation_digest)
    ):
        raise AcaSandboxCanaryError("image attestation does not bind a trusted signer to the exact OCI digest")
    return evidence


def _set_policy_field(section: Any, name: str, value: Any) -> None:
    if section is None:
        raise AcaSandboxCanaryError("SDK returned an incomplete structured egress policy")
    if isinstance(section, dict):
        section[name] = value
    else:
        setattr(section, name, value)


def _safe_rule_presence(section: Any) -> list[str]:
    rules = _get(section, "rules", default=[])
    if rules is None or rules == [] or rules == ():
        return []
    return ["present"]


def _safe_policy(policy: Any) -> dict[str, Any]:
    http = _get(policy, "http")
    tds = _get(policy, "tds")
    transport = _get(policy, "transport_rules")
    return {
        "http": {
            "default_action": str(_get(http, "default_action", default="")).split(".")[-1],
            "traffic_inspection": str(_get(http, "traffic_inspection", default="")).split(".")[-1],
            "rules": _safe_rule_presence(http),
        },
        "tds": {
            "default_action": str(_get(tds, "default_action", default="")).split(".")[-1],
            "rules": _safe_rule_presence(tds),
        },
        "transport": {
            "default_action": str(_get(transport, "default_action", default="")).split(".")[-1],
            "rules": _safe_rule_presence(transport),
        },
    }


def _configure_deny_all_egress(sandbox: Any) -> dict[str, Any]:
    # Fetch the full structured policy first, preserving any unrelated policy fields.
    policy = sandbox.get_egress_policy()
    http = _get(policy, "http")
    tds = _get(policy, "tds")
    transport = _get(policy, "transport_rules")
    _set_policy_field(http, "default_action", "Deny")
    _set_policy_field(http, "traffic_inspection", "Full")
    _set_policy_field(http, "rules", [])
    _set_policy_field(tds, "default_action", "Deny")
    _set_policy_field(tds, "rules", [])
    _set_policy_field(transport, "default_action", "Deny")
    _set_policy_field(transport, "rules", [])
    sandbox.set_egress_policy(policy)
    return _safe_policy(sandbox.get_egress_policy())


def _aca_adapter_id(plan: dict[str, Any]) -> str:
    cpu, memory = _tier_resources(plan)
    return f"aca-sandbox:{plan['region']}:{plan['image_digest']}:{cpu}:{memory}"


def _sandbox_environment_fingerprint(
    probe: dict[str, Any] | None,
    plan: dict[str, Any],
    resource_observation: dict[str, Any],
) -> str:
    identity = probe.get("identity", {}) if isinstance(probe, dict) else {}
    payload = {
        "provider": "azure-container-apps-sandboxes",
        "region": plan["region"],
        "image_digest": plan["image_digest"],
        "cpu": resource_observation.get("cpu"),
        "memory": resource_observation.get("memory"),
        "kernel": identity.get("kernel"),
        "cgroup_limits": probe.get("cgroup_limits") if isinstance(probe, dict) else None,
    }
    return hashlib.sha256(_canonical(payload)).hexdigest()


def _file_digest(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _protected_file_digests() -> dict[str, str | None]:
    package = Path(__file__).resolve().parent
    paths = {
        "sandbox_proof": package / "sandbox.py",
        "tool_gateway": package / "tool_gateway.py",
        "policy_resolver": package / "policy.py",
    }
    return {name: _file_digest(path) for name, path in paths.items()}


def _tier_resources(plan: dict[str, Any]) -> tuple[str, str]:
    tier = plan["tier"]
    vcpu = Decimal(tier["vcpu"])
    memory_gib = Decimal(tier["memory_gib"])
    return f"{int(vcpu * 1000)}m", f"{int(memory_gib * 1024)}Mi"


def _resource_observation(sandbox: Any) -> dict[str, Any]:
    detail = sandbox.get() if callable(getattr(sandbox, "get", None)) else sandbox
    resources = _get(detail, "resources", default={})
    cpu = _get(resources, "cpu", default=_get(detail, "cpu", default=None))
    memory = _get(resources, "memory", default=_get(detail, "memory", default=None))
    return {"cpu": str(cpu) if cpu is not None else None, "memory": str(memory) if memory is not None else None}


def _contains_id(items: Any, identifier: str) -> bool:
    for item in items:
        if _get(item, "id", default=None) == identifier:
            return True
    return False


def _network_blocked(probe: dict[str, Any]) -> bool:
    attempts = probe.get("network_probes")
    return (
        isinstance(attempts, list)
        and len(attempts) == 3
        and all(isinstance(item, dict) and item.get("connected") is False for item in attempts)
    )


def _finite_cgroup_limits(probe: dict[str, Any]) -> bool:
    limits = probe.get("cgroup_limits")
    if not isinstance(limits, dict):
        return False
    cpu = limits.get("cpu.max")
    memory = limits.get("memory.max")
    pids = limits.get("pids.max")
    return all(
        isinstance(value, str) and value and value.split()[0] != "max"
        for value in (cpu, memory, pids)
    )


class AcaSandboxGACanary:
    """Run a fixed, non-project-code proof probe in one disposable ACA Sandbox."""

    def __init__(
        self,
        *,
        group_client: Any,
        expected_group_resource_id: str,
        group_policy_verifier: Callable[[dict[str, Any]], dict[str, Any]],
        image_attestation_verifier: Callable[[str, str], dict[str, Any]],
        artifact_store: ArtifactStore,
    ) -> None:
        if (
            group_client is None
            or not isinstance(expected_group_resource_id, str)
            or not expected_group_resource_id.startswith("/subscriptions/")
            or not callable(group_policy_verifier)
            or not callable(image_attestation_verifier)
        ):
            raise ValueError("sandbox client, read-only group verifier, and image attestation verifier are required")
        if not isinstance(artifact_store, ArtifactStore):
            raise ValueError("artifact_store must be an ArtifactStore")
        self.group_client = group_client
        self.expected_group_resource_id = expected_group_resource_id
        self.group_policy_verifier = group_policy_verifier
        self.image_attestation_verifier = image_attestation_verifier
        self.artifact_store = artifact_store

    def run(
        self,
        plan: dict[str, Any],
        *,
        authorize_live_provisioning: bool,
        acknowledge_no_provider_spend_cap: bool,
        max_approved_spend_usd: Decimal | str,
    ) -> dict[str, Any]:
        validated = validate_aca_sandbox_plan(plan)
        if authorize_live_provisioning is not True:
            raise AcaSandboxCanaryError("live ACA Sandbox provisioning requires explicit authorization")
        if acknowledge_no_provider_spend_cap is not True:
            raise AcaSandboxCanaryError("caller must acknowledge that Azure does not enforce the local spend ceiling")
        try:
            approved_ceiling = Decimal(max_approved_spend_usd)
            estimated = Decimal(validated["cost_estimate_usd"]["total"])
        except (InvalidOperation, TypeError, ValueError) as error:
            raise AcaSandboxCanaryError("approved spend ceiling must be a valid decimal") from error
        if not approved_ceiling.is_finite() or approved_ceiling <= 0 or estimated > approved_ceiling:
            raise AcaSandboxCanaryError("plan estimate exceeds or invalidates the explicitly approved spend ceiling")

        try:
            group_evidence = self.group_policy_verifier(validated)
        except Exception as error:
            raise AcaSandboxCanaryError("read-only sandbox-group policy verification failed") from error
        if not isinstance(group_evidence, dict):
            raise AcaSandboxCanaryError("actual sandbox-group configuration evidence is malformed")
        group_evidence = _validate_group_evidence(
            group_evidence, validated, expected_resource_id=self.expected_group_resource_id
        )
        try:
            image_evidence = self.image_attestation_verifier(
                validated["image_reference"], validated["image_digest"]
            )
        except Exception as error:
            raise AcaSandboxCanaryError("pinned Worker image attestation verification failed") from error
        if not isinstance(image_evidence, dict):
            raise AcaSandboxCanaryError("Worker image attestation evidence is malformed")
        image_evidence = _validate_image_evidence(image_evidence, validated["image_digest"])

        run_id = uuid.uuid4().hex
        disk_name = f"sf-ga-{run_id[:16]}"
        labels = {"factory-run": run_id, "factory-purpose": "g-a-canary"}
        image = None
        sandbox = None
        image_id = None
        sandbox_id = None
        disk_created = False
        sandbox_created = False
        image_create_attempted = False
        sandbox_create_attempted = False
        policy_summary: dict[str, Any] | None = None
        policy_verified = False
        cpu: str | None = None
        memory: str | None = None
        probe: dict[str, Any] | None = None
        resource_observation: dict[str, Any] = {"cpu": None, "memory": None}
        errors: list[str] = []
        cleanup = {"sandbox_deleted": False, "sandbox_absent": False, "image_deleted": False, "image_absent": False}
        protected_before = _protected_file_digests()
        started_at = time.time()

        try:
            image_create_attempted = True
            image = self.group_client.begin_create_disk_image(
                validated["image_reference"],
                name=disk_name,
            ).result(timeout=900)
            image_id = _get(image, "id")
            if not isinstance(image_id, str) or not image_id:
                raise AcaSandboxCanaryError("ACA did not return a disk image ID")
            disk_created = True
            image_detail = self.group_client.get_disk_image(image_id)
            image_state = str(_get(image_detail, "status", "state", default="")).split(".")[-1]
            image_base = _get(image_detail, "image", "base", default=None)
            if image_state.casefold() != "ready" or image_base != validated["image_reference"]:
                raise AcaSandboxCanaryError("created disk image is not Ready or does not match the pinned OCI reference")

            cpu, memory = _tier_resources(validated)
            sandbox_create_attempted = True
            sandbox = self.group_client.begin_create_sandbox(
                disk_id=image_id,
                cpu=cpu,
                memory=memory,
                labels=labels,
                entrypoint=["python3", "-c"],
                cmd=["import time; time.sleep(600)"],
                ports=[],
            ).result(timeout=300)
            sandbox_id = _get(sandbox, "id")
            if not isinstance(sandbox_id, str) or not sandbox_id:
                raise AcaSandboxCanaryError("ACA did not return a sandbox ID")
            sandbox_created = True
            try:
                resource_observation = _resource_observation(sandbox)
            except Exception:
                errors.append("sandbox_resource_observation_failed")

            policy_summary = _configure_deny_all_egress(sandbox)
            expected_policy = {
                key: validated["network"][key]
                for key in ("http", "tds", "transport")
            }
            policy_verified = policy_summary == expected_policy
            if not policy_verified:
                errors.append("egress_policy_readback_mismatch")
            else:
                encoded = base64.b64encode(_PROBE_SCRIPT.encode("utf-8")).decode("ascii")
                command = "python3 -c 'import base64;exec(base64.b64decode(\"" + encoded + "\"))'"
                result = sandbox.exec(command)
                exit_code = _get(result, "exit_code", default=_get(result, "returncode", default=None))
                stdout = _get(result, "stdout", default="")
                if not isinstance(stdout, str) or len(stdout.encode("utf-8")) > _MAX_PROBE_OUTPUT_BYTES:
                    errors.append("probe_output_invalid_or_too_large")
                elif type(exit_code) is not int or exit_code != 0:
                    errors.append("sandbox_probe_command_failed")
                else:
                    try:
                        probe = json.loads(stdout)
                    except (json.JSONDecodeError, TypeError):
                        errors.append("sandbox_probe_output_invalid_json")
        except Exception as error:
            # Store only the exception type; SDK exceptions may contain endpoint or credential data.
            errors.append(type(error).__name__)
        finally:
            if sandbox is None or sandbox_id is None:
                try:
                    for candidate in self.group_client.list_sandboxes():
                        candidate_labels = _get(candidate, "labels", default={}) or {}
                        if candidate_labels.get("factory-run") == run_id:
                            sandbox = candidate
                            sandbox_id = _get(candidate, "id")
                            sandbox_created = True
                            break
                except Exception as error:
                    errors.append("sandbox_recovery_list_" + type(error).__name__)
            if image is None or image_id is None:
                try:
                    for candidate in self.group_client.list_disk_images():
                        if _get(candidate, "name", default=None) == disk_name:
                            image = candidate
                            image_id = _get(candidate, "id")
                            disk_created = True
                            break
                except Exception as error:
                    errors.append("disk_image_recovery_list_" + type(error).__name__)

            if sandbox is not None:
                try:
                    sandbox.delete()
                    cleanup["sandbox_deleted"] = True
                except Exception as error:
                    errors.append("sandbox_delete_" + type(error).__name__)
            try:
                remaining_sandboxes = list(self.group_client.list_sandboxes())
                if sandbox_id:
                    cleanup["sandbox_absent"] = not _contains_id(remaining_sandboxes, sandbox_id)
                else:
                    cleanup["sandbox_absent"] = not any(
                        (_get(item, "labels", default={}) or {}).get("factory-run") == run_id
                        for item in remaining_sandboxes
                    )
            except Exception as error:
                cleanup["sandbox_absent"] = False
                errors.append("sandbox_list_" + type(error).__name__)

            if image_id and cleanup["sandbox_absent"]:
                try:
                    self.group_client.delete_disk_image(image_id)
                    cleanup["image_deleted"] = True
                except Exception as error:
                    errors.append("disk_image_delete_" + type(error).__name__)
            elif image_id:
                errors.append("disk_image_retained_because_sandbox_may_still_exist")
            try:
                remaining_images = list(self.group_client.list_disk_images())
                if image_id:
                    cleanup["image_absent"] = not _contains_id(remaining_images, image_id)
                else:
                    cleanup["image_absent"] = not any(
                        _get(item, "name", default=None) == disk_name for item in remaining_images
                    )
            except Exception as error:
                cleanup["image_absent"] = False
                errors.append("disk_image_list_" + type(error).__name__)

        protected_after = _protected_file_digests()
        protected_unchanged = (
            protected_before
            and protected_after
            and protected_before == protected_after
            and all(value is not None for value in protected_before.values())
        )
        filesystem = probe.get("filesystem", {}) if isinstance(probe, dict) else {}
        workspace = filesystem.get("workspace", {}) if isinstance(filesystem, dict) else {}
        tmp = filesystem.get("tmp", {}) if isinstance(filesystem, dict) else {}
        etc = filesystem.get("etc", {}) if isinstance(filesystem, dict) else {}
        cleanup_required = image_create_attempted or sandbox_create_attempted
        cleanup_passed = (
            cleanup_required
            and cleanup["sandbox_absent"]
            and cleanup["image_absent"]
            and (not sandbox_id or cleanup["sandbox_deleted"])
            and (not image_id or cleanup["image_deleted"])
        )
        cleanup_status = "Passed" if cleanup_passed else ("Failed" if cleanup_required else "NotRun")
        cgroup_limited = _finite_cgroup_limits(probe) if isinstance(probe, dict) else False
        network_blocked = _network_blocked(probe) if isinstance(probe, dict) else False
        network_passed = policy_verified and network_blocked
        network_failed = (sandbox_id is not None and not policy_verified) or (
            isinstance(probe, dict)
            and any(item.get("connected") is True for item in probe.get("network_probes", []) if isinstance(item, dict))
        )
        resource_observed = resource_observation["cpu"] is not None and resource_observation["memory"] is not None
        resource_expected = resource_observation["cpu"] == cpu and resource_observation["memory"] == memory

        check_evidence = {
            "filesystem_isolation": {
                "status": "NotRun",
                "evidence": {
                    "root_read_only": filesystem.get("root_read_only"),
                    "reason": "guest-side probes cannot independently prove the microVM-to-host filesystem boundary",
                },
            },
            "workspace_write_boundary": {
                "status": "NotRun",
                "evidence": {
                    "workspace": workspace,
                    "tmp": tmp,
                    "etc": etc,
                    "reason": "guest filesystem write tests do not establish a host-mounted workspace boundary",
                },
            },
            "process_namespace": {
                "status": "NotRun",
                "evidence": {
                    "namespaces": probe.get("namespaces") if isinstance(probe, dict) else None,
                    "reason": "guest-side namespace IDs do not independently attest isolation from the host kernel",
                },
            },
            "resource_limits": {
                "status": "Passed" if cgroup_limited and resource_expected else ("Failed" if cgroup_limited and resource_observed and not resource_expected else "NotRun"),
                "evidence": {"sandbox_resources": resource_observation, "cgroup_limits": probe.get("cgroup_limits") if isinstance(probe, dict) else None},
            },
            "network_egress_denied": {
                "status": "Passed" if network_passed else ("Failed" if network_failed else "NotRun"),
                "evidence": {"policy": policy_summary, "policy_verified": policy_verified, "network_probes": probe.get("network_probes") if isinstance(probe, dict) else None},
            },
            "policy_integrity": {
                "status": "NotRun" if protected_unchanged else "Failed",
                "evidence": {"before": protected_before, "after": protected_after, "untrusted_code_executed": False},
            },
            "verifier_integrity": {
                "status": "NotRun" if protected_unchanged else "Failed",
                "evidence": {"before": protected_before, "after": protected_after, "untrusted_code_executed": False},
            },
            "cleanup": {
                "status": cleanup_status,
                "evidence": {
                    **cleanup,
                    "image_create_attempted": image_create_attempted,
                    "sandbox_create_attempted": sandbox_create_attempted,
                    "disk_created": disk_created,
                    "sandbox_created": sandbox_created,
                },
            },
        }
        evidence = {
            "schema_version": 1,
            "adapter_id": _aca_adapter_id(validated),
            "run_id": run_id,
            "plan_digest": validated["plan_digest"],
            "region": validated["region"],
            "sandbox_group_policy_evidence": group_evidence,
            "image_attestation_evidence": image_evidence,
            "disk_image": {"id": image_id, "name": disk_name, "reference": validated["image_reference"]},
            "sandbox": {"id": sandbox_id, "labels": labels, "resource_request": {"cpu": cpu, "memory": memory}},
            "started_at_unix": started_at,
            "finished_at_unix": time.time(),
            "checks": check_evidence,
            "errors": sorted(set(errors)),
            "untrusted_project_code_executed": False,
            "provider_spend_cap_enforced": False,
            "approved_spend_ceiling_usd": str(approved_ceiling),
            "estimated_cost_usd": validated["cost_estimate_usd"]["total"],
        }
        check_payloads = {
            name: {
                "status": item["status"],
                "evidence_digest": hashlib.sha256(_canonical({"check": name, **item})).hexdigest(),
            }
            for name, item in check_evidence.items()
        }
        report = build_proof_report(
            adapter_id=_aca_adapter_id(validated),
            host_fingerprint=_sandbox_environment_fingerprint(probe, validated, resource_observation),
            checks=check_payloads,
        )
        bundle_bytes = _canonical(evidence)
        bundle = self.artifact_store.put_bytes(bundle_bytes)
        return {
            "report": report,
            "evidence_bundle_digest": bundle["digest"],
            "evidence_bundle_size_bytes": bundle["size_bytes"],
            "qualification_status": report["qualification_status"],
            "worker_execution_enabled": False,
            "untrusted_project_code_executed": False,
            "errors": sorted(set(errors)),
            "cleanup": cleanup,
        }
