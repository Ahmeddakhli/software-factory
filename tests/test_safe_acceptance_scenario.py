from __future__ import annotations

import hashlib

import pytest

from software_factory import service
from software_factory.aca_sandbox_runtime import AcaSandboxRuntime, AcaSandboxSpec
from software_factory.artifacts import ArtifactStore
from software_factory.backup import create_backup, create_backup_key, restore_backup
from software_factory.cloudflare_pages import (
    CloudflarePagesClient,
    CloudflarePagesError,
    PagesConfig,
)
from software_factory.deployment_broker import CloudflarePagesDeploymentBroker
from software_factory.deployment_store import list_deployment_runs
from software_factory.inference import HostResources, ModelCandidate, TaskRequirements, resource_aware_route
from software_factory.models import ModelProviderDescriptor
from software_factory.runtime import ExecutionResult, FixtureRuntime, RuntimeNotQualified, RuntimeSupervisor
from software_factory.verification import record_fixture_verification, verification_gate
from factory_test_support import create_approved_dispatch_attempt


class _NoProviderCalls:
    def __init__(self):
        self.calls = []

    def request(self, method, url, *, headers, body, timeout):
        self.calls.append((method, url))
        raise AssertionError("provider transport must not be called in the safe acceptance scenario")


class _UnqualifiedGate:
    def assert_qualified(self, adapter_id):
        raise RuntimeNotQualified("G-A/G-B not qualified")


def test_safe_acceptance_keeps_approvals_backup_runtime_and_deployment_fail_closed(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="safe-acceptance",
        name="Safe Acceptance",
        repository="owner/safe-acceptance",
    )
    item = service.create_work_item(
        database,
        project_id="safe-acceptance",
        title="Safe acceptance deployment",
        description="Exercise approvals, backup, and execution/deployment gates without running project code",
        acceptance_criteria=["No unqualified execution or unapproved provider side effect occurs"],
    )

    artifact_root = tmp_path / "artifacts"
    store = ArtifactStore(artifact_root)
    artifact = store.put_bytes(b"immutable acceptance fixture")

    output = tmp_path / "dist"
    output.mkdir()
    (output / "index.html").write_text("<html>safe acceptance</html>", encoding="utf-8")
    transport = _NoProviderCalls()
    config = PagesConfig(
        account_id="a" * 32,
        project_names={
            "preview": "factory-preview",
            "staging": "factory-staging",
            "production": "factory-production",
        },
        api_token="fixture-token",
    )
    base_client = CloudflarePagesClient(config, transport=transport)
    broker = CloudflarePagesDeploymentBroker(
        database,
        base_client,
        qualification_check=lambda: True,
    )
    plan = broker.plan_static(
        output,
        environment="preview",
        branch="feature/safe-acceptance",
        commit_sha="b" * 40,
        factory_project_id="safe-acceptance",
        work_item_id=item["work_item_id"],
    )
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action=plan["action"],
        subject_digest=plan["subject_digest"],
        scope=plan["scope"],
    )
    approved = service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    assert approved["status"] == "Approved"

    with pytest.raises(
        CloudflarePagesError,
        match="trusted owner approval identity provider is not configured",
    ):
        broker.deploy_static(
            output,
            environment="preview",
            branch="feature/safe-acceptance",
            commit_sha="b" * 40,
            approval_id=approval["approval_id"],
            factory_project_id="safe-acceptance",
            work_item_id=item["work_item_id"],
        )

    runtime = AcaSandboxRuntime(
        client=object(),
        qualification_gate=_UnqualifiedGate(),
        artifact_store=store,
        spec=AcaSandboxSpec(
            region="uaenorth",
            disk_image_id=(
                "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/"
                "sandboxGroups/grp/diskImages/worker"
            ),
            image_digest="sha256:" + "c" * 64,
            cpu_millicores=250,
            memory_mib=512,
            max_runtime_seconds=60,
        ),
        command_provider=lambda _: "python -c 'raise SystemExit(0)'",
    )
    with pytest.raises(RuntimeNotQualified, match="G-A/G-B not qualified"):
        runtime.execute({})

    # A qualified remote model remains metadata-only until exact per-attempt
    # egress approval is supplied; routing must not itself make a network call.
    qualification_digest = hashlib.sha256(b"safe-acceptance-model-report").hexdigest()
    remote_candidate = ModelCandidate(
        model_id="remote-safe-acceptance",
        provider=ModelProviderDescriptor(
            provider_id="remote-provider-safe-acceptance",
            is_local=False,
            available=True,
            terms_version="v1",
            accepted_terms_version="v1",
            eligible_classifications=("public", "internal", "confidential"),
            supports_source_code=True,
        ),
        qualification_digest=qualification_digest,
        host_fingerprint=None,
        supported_task_types=("code_review",),
        quality_score=0.9,
        max_context_tokens=32000,
        min_cpu_cores=1,
        min_ram_mb=512,
        min_vram_mb=0,
        required_accelerator=None,
        estimated_latency_ms=1000,
        eligible_classifications=("public", "internal", "confidential"),
        supports_source_code=True,
        estimated_cost_microusd=1500,
    )
    remote_route = resource_aware_route(
        HostResources(
            host_fingerprint=hashlib.sha256(b"safe-acceptance-host").hexdigest(),
            cpu_cores=2,
            available_ram_mb=1024,
            available_vram_mb=0,
            accelerator="cpu",
        ),
        TaskRequirements(
            task_type="code_review",
            minimum_quality=0.75,
            context_tokens=12000,
            data_classification="confidential",
            contains_source_code=True,
            maximum_latency_ms=30000,
            cost_cap_microusd=5000,
        ),
        [remote_candidate],
        qualification_verifier=lambda record: record["qualification_digest"] == qualification_digest,
    )
    assert remote_route["decision"] == "deny"
    assert remote_route["reason_code"] == "remote_approval_required"
    assert remote_route["approval_consumed"] is False
    assert remote_route["model_invoked"] is False
    assert remote_route["network_request_performed"] is False

    assert transport.calls == []
    assert list_deployment_runs(database, project_id="safe-acceptance") == []
    persisted_approval = service.list_approvals(
        database, work_item_id=item["work_item_id"]
    )[0]
    assert persisted_approval["status"] == "Approved"

    key_file = tmp_path / "offline-backup-key.bin"
    backup_file = tmp_path / "factory-safe-acceptance.sfb"
    restore_dir = tmp_path / "restored"
    create_backup_key(key_file)
    backup_result = create_backup(database, artifact_root, backup_file, key_file)
    assert backup_result["encrypted"] is True
    assert backup_result["format_version"] == 2
    restored = restore_backup(backup_file, key_file, restore_dir)
    assert restored["restored"] is True

    restored_db = restore_dir / "database.sqlite3"
    restored_approval = service.list_approvals(
        restored_db, work_item_id=item["work_item_id"]
    )[0]
    assert restored_approval["status"] == "Approved"
    assert list_deployment_runs(restored_db, project_id="safe-acceptance") == []
    restored_store = ArtifactStore(restore_dir / "artifacts")
    assert restored_store.get_bytes(artifact["digest"]) == b"immutable acceptance fixture"

    # Fixture verification is useful evidence, but it must never open the
    # trusted verification/review/delivery gate.
    fixture_item = service.create_work_item(
        database,
        project_id="safe-acceptance",
        title="Fixture-only verification boundary",
        description="Prove that deterministic fixture output cannot become trusted verification evidence",
        acceptance_criteria=["The fixture-only acceptance path remains untrusted"],
    )
    for version, target in enumerate(["Clarifying", "Specified", "Planned", "Ready"]):
        service.transition_work_item(
            database,
            work_item_id=fixture_item["work_item_id"],
            target_status=target,
            expected_version=version,
        )
    fixture_dispatch = create_approved_dispatch_attempt(database, fixture_item)
    fixture_attempt_id = fixture_dispatch["attempt_id"]
    fixture_execution = RuntimeSupervisor(
        str(database),
        FixtureRuntime({"pass": ExecutionResult(exit_code=0, stdout="fixture only")}),
    ).run_attempt(
        attempt_id=fixture_attempt_id,
        worker_id="implementer-01",
        fixture_id="pass",
    )
    assert fixture_execution["status"] == "Succeeded"
    service.transition_work_item(
        database,
        work_item_id=fixture_item["work_item_id"],
        target_status="InProgress",
        expected_version=4,
    )
    service.transition_work_item(
        database,
        work_item_id=fixture_item["work_item_id"],
        target_status="Verifying",
        expected_version=5,
    )
    fixture_verification = record_fixture_verification(
        database,
        attempt_id=fixture_attempt_id,
        results=[{
            "criterion_index": 0,
            "status": "Passed",
            "summary": "Fixture reports the criterion passed",
        }],
    )
    assert fixture_verification["trusted"] == 0
    fixture_gate = verification_gate(database, work_item_id=fixture_item["work_item_id"])
    assert fixture_gate["trusted_passed_for_current_phase"] is False
    assert fixture_gate["ready_for_independent_review"] is False
    assert fixture_gate["delivery_eligible"] is False
    assert fixture_gate["fixture_results_count_as_trusted"] is False
