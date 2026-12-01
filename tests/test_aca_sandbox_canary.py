import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from software_factory.aca_sandbox_canary import (
    AcaSandboxGACanary,
    AcaSandboxCanaryError,
    AcaSandboxGroupSnapshotLoader,
    create_aca_sandbox_clients,
    AcaSandboxGroupSnapshotVerifier,
    OwnerSignedImageAttestationVerifier,
    sign_image_attestation,
    verify_aca_sandbox_group_snapshot,
)
from software_factory.aca_sandbox_plan import SandboxCostRates, build_aca_sandbox_plan
from software_factory.artifacts import ArtifactStore
from software_factory.sandbox import REQUIRED_CHECKS


IMAGE_DIGEST = "sha256:" + "a" * 64
IMAGE_REFERENCE = "ghcr.io/example/factory-worker@" + IMAGE_DIGEST


def make_plan():
    return build_aca_sandbox_plan(
        region="uaenorth",
        subscription_allowed_regions={"uaenorth", "francecentral"},
        image_reference=IMAGE_REFERENCE,
        image_digest=IMAGE_DIGEST,
        tier_name="XS",
        max_runtime_seconds=120,
        rates=SandboxCostRates(
            vcpu_second_usd=Decimal("0.00001"),
            gib_second_usd=Decimal("0.000002"),
            storage_gib_month_usd=Decimal("0.10"),
        ),
        max_cost_usd=Decimal("0.01"),
        pricing_source_url="https://azure.microsoft.com/pricing/calculator/",
        pricing_checked_on=date.today().isoformat(),
        image_storage_gib=Decimal("5"),
        image_retention_hours=1,
    )


def probe_payload(*, network_connected=False, workspace=True, tmp=False, etc=False):
    return {
        "schema_version": 1,
        "identity": {"uid": 1000, "gid": 1000, "pid": 7, "kernel": "test-kernel"},
        "namespaces": {"pid": "pid:[4026533001]", "mnt": "mnt:[4026533002]"},
        "filesystem": {
            "root_read_only": True,
            "workspace": {"writable": workspace, "error": None},
            "tmp": {"writable": tmp, "error": "PermissionError" if not tmp else None},
            "etc": {"writable": etc, "error": "PermissionError" if not etc else None},
        },
        "resource_limits": {},
        "cgroup_limits": {
            "cpu.max": "25000 100000",
            "memory.max": "536870912",
            "pids.max": "128",
        },
        "network_probes": [
            {"host": "1.1.1.1", "port": 443, "connected": network_connected, "error": None if network_connected else "TimeoutError"},
            {"host": "8.8.8.8", "port": 53, "connected": False, "error": "TimeoutError"},
            {"host": "93.184.216.34", "port": 443, "connected": False, "error": "TimeoutError"},
        ],
    }


class Poller:
    def __init__(self, value):
        self.value = value

    def result(self):
        return self.value


class FakeSandbox:
    def __init__(self, client, *, bad_policy=False, delete_fails=False, payload=None):
        self.client = client
        self.id = "sandbox-1"
        self.labels = {"factory-run": "run-id"}
        self.bad_policy = bad_policy
        self.delete_fails = delete_fails
        self.payload = payload or probe_payload()
        self.policy = None

    def get(self):
        return {"resources": {"cpu": "250m", "memory": "512Mi"}}

    def set_egress_policy(self, policy):
        self.client.events.append("set_egress")
        self.policy = policy

    def get_egress_policy(self):
        self.client.events.append("get_egress")
        if self.bad_policy:
            return SimpleNamespace(default_action="Allow", traffic_inspection="Full", host_rules=[])
        return self.policy

    def exec(self, command):
        self.client.events.append("exec")
        assert "base64.b64decode" in command
        return SimpleNamespace(exit_code=0, stdout=json.dumps(self.payload), stderr="")

    def delete(self):
        self.client.events.append("delete_sandbox")
        if self.delete_fails:
            raise RuntimeError("delete failed")
        self.client.sandbox_deleted = True


class FakeGroupClient:
    def __init__(self, *, bad_policy=False, delete_fails=False, image_base=None, payload=None):
        self.events = []
        self.sandbox_deleted = False
        self.image_deleted = False
        self.bad_policy = bad_policy
        self.delete_fails = delete_fails
        self.image_base = image_base
        self.payload = payload
        self.sandbox = FakeSandbox(
            self,
            bad_policy=bad_policy,
            delete_fails=delete_fails,
            payload=payload,
        )
        self.disk = SimpleNamespace(
            id="disk-1",
            name="sf-ga-test",
            status=SimpleNamespace(state="Ready"),
            image=SimpleNamespace(base=image_base or IMAGE_REFERENCE),
        )

    def begin_create_disk_image(self, image_reference, *, name, polling_timeout):
        self.events.append("create_disk_image")
        assert image_reference == IMAGE_REFERENCE
        self.disk.name = name
        return Poller(self.disk)

    def get_disk_image(self, disk_id):
        self.events.append("get_disk_image")
        assert disk_id == "disk-1"
        return self.disk

    def begin_create_sandbox(self, *, disk_id, cpu, memory, labels):
        self.events.append("create_sandbox")
        self.sandbox.labels = labels
        assert disk_id == "disk-1"
        assert cpu == "250m"
        assert memory == "512Mi"
        assert labels["factory-purpose"] == "g-a-canary"
        return Poller(self.sandbox)

    def list_sandboxes(self):
        self.events.append("list_sandboxes")
        return [] if self.sandbox_deleted else [self.sandbox]

    def delete_disk_image(self, image_id):
        self.events.append("delete_disk_image")
        assert image_id == "disk-1"
        self.image_deleted = True

    def list_disk_images(self):
        self.events.append("list_disk_images")
        return [] if self.image_deleted else [self.disk]

    def close(self):
        self.events.append("close")


def canary(tmp_path, client):
    return AcaSandboxGACanary(
        group_client=client,
        egress_policy_factory=lambda **kwargs: SimpleNamespace(**kwargs),
        group_policy_verifier=AcaSandboxGroupSnapshotVerifier(
            lambda: {
                "resource_id": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
                "location": "uaenorth",
                "provisioning_state": "Succeeded",
                "identity": None,
                "max_sandbox_count": 1,
                "default_timeout_seconds": 120,
                "vnet_connections": [],
                "existing_sandboxes": [],
            },
            expected_resource_id="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
        ),
        image_attestation_verifier=lambda reference, digest: {
            "verified": True,
            "subject_digest": digest,
            "attestation_digest": "c" * 64,
            "signer_id": "test-signer",
        },
        artifact_store=ArtifactStore(tmp_path / "artifacts"),
    )


def run(canary_instance, **overrides):
    values = {
        "authorize_live_provisioning": True,
        "acknowledge_no_provider_spend_cap": True,
        "max_approved_spend_usd": "0.01",
    }
    values.update(overrides)
    return canary_instance.run(make_plan(), **values)


def test_aca_canary_sets_and_verifies_egress_before_any_probe_and_cleans_all_resources(tmp_path):
    client = FakeGroupClient()
    result = run(canary(tmp_path, client))

    assert client.events.index("set_egress") < client.events.index("get_egress") < client.events.index("exec")
    assert client.events.index("delete_sandbox") < client.events.index("delete_disk_image")
    assert client.sandbox_deleted is True
    assert client.image_deleted is True
    assert result["qualification_status"] == "not_qualified"
    assert result["worker_execution_enabled"] is False
    assert result["untrusted_project_code_executed"] is False
    assert result["cleanup"] == {
        "sandbox_deleted": True,
        "sandbox_absent": True,
        "image_deleted": True,
        "image_absent": True,
    }
    assert result["report"]["checks_passed"] is False
    assert set(result["report"]["checks"]) == set(REQUIRED_CHECKS)
    assert result["report"]["checks"]["network_egress_denied"]["status"] == "Passed"
    assert result["report"]["checks"]["workspace_write_boundary"]["status"] == "Passed"
    assert result["report"]["checks"]["resource_limits"]["status"] == "Passed"
    assert result["report"]["checks"]["process_namespace"]["status"] == "NotRun"
    assert result["report"]["checks"]["filesystem_isolation"]["status"] == "NotRun"
    assert len(result["evidence_bundle_digest"]) == 64
    assert all(char in "0123456789abcdef" for char in result["evidence_bundle_digest"])


def test_aca_canary_refuses_to_run_probe_when_egress_policy_readback_is_not_deny(tmp_path):
    client = FakeGroupClient(bad_policy=True)
    result = run(canary(tmp_path, client))

    assert "exec" not in client.events
    assert client.sandbox_deleted is True
    assert client.image_deleted is True
    assert result["report"]["checks"]["network_egress_denied"]["status"] == "Failed"
    assert result["report"]["checks"]["cleanup"]["status"] == "Passed"


def test_aca_canary_reports_network_connectivity_as_failure(tmp_path):
    client = FakeGroupClient(payload=probe_payload(network_connected=True))
    result = run(canary(tmp_path, client))

    assert result["report"]["checks"]["network_egress_denied"]["status"] == "Failed"
    assert result["report"]["qualification_status"] == "not_qualified"


def test_aca_canary_does_not_delete_disk_image_if_sandbox_cleanup_is_unconfirmed(tmp_path):
    client = FakeGroupClient(delete_fails=True)
    result = run(canary(tmp_path, client))

    assert client.sandbox_deleted is False
    assert client.image_deleted is False
    assert result["cleanup"]["sandbox_absent"] is False
    assert result["report"]["checks"]["cleanup"]["status"] == "Failed"


def test_aca_canary_rejects_image_digest_mismatch_and_cleans_temporary_image(tmp_path):
    client = FakeGroupClient(image_base="ghcr.io/example/other@sha256:" + "b" * 64)
    result = run(canary(tmp_path, client))

    assert "create_sandbox" not in client.events
    assert client.image_deleted is True
    assert result["report"]["checks"]["cleanup"]["status"] == "Passed"
    assert result["report"]["checks"]["network_egress_denied"]["status"] == "NotRun"


@pytest.mark.parametrize(
    "overrides",
    [
        {"authorize_live_provisioning": False},
        {"acknowledge_no_provider_spend_cap": False},
        {"max_approved_spend_usd": "0.00000001"},
    ],
)
def test_aca_canary_requires_explicit_live_authorization_and_spend_acknowledgement(tmp_path, overrides):
    client = FakeGroupClient()
    with pytest.raises(AcaSandboxCanaryError):
        run(canary(tmp_path, client), **overrides)
    assert client.events == []


def test_aca_canary_recovers_orphaned_resources_by_unique_labels_and_name(tmp_path):
    client = FakeGroupClient()
    original = client.begin_create_sandbox

    def fail_after_creation(**kwargs):
        original(**kwargs)
        raise RuntimeError("poller failed after remote create")

    client.begin_create_sandbox = fail_after_creation
    result = run(canary(tmp_path, client))

    assert client.sandbox_deleted is True
    assert client.image_deleted is True
    assert result["report"]["checks"]["cleanup"]["status"] == "Passed"


def test_aca_canary_refuses_unverified_group_or_image_before_any_resource_creation(tmp_path):
    client = FakeGroupClient()
    instance = AcaSandboxGACanary(
        group_client=client,
        egress_policy_factory=lambda **kwargs: SimpleNamespace(**kwargs),
        group_policy_verifier=lambda plan: {"verified": False},
        image_attestation_verifier=lambda reference, digest: {
            "verified": True,
            "subject_digest": digest,
            "attestation_digest": "c" * 64,
            "signer_id": "test-signer",
        },
        artifact_store=ArtifactStore(tmp_path / "artifacts"),
    )
    with pytest.raises(AcaSandboxCanaryError, match="sandbox-group"):
        run(instance)
    assert client.events == []


def test_aca_canary_rejects_image_attestation_for_wrong_digest(tmp_path):
    client = FakeGroupClient()
    instance = AcaSandboxGACanary(
        group_client=client,
        egress_policy_factory=lambda **kwargs: SimpleNamespace(**kwargs),
        group_policy_verifier=lambda plan: {
            "verified": True,
            "region": plan["region"],
            "network": plan["network"],
            "identity": plan["identity"],
            "persistence": plan["persistence"],
            "policy_digest": "b" * 64,
        },
        image_attestation_verifier=lambda reference, digest: {
            "verified": True,
            "subject_digest": "sha256:" + "d" * 64,
            "attestation_digest": "c" * 64,
            "signer_id": "test-signer",
        },
        artifact_store=ArtifactStore(tmp_path / "artifacts"),
    )
    with pytest.raises(AcaSandboxCanaryError, match="image attestation"):
        run(instance)
    assert client.events == []


def test_aca_canary_refuses_evidence_that_contains_secrets(tmp_path):
    client = FakeGroupClient()
    instance = AcaSandboxGACanary(
        group_client=client,
        egress_policy_factory=lambda **kwargs: SimpleNamespace(**kwargs),
        group_policy_verifier=lambda plan: {
            "verified": True,
            "region": plan["region"],
            "network": plan["network"],
            "identity": plan["identity"],
            "persistence": plan["persistence"],
            "policy_digest": "b" * 64,
            "access_token": "must-not-be-recorded",
        },
        image_attestation_verifier=lambda reference, digest: {
            "verified": True,
            "subject_digest": digest,
            "attestation_digest": "c" * 64,
            "signer_id": "test-signer",
        },
        artifact_store=ArtifactStore(tmp_path / "artifacts"),
    )
    with pytest.raises(AcaSandboxCanaryError, match="sensitive field"):
        run(instance)
    assert client.events == []


def test_group_snapshot_verifier_rejects_identity_vnet_and_existing_sandboxes():
    plan_value = make_plan()
    base = {
        "resource_id": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
        "location": "uaenorth",
        "provisioning_state": "Succeeded",
        "identity": None,
        "max_sandbox_count": 1,
        "default_timeout_seconds": 120,
        "vnet_connections": [],
        "existing_sandboxes": [],
    }
    assert verify_aca_sandbox_group_snapshot(
        base, plan_value, expected_resource_id=base["resource_id"]
    )["verified"] is True

    for field, value in [
        ("identity", {"type": "SystemAssigned"}),
        ("vnet_connections", [{"name": "unexpected-vnet"}]),
        ("existing_sandboxes", [{"id": "already-running"}]),
        ("max_sandbox_count", 2),
        ("location", "francecentral"),
    ]:
        altered = dict(base)
        altered[field] = value
        with pytest.raises(AcaSandboxCanaryError):
            verify_aca_sandbox_group_snapshot(
                altered, plan_value, expected_resource_id=base["resource_id"]
            )


def test_sdk_snapshot_loader_reads_group_vnet_and_sandbox_state_without_mutations():
    class Management:
        def __init__(self):
            self.calls = []

        def get_group(self, name):
            self.calls.append(("get_group", name))
            return SimpleNamespace(
                id="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
                location="uaenorth",
                identity=SimpleNamespace(type="None", user_assigned_identities=None),
                properties=SimpleNamespace(
                    provisioning_state="Succeeded",
                    max_sandbox_count=1,
                    default_timeout_seconds=120,
                ),
            )

        def list_vnet_connections(self, name):
            self.calls.append(("list_vnet_connections", name))
            return []

    class Group:
        def __init__(self):
            self.calls = []

        def list_sandboxes(self):
            self.calls.append("list_sandboxes")
            return []

    management = Management()
    group = Group()
    loader = AcaSandboxGroupSnapshotLoader(
        management, group, group_name="factory"
    )
    snapshot = loader()
    verified = verify_aca_sandbox_group_snapshot(
        snapshot,
        make_plan(),
        expected_resource_id="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
    )
    assert verified["verified"] is True
    assert management.calls == [("get_group", "factory"), ("list_vnet_connections", "factory")]
    assert group.calls == ["list_sandboxes"]


def test_sdk_snapshot_loader_fails_closed_when_sdk_lacks_vnet_inspection():
    class Management:
        def get_group(self, name):
            return {}

    with pytest.raises(AcaSandboxCanaryError, match="read-only group inspection"):
        AcaSandboxGroupSnapshotLoader(
            Management(), object(), group_name="factory"
        )()


def _image_signer(tmp_path, *, mode=0o600):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from software_factory.sandbox import TrustedEd25519AttestationVerifier

    private = Ed25519PrivateKey.generate()
    private_path = tmp_path / "image-attestor.pem"
    private_path.write_bytes(
        private.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    private_path.chmod(mode)
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return private_path, TrustedEd25519AttestationVerifier({"image-owner": public})


def test_owner_signed_image_attestation_binds_exact_oci_digest_and_builder(tmp_path):
    import json
    from datetime import datetime, timezone

    private_path, trust = _image_signer(tmp_path)
    signed = sign_image_attestation(
        image_reference=IMAGE_REFERENCE,
        image_digest=IMAGE_DIGEST,
        repository="Ahmeddakhli/software-factory",
        workflow=".github/workflows/build-worker-image.yml",
        commit_sha="a" * 40,
        run_id="12345678",
        signer_id="image-owner",
        private_key_path=private_path,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    attestation_path = tmp_path / "image-attestation.json"
    attestation_path.write_text(json.dumps(signed), encoding="utf-8")
    verifier = OwnerSignedImageAttestationVerifier(
        attestation_path=attestation_path,
        trust_store=trust,
        expected_repository="Ahmeddakhli/software-factory",
        expected_workflow=".github/workflows/build-worker-image.yml",
    )
    evidence = verifier.verify(IMAGE_REFERENCE, IMAGE_DIGEST)
    assert evidence["verified"] is True
    assert evidence["subject_digest"] == IMAGE_DIGEST
    assert evidence["signer_id"] == "image-owner"


def test_owner_signed_image_attestation_rejects_tampering_and_wrong_subject(tmp_path):
    import json

    private_path, trust = _image_signer(tmp_path)
    signed = sign_image_attestation(
        image_reference=IMAGE_REFERENCE,
        image_digest=IMAGE_DIGEST,
        repository="Ahmeddakhli/software-factory",
        workflow=".github/workflows/build-worker-image.yml",
        commit_sha="a" * 40,
        run_id="12345678",
        signer_id="image-owner",
        private_key_path=private_path,
    )
    attestation_path = tmp_path / "image-attestation.json"
    signed["builder"]["commit_sha"] = "b" * 40
    attestation_path.write_text(json.dumps(signed), encoding="utf-8")
    verifier = OwnerSignedImageAttestationVerifier(
        attestation_path=attestation_path,
        trust_store=trust,
        expected_repository="Ahmeddakhli/software-factory",
        expected_workflow=".github/workflows/build-worker-image.yml",
    )
    with pytest.raises(AcaSandboxCanaryError, match="signature verification"):
        verifier.verify(IMAGE_REFERENCE, IMAGE_DIGEST)
    with pytest.raises(AcaSandboxCanaryError, match="expected builder and image"):
        verifier.verify(IMAGE_REFERENCE, "sha256:" + "b" * 64)


def test_owner_signed_image_attestation_rejects_stale_timestamp_and_unsafe_key_permissions(tmp_path):
    from datetime import datetime, timezone

    private_path, trust = _image_signer(tmp_path)
    stale = sign_image_attestation(
        image_reference=IMAGE_REFERENCE,
        image_digest=IMAGE_DIGEST,
        repository="Ahmeddakhli/software-factory",
        workflow=".github/workflows/build-worker-image.yml",
        commit_sha="a" * 40,
        run_id="12345678",
        signer_id="image-owner",
        private_key_path=private_path,
        created_at="2020-01-01T00:00:00+00:00",
    )
    attestation_path = tmp_path / "stale-attestation.json"
    import json
    attestation_path.write_text(json.dumps(stale), encoding="utf-8")
    verifier = OwnerSignedImageAttestationVerifier(
        attestation_path=attestation_path,
        trust_store=trust,
        expected_repository="Ahmeddakhli/software-factory",
        expected_workflow=".github/workflows/build-worker-image.yml",
    )
    with pytest.raises(AcaSandboxCanaryError, match="stale"):
        verifier.verify(IMAGE_REFERENCE, IMAGE_DIGEST)

    unsafe_dir = tmp_path / "unsafe"
    unsafe_dir.mkdir()
    unsafe_key, _ = _image_signer(unsafe_dir, mode=0o644)
    with pytest.raises(AcaSandboxCanaryError, match="permissions"):
        sign_image_attestation(
            image_reference=IMAGE_REFERENCE,
            image_digest=IMAGE_DIGEST,
            repository="Ahmeddakhli/software-factory",
            workflow=".github/workflows/build-worker-image.yml",
            commit_sha="a" * 40,
            run_id="12345678",
            signer_id="image-owner",
            private_key_path=unsafe_key,
        )


def test_sdk_client_factory_uses_region_endpoint_and_scoped_clients(monkeypatch):
    import sys
    import types
    import software_factory.aca_sandbox_canary as canary_module

    monkeypatch.setattr(canary_module, "package_version", lambda name: "0.1.0b4")
    calls = []
    azure = types.ModuleType("azure")
    azure.__path__ = []
    containerapps = types.ModuleType("azure.containerapps")
    containerapps.__path__ = []
    sandbox_module = types.ModuleType("azure.containerapps.sandbox")

    class GroupClient:
        def __init__(self, *args):
            calls.append(("group", args))

    class ManagementClient:
        def __init__(self, *args):
            calls.append(("management", args))

    class EgressPolicy:
        pass

    sandbox_module.SandboxGroupClient = GroupClient
    sandbox_module.SandboxGroupManagementClient = ManagementClient
    sandbox_module.EgressPolicy = EgressPolicy
    sandbox_module.endpoint_for_region = lambda region: "https://endpoint/" + region

    monkeypatch.setitem(sys.modules, "azure", azure)
    monkeypatch.setitem(sys.modules, "azure.containerapps", containerapps)
    monkeypatch.setitem(sys.modules, "azure.containerapps.sandbox", sandbox_module)

    credential = object()
    group, management, policy_type = create_aca_sandbox_clients(
        region="uaenorth",
        credential=credential,
        subscription_id="subscription",
        resource_group="factory-rg",
        sandbox_group="factory-group",
    )
    assert isinstance(group, GroupClient)
    assert isinstance(management, ManagementClient)
    assert policy_type is EgressPolicy
    assert calls == [
        ("group", ("https://endpoint/uaenorth", credential, "subscription", "factory-rg", "factory-group")),
        ("management", ("https://endpoint/uaenorth", credential, "subscription", "factory-rg")),
    ]


def test_sdk_client_factory_rejects_invalid_scope_before_import():
    with pytest.raises(ValueError, match="supported region"):
        create_aca_sandbox_clients(
            region="unknown-region",
            credential=object(),
            subscription_id="subscription",
            resource_group="factory-rg",
            sandbox_group="factory-group",
        )


def test_sdk_client_factory_rejects_unreviewed_sdk_version(monkeypatch):
    import software_factory.aca_sandbox_canary as canary_module

    monkeypatch.setattr(canary_module, "package_version", lambda name: "0.2.0")
    with pytest.raises(AcaSandboxCanaryError, match="expected 0.1.0b4"):
        create_aca_sandbox_clients(
            region="uaenorth",
            credential=object(),
            subscription_id="subscription",
            resource_group="factory-rg",
            sandbox_group="factory-group",
        )


def test_image_attestation_signer_supports_encrypted_owner_key(tmp_path):
    import json
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from software_factory.sandbox import TrustedEd25519AttestationVerifier

    private = Ed25519PrivateKey.generate()
    private_path = tmp_path / "encrypted-image-key.pem"
    private_path.write_bytes(
        private.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.BestAvailableEncryption(b"secret-passphrase"),
        )
    )
    private_path.chmod(0o600)
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    signed = sign_image_attestation(
        image_reference=IMAGE_REFERENCE,
        image_digest=IMAGE_DIGEST,
        repository="Ahmeddakhli/software-factory",
        workflow=".github/workflows/build-worker-image.yml",
        commit_sha="a" * 40,
        run_id="12345678",
        signer_id="image-owner",
        private_key_path=private_path,
        passphrase="secret-passphrase",
    )
    attestation_path = tmp_path / "encrypted-attestation.json"
    attestation_path.write_text(json.dumps(signed), encoding="utf-8")
    verifier = OwnerSignedImageAttestationVerifier(
        attestation_path=attestation_path,
        trust_store=TrustedEd25519AttestationVerifier({"image-owner": public}),
        expected_repository="Ahmeddakhli/software-factory",
        expected_workflow=".github/workflows/build-worker-image.yml",
    )
    assert verifier.verify(IMAGE_REFERENCE, IMAGE_DIGEST)["verified"] is True
