from __future__ import annotations

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.aca_sandbox_runtime import (
    IndependentAttestationGate,
    AcaSandboxCleanupError,
    AcaSandboxError,
    AcaSandboxRuntime,
    AcaSandboxSpec,
    BuildArtifactTransferResult,
    WorkspaceTransferResult,
)
from software_factory.runtime import ExecutionResult, RuntimeNotQualified
from software_factory.sandbox import REQUIRED_CHECKS, attestation_signing_payload, build_proof_report, collect_host_fingerprint
import base64
import hashlib
import json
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
    def __init__(self, *, policy=None, transfer_mismatch=False, delete_ok=True, image_ok=True, state="Running", build_output_result=None):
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
        self.build_output_result = build_output_result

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

    def execute_argv(self, sandbox_id, argv, *, timeout_seconds, cpu_seconds, max_output_bytes):
        self.calls.append(("execute_argv", sandbox_id, argv, timeout_seconds, cpu_seconds, max_output_bytes))
        return ExecutionResult(0, "probe-ok", "")

    def collect_build_output(self, sandbox_id, output_directory, *, source_repository, source_revision):
        self.calls.append(("collect_build_output", sandbox_id, output_directory, source_repository, source_revision))
        return self.build_output_result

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
    contract = {"workspace": snapshot.to_dispatch_descriptor()}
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
        command_provider=lambda _: "python -V",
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
    assert [call[0] for call in client.calls] == ["image", "create", "state", "policy", "transfer", "execute_argv", "delete"]
    assert client.calls[1][1]["egress_policy"] == spec.expected_egress_policy
    assert client.calls[1][1]["vnet_connection_name"] is None
    assert client.calls[1][1]["inbound_ports"] == []
    assert client.calls[1][1]["managed_identity"] is None
    assert client.calls[1][1]["volumes"] == []
    assert client.calls[1][1]["auto_suspend_seconds"] is None
    assert client.calls[5][3] == 120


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


def make_build_output_bundle(tmp_path, *, include_index=True):
    output = tmp_path / "sandbox-build-output"
    output.mkdir()
    if include_index:
        (output / "index.html").write_text("<html>verified build</html>", encoding="utf-8")
    (output / "assets").mkdir()
    (output / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    archive_store = ArtifactStore(tmp_path / "build-archive-store")
    snapshot = WorkspaceSnapshotBuilder(archive_store, allowed_root=tmp_path).build(
        output,
        source_revision="b" * 40,
        source_repository="Ahmeddakhli/TransitX",
    )
    return BuildArtifactTransferResult(
        archive_bytes=archive_store.get_bytes(snapshot.artifact_digest),
        manifest_digest=snapshot.manifest_digest,
        file_count=snapshot.file_count,
        source_repository="Ahmeddakhli/TransitX",
        source_revision="b" * 40,
    )


def test_aca_sandbox_runtime_persists_only_manifest_verified_static_build_output(tmp_path):
    build_output = make_build_output_bundle(tmp_path)
    client = FakeClient(build_output_result=build_output)
    runtime, client, contract, _ = make_runtime(tmp_path, client=client)
    contract["build_output"] = {"directory": "dist"}

    result = runtime.execute(contract)

    assert [call[0] for call in client.calls] == [
        "image", "create", "state", "policy", "transfer", "execute_argv",
        "collect_build_output", "delete",
    ]
    assert len(result.artifacts) == 1
    descriptor_digest = result.artifacts[0]
    descriptor = json.loads(runtime.artifact_store.get_bytes(descriptor_digest))
    assert descriptor == {
        "schema_version": 1,
        "format": "software-factory-static-build",
        "profile": "static_spa",
        "output_directory": "dist",
        "archive_digest": hashlib.sha256(build_output.archive_bytes).hexdigest(),
        "manifest_digest": build_output.manifest_digest,
        "file_count": build_output.file_count,
        "source_repository": "Ahmeddakhli/TransitX",
        "source_revision": "b" * 40,
        "entrypoint": "index.html",
    }
    assert runtime.artifact_store.get_bytes(descriptor["archive_digest"]) == build_output.archive_bytes


def test_aca_sandbox_runtime_rejects_build_output_without_root_index_before_persisting(tmp_path):
    build_output = make_build_output_bundle(tmp_path, include_index=False)
    client = FakeClient(build_output_result=build_output)
    runtime, client, contract, _ = make_runtime(tmp_path, client=client)
    contract["build_output"] = {"directory": "dist"}

    with pytest.raises(AcaSandboxError, match="regular root index.html"):
        runtime.execute(contract)

    assert [call[0] for call in client.calls][-2:] == ["collect_build_output", "delete"]
    assert len(list((tmp_path / "artifacts" / "sha256").glob("*/*"))) == 1


@pytest.mark.parametrize("directory", ["../dist", "/dist", ".", "dist\\\\release", "", "secrets", ".env/build"])
def test_aca_sandbox_runtime_rejects_unsafe_build_output_directory_before_client_calls(tmp_path, directory):
    runtime, client, contract, _ = make_runtime(tmp_path)
    contract["build_output"] = {"directory": directory}

    with pytest.raises(ValueError, match="safe relative POSIX path"):
        runtime.execute(contract)

    assert client.calls == []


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
