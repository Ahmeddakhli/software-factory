from __future__ import annotations

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.aca_sandbox_runtime import (
    IndependentAttestationGate,
    AcaSandboxCleanupError,
    AcaSandboxError,
    AcaSandboxRuntime,
    AcaSandboxSpec,
    WorkspaceTransferResult,
)
from software_factory.runtime import ExecutionResult, RuntimeNotQualified
from software_factory.sandbox import REQUIRED_CHECKS, attestation_signing_payload, build_proof_report, collect_host_fingerprint
import base64
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from software_factory.workspace import WorkspaceSnapshotBuilder


DIGEST = "sha256:" + "a" * 64
RESOURCE_ID = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/grp/diskImages/worker"


class FakeGate:
    def __init__(self, qualified=True):
        self.qualified = qualified

    def assert_qualified(self, adapter_id):
        self.adapter_id = adapter_id
        if not self.qualified:
            raise RuntimeNotQualified("G-A/G-B not qualified")


class FakeClient:
    def __init__(self, *, policy=None, transfer_mismatch=False, delete_ok=True, image_ok=True, state="Running"):
        self.calls = []
        self.policy = policy or {
            "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
            "tds": {"default_action": "Deny", "rules": []},
            "transport": {"default_action": "Deny", "rules": []},
        }
        self.transfer_mismatch = transfer_mismatch
        self.delete_ok = delete_ok
        self.image_ok = image_ok
        self.state = state

    def verify_disk_image(self, disk_image_id, expected_digest):
        self.calls.append(("image", disk_image_id, expected_digest))
        return self.image_ok

    def create_sandbox(self, create_request):
        self.calls.append(("create", create_request))
        return "sandbox-123"

    def get_sandbox_state(self, sandbox_id):
        self.calls.append(("state", sandbox_id))
        return self.state

    def get_effective_egress_policy(self, sandbox_id):
        self.calls.append(("policy", sandbox_id))
        return self.policy

    def transfer_workspace(self, sandbox_id, archive, descriptor):
        self.calls.append(("transfer", sandbox_id))
        return WorkspaceTransferResult(
            archive_digest=("0" * 64) if self.transfer_mismatch else descriptor["artifact_digest"],
            manifest_digest=descriptor["manifest_digest"],
            file_count=descriptor["file_count"],
            source_repository=descriptor["source_repository"],
            source_revision=descriptor["source_revision"],
        )

    def execute(self, sandbox_id, command, *, timeout_seconds):
        self.calls.append(("execute", sandbox_id, command, timeout_seconds))
        return ExecutionResult(0, json.dumps({
            "exit_code": 0,
            "stdout": "probe-ok",
            "stderr": "",
            "timed_out": False,
            "output_limited": False,
        }), "")

    def delete_sandbox(self, sandbox_id):
        self.calls.append(("delete", sandbox_id))
        return self.delete_ok


def make_runtime(tmp_path, *, gate=None, client=None):
    root = tmp_path / "workspace-root"
    root.mkdir()
    source = root / "checkout"
    source.mkdir()
    (source / "app.php").write_text("<?php echo 'not executed';", encoding="utf-8")
    store = ArtifactStore(tmp_path / "artifacts")
    snapshot = WorkspaceSnapshotBuilder(store, allowed_root=root).build(
        source,
        source_revision="b" * 40,
        source_repository="Ahmeddakhli/TransitX",
    )
    now = datetime.now(timezone.utc)
    contract = {
        "schema_version": 1,
        "dispatch_id": str(uuid.uuid4()),
        "attempt_id": str(uuid.uuid4()),
        "project_id": "transit",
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
            "filesystem": {"read_paths": ["app.php"], "write_paths": ["app.php"]},
            "process": {"allowed_argv": [["python", "-V"]], "max_processes": 4},
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": {
            "wall_seconds": 120,
            "cpu_seconds": 60,
            "memory_mb": 1024,
            "max_output_bytes": 65536,
        },
        "workspace": snapshot.to_dispatch_descriptor(),
    }
    spec = AcaSandboxSpec(
        region="uaenorth",
        disk_image_id=RESOURCE_ID,
        image_digest=DIGEST,
        cpu_millicores=1000,
        memory_mib=2048,
        max_runtime_seconds=120,
    )
    client = client or FakeClient()
    runtime = AcaSandboxRuntime(
        client=client,
        qualification_gate=gate or FakeGate(),
        artifact_store=store,
        spec=spec,
        command_provider=lambda _: ["python", "-V"],
    )
    return runtime, client, contract, spec


def test_aca_sandbox_runtime_checks_qualification_before_any_client_call(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, gate=FakeGate(False))
    with pytest.raises(RuntimeNotQualified, match="G-A/G-B"):
        runtime.execute(contract)
    assert client.calls == []


def test_aca_sandbox_runtime_verifies_image_before_provisioning(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(image_ok=False))
    with pytest.raises(AcaSandboxError, match="image content digest"):
        runtime.execute(contract)
    assert [call[0] for call in client.calls] == ["image"]


def test_aca_sandbox_runtime_requires_running_state_before_policy_or_transfer(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(state="Creating"))
    with pytest.raises(AcaSandboxError, match="Running state"):
        runtime.execute(contract)
    assert [call[0] for call in client.calls] == ["image", "create", "state", "delete"]


def test_aca_sandbox_runtime_verifies_all_egress_sections_before_workspace_transfer(tmp_path):
    policy = {
        "http": {"default_action": "Deny", "traffic_inspection": "Full", "rules": []},
        "tds": {"default_action": "Allow", "rules": []},
        "transport": {"default_action": "Deny", "rules": []},
    }
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(policy=policy))
    with pytest.raises(AcaSandboxError, match="deny-by-default"):
        runtime.execute(contract)
    assert [call[0] for call in client.calls] == ["image", "create", "state", "policy", "delete"]


def test_aca_sandbox_runtime_transfers_verified_workspace_then_executes_and_deletes(tmp_path):
    runtime, client, contract, spec = make_runtime(tmp_path)
    result = runtime.execute(contract)
    assert result == ExecutionResult(0, "probe-ok", "")
    assert [call[0] for call in client.calls] == ["image", "create", "state", "policy", "transfer", "execute", "delete"]
    assert client.calls[1][1]["egress_policy"] == spec.expected_egress_policy
    assert client.calls[1][1]["vnet_connection_name"] is None
    assert client.calls[1][1]["inbound_ports"] == []
    assert client.calls[1][1]["managed_identity"] is None
    assert client.calls[1][1]["volumes"] == []
    assert client.calls[1][1]["auto_suspend_seconds"] is None
    assert client.calls[5][3] == 120
    assert client.calls[5][2].startswith(
        "PYTHONPATH=/tmp/sf-lib python -m software_factory.sandbox_command_runner --payload-base64 "
    )


def test_aca_sandbox_runtime_rejects_transfer_digest_mismatch_and_deletes(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(transfer_mismatch=True))
    with pytest.raises(AcaSandboxError, match="transfer evidence"):
        runtime.execute(contract)
    assert [call[0] for call in client.calls] == ["image", "create", "state", "policy", "transfer", "delete"]


def test_aca_sandbox_runtime_fails_if_cleanup_is_not_confirmed(tmp_path):
    runtime, client, contract, _ = make_runtime(tmp_path, client=FakeClient(delete_ok=False))
    with pytest.raises(AcaSandboxCleanupError, match="deletion was not confirmed"):
        runtime.execute(contract)
    assert client.calls[-1] == ("delete", "sandbox-123")


def test_aca_sandbox_spec_rejects_unpinned_image_and_unapproved_resources():
    with pytest.raises(ValueError, match="image_digest"):
        AcaSandboxSpec("uaenorth", RESOURCE_ID, "latest", 1000, 2048)
    with pytest.raises(ValueError, match="CPU and memory"):
        AcaSandboxSpec("uaenorth", RESOURCE_ID, DIGEST, 1000, 8192)
    with pytest.raises(ValueError, match="max_runtime_seconds"):
        AcaSandboxSpec("uaenorth", RESOURCE_ID, DIGEST, 1000, 2048, 601)


def write_independent_signed_report(tmp_path, adapter_id, signer_id="independent-reviewer"):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    host_fingerprint = collect_host_fingerprint()["fingerprint"]
    checks = {
        name: {
            "status": "Passed",
            "evidence_digest": hashlib.sha256(name.encode("utf-8")).hexdigest(),
        }
        for name in REQUIRED_CHECKS
    }
    report = build_proof_report(
        adapter_id=adapter_id,
        host_fingerprint=host_fingerprint,
        checks=checks,
    )
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    report["qualification_status"] = "qualified"
    report["attestation"] = {
        "status": "Verified",
        "signer_id": signer_id,
        "algorithm": "Ed25519",
        "signature": None,
        "signature_digest": None,
    }
    signature = private_key.sign(attestation_signing_payload(report))
    report["attestation"]["signature"] = base64.b64encode(signature).decode("ascii")
    report["attestation"]["signature_digest"] = hashlib.sha256(signature).hexdigest()
    unsigned = dict(report)
    unsigned.pop("report_digest", None)
    report["report_digest"] = hashlib.sha256(
        json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    report_path = tmp_path / "proof-report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    trust_store_path = tmp_path / "attestors.json"
    trust_store_path.write_text(json.dumps({
        "schema_version": 1,
        "trusted_signers": {
            signer_id: {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(public_key).decode("ascii"),
            }
        },
    }), encoding="utf-8")
    trust_store_path.chmod(0o600)
    return (
        report_path,
        trust_store_path,
        host_fingerprint,
        hashlib.sha256(public_key).hexdigest(),
    )


def test_independent_attestation_gate_accepts_only_pinned_independent_signer(tmp_path):
    spec = AcaSandboxSpec(
        region="uaenorth",
        disk_image_id=RESOURCE_ID,
        image_digest=DIGEST,
        cpu_millicores=1000,
        memory_mib=2048,
    )
    report_path, trust_path, host_fingerprint, key_fingerprint = write_independent_signed_report(
        tmp_path, spec.adapter_id
    )
    gate = IndependentAttestationGate(
        report_path=report_path,
        trust_store_path=trust_path,
        expected_host_fingerprint=host_fingerprint,
        independent_signers={"independent-reviewer": key_fingerprint},
        owner_signer_ids={"owner-approval"},
    )
    gate.assert_qualified(spec.adapter_id)


def test_independent_attestation_gate_rejects_owner_key_even_when_trusted(tmp_path):
    spec = AcaSandboxSpec(
        region="uaenorth",
        disk_image_id=RESOURCE_ID,
        image_digest=DIGEST,
        cpu_millicores=1000,
        memory_mib=2048,
    )
    report_path, trust_path, host_fingerprint, key_fingerprint = write_independent_signed_report(
        tmp_path, spec.adapter_id, signer_id="owner-approval"
    )
    gate = IndependentAttestationGate(
        report_path=report_path,
        trust_store_path=trust_path,
        expected_host_fingerprint=host_fingerprint,
        independent_signers={"independent-reviewer": key_fingerprint},
        owner_signer_ids={"owner-approval"},
    )
    with pytest.raises(RuntimeNotQualified, match="independent reviewer"):
        gate.assert_qualified(spec.adapter_id)


def test_independent_attestation_gate_rejects_different_adapter_and_overlapping_signers(tmp_path):
    spec = AcaSandboxSpec(
        region="uaenorth",
        disk_image_id=RESOURCE_ID,
        image_digest=DIGEST,
        cpu_millicores=1000,
        memory_mib=2048,
    )
    report_path, trust_path, host_fingerprint, key_fingerprint = write_independent_signed_report(
        tmp_path, "aca-sandbox:wrong-image"
    )
    gate = IndependentAttestationGate(
        report_path=report_path,
        trust_store_path=trust_path,
        expected_host_fingerprint=host_fingerprint,
        independent_signers={"independent-reviewer": key_fingerprint},
        owner_signer_ids={"owner-approval"},
    )
    with pytest.raises(RuntimeNotQualified, match="different adapter"):
        gate.assert_qualified(spec.adapter_id)
    with pytest.raises(ValueError, match="cannot also be independent"):
        IndependentAttestationGate(
            report_path=report_path,
            trust_store_path=trust_path,
            expected_host_fingerprint=host_fingerprint,
            independent_signers={"owner-approval": key_fingerprint},
            owner_signer_ids={"owner-approval"},
        )
