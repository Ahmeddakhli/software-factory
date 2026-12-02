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

    def result(self, timeout=None):
        self.timeout = timeout
        return self.value


class FakeSandbox:
    def __init__(self, client, *, bad_policy=False, delete_fails=False, payload=None):
        self.client = client
        self.id = "sandbox-1"
        self.labels = {"factory-run": "run-id"}
        self.bad_policy = bad_policy
        self.delete_fails = delete_fails
        self.payload = payload or probe_payload()
        self.policy = SimpleNamespace(
            http=SimpleNamespace(default_action="Allow", traffic_inspection="Full", rules=[]),
            tds=SimpleNamespace(default_action="Allow", rules=[]),
            transport_rules=SimpleNamespace(default_action="Allow", rules=[]),
        )

    def get(self):
        return {"resources": {"cpu": "250m", "memory": "512Mi"}}

    def set_egress_policy(self, policy):
        self.client.events.append("set_egress")
        self.policy = policy

    def get_egress_policy(self):
        self.client.events.append("get_egress")
        if self.bad_policy:
            return SimpleNamespace(
                http=SimpleNamespace(default_action="Allow", traffic_inspection="Full", rules=[]),
                tds=SimpleNamespace(default_action="Allow", rules=[]),
                transport_rules=SimpleNamespace(default_action="Allow", rules=[]),
            )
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

    def begin_create_disk_image(self, image_reference, *, name):
        self.events.append("create_disk_image")
        assert image_reference == IMAGE_REFERENCE
        self.disk.name = name
        return Poller(self.disk)

    def get_disk_image(self, disk_id):
        self.events.append("get_disk_image")
        assert disk_id == "disk-1"
        return self.disk

    def begin_create_sandbox(self, *, disk_id, cpu, memory, labels, entrypoint, cmd, ports):
        self.events.append("create_sandbox")
        self.sandbox.labels = labels
        self.sandbox_create_args = {"entrypoint": entrypoint, "cmd": cmd, "ports": ports}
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
        expected_group_resource_id="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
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

    first_get = client.events.index("get_egress")
    set_policy = client.events.index("set_egress")
    second_get = client.events.index("get_egress", set_policy + 1)
    probe = client.events.index("exec")
    assert first_get < set_policy < second_get < probe
    assert client.sandbox_create_args == {
        "entrypoint": ["python3", "-c"],
        "cmd": ["import time; time.sleep(600)"],
        "ports": [],
    }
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
    assert result["report"]["checks"]["workspace_write_boundary"]["status"] == "NotRun"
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
        expected_group_resource_id="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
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
        expected_group_resource_id="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
        group_policy_verifier=lambda plan: {
            "verified": True,
            "region": plan["region"],
            "resource_id": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
            "identity": {"managed_identity": False},
            "vnet_connections": [],
            "existing_sandboxes": [],
            "max_sandbox_count": 1,
            "default_timeout_seconds": 120,
            "snapshot_digest": "b" * 64,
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
        expected_group_resource_id="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
        group_policy_verifier=lambda plan: {
            "verified": True,
            "region": plan["region"],
            "resource_id": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory",
            "identity": {"managed_identity": False},
            "vnet_connections": [],
            "existing_sandboxes": [],
            "max_sandbox_count": 1,
            "default_timeout_seconds": 120,
            "snapshot_digest": "b" * 64,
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

    monkeypatch.setattr(canary_module, "package_version", lambda name: "1.0.0b1")
    monkeypatch.setattr(canary_module.sys, "version_info", (3, 13, 0))
    calls = []
    azure = types.ModuleType("azure")
    azure.__path__ = []
    containerapps = types.ModuleType("azure.containerapps")
    containerapps.__path__ = []
    sandbox_module = types.ModuleType("azure.containerapps.sandbox")
    mgmt = types.ModuleType("azure.mgmt")
    mgmt.__path__ = []
    resource_module = types.ModuleType("azure.mgmt.resource")

    class GroupClient:
        def __init__(self, endpoint, credential, **kwargs):
            calls.append(("group", endpoint, credential, kwargs))

        def close(self):
            calls.append(("group_close",))

    class Resources:
        def get_by_id(self, resource_id, api_version):
            calls.append(("get_by_id", resource_id, api_version))
            return SimpleNamespace(id=resource_id)

        def list_by_resource_group(self, resource_group):
            calls.append(("list_by_resource_group", resource_group))
            group_id = "/subscriptions/subscription/resourceGroups/factory-rg/providers/Microsoft.App/sandboxGroups/factory-group"
            return [
                SimpleNamespace(
                    id=group_id + "/vnetConnections/connection-1",
                    type="Microsoft.App/sandboxGroups/vnetConnections",
                ),
                SimpleNamespace(
                    id=group_id + "-other/vnetConnections/connection-2",
                    type="Microsoft.App/sandboxGroups/vnetConnections",
                ),
            ]

    class ResourceManagementClient:
        def __init__(self, credential, subscription_id):
            calls.append(("arm", credential, subscription_id))
            self.resources = Resources()

        def close(self):
            calls.append(("arm_close",))

    sandbox_module.SandboxGroupClient = GroupClient
    sandbox_module.endpoint_for_region = lambda region: "https://endpoint/" + region
    resource_module.ResourceManagementClient = ResourceManagementClient

    monkeypatch.setitem(sys.modules, "azure", azure)
    monkeypatch.setitem(sys.modules, "azure.containerapps", containerapps)
    monkeypatch.setitem(sys.modules, "azure.containerapps.sandbox", sandbox_module)
    monkeypatch.setitem(sys.modules, "azure.mgmt", mgmt)
    monkeypatch.setitem(sys.modules, "azure.mgmt.resource", resource_module)

    credential = object()
    group, management = create_aca_sandbox_clients(
        region="uaenorth",
        credential=credential,
        subscription_id="subscription",
        resource_group="factory-rg",
        sandbox_group="factory-group",
    )
    assert isinstance(group, GroupClient)
    assert management.get_group("factory-group").id.endswith("/sandboxGroups/factory-group")
    connections = management.list_vnet_connections("factory-group")
    assert len(connections) == 1
    assert connections[0].id.endswith("/vnetConnections/connection-1")
    assert calls == [
        ("group", "https://endpoint/uaenorth", credential, {
            "subscription_id": "subscription",
            "resource_group": "factory-rg",
            "sandbox_group": "factory-group",
        }),
        ("arm", credential, "subscription"),
        ("get_by_id", "/subscriptions/subscription/resourceGroups/factory-rg/providers/Microsoft.App/sandboxGroups/factory-group", "2026-07-01"),
        ("list_by_resource_group", "factory-rg"),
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
    monkeypatch.setattr(canary_module.sys, "version_info", (3, 13, 0))
    with pytest.raises(AcaSandboxCanaryError, match="expected 1.0.0b1"):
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



def test_sdk_client_factory_rejects_python_312_before_import(monkeypatch):
    import software_factory.aca_sandbox_canary as canary_module

    monkeypatch.setattr(canary_module.sys, "version_info", (3, 12, 0))
    monkeypatch.setattr(canary_module, "package_version", lambda name: "1.0.0b1")
    with pytest.raises(AcaSandboxCanaryError, match="Python 3.13"):
        create_aca_sandbox_clients(
            region="uaenorth",
            credential=object(),
            subscription_id="subscription",
            resource_group="factory-rg",
            sandbox_group="factory-group",
        )


def test_aca_canary_rejects_a_different_group_resource_id_before_creation(tmp_path):
    client = FakeGroupClient()
    instance = canary(tmp_path, client)
    instance.expected_group_resource_id = (
        "/subscriptions/other/resourceGroups/rg/providers/Microsoft.App/sandboxGroups/factory"
    )
    with pytest.raises(AcaSandboxCanaryError, match="sandbox-group evidence"):
        run(instance)
    assert client.events == []


def test_aca_canary_cleanup_list_failure_fails_closed_and_retains_disk_image(tmp_path):
    client = FakeGroupClient()
    original = client.begin_create_sandbox

    def fail_after_creation(**kwargs):
        original(**kwargs)
        raise RuntimeError("poller failed after remote create")

    client.begin_create_sandbox = fail_after_creation

    def list_failure():
        raise RuntimeError("cannot verify sandbox absence")

    client.list_sandboxes = list_failure
    result = run(canary(tmp_path, client))
    assert result["cleanup"]["sandbox_absent"] is False
    assert result["cleanup"]["image_deleted"] is False
    assert result["cleanup"]["image_absent"] is False
    assert result["report"]["checks"]["cleanup"]["status"] == "Failed"
    assert client.image_deleted is False
