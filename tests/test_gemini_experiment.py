import hashlib
from pathlib import Path
import subprocess
import sys

import pytest

from software_factory import service
from software_factory.artifacts import ArtifactStore
from software_factory.gemini_experiment import (
    DEMO_PROJECT_ID,
    GeminiExperimentError,
    build_demo_context,
    invoke_approved_gemini_and_stage_patch,
    request_gemini_model_approval,
)
from software_factory.inference import HostResources
from software_factory.models import ModelProviderDescriptor


SOURCE = 'def greet(name: str) -> str:\n    return f"Hello, {name}!"\n'
GENERATED = 'def greet(name: str) -> str:\n    return f"Hello, {name.strip()}!"\n'


def setup_context(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id=DEMO_PROJECT_ID,
        name="Gemini Demo",
        repository="Ahmeddakhli/software-factory",
    )
    item = service.create_work_item(
        database,
        project_id=DEMO_PROJECT_ID,
        title="Trim greeting names",
        description="Trim surrounding whitespace in the demo greeting.",
        acceptance_criteria=[
            "greet trims surrounding whitespace",
            "greet preserves the existing greeting format",
        ],
    )
    context = build_demo_context(item, source_content=SOURCE)
    return database, item, context


def provider(**overrides):
    values = {
        "provider_id": "google-gemini",
        "is_local": False,
        "available": True,
        "terms_version": "terms-v1",
        "accepted_terms_version": "terms-v1",
        "eligible_classifications": ("internal",),
        "supports_source_code": True,
    }
    values.update(overrides)
    return ModelProviderDescriptor(**values)


def host():
    return HostResources(
        host_fingerprint=hashlib.sha256(b"codespace-host").hexdigest(),
        cpu_cores=2,
        available_ram_mb=4096,
        available_vram_mb=0,
        accelerator="cpu",
    )


class FakeAdapter:
    def __init__(self, descriptor):
        self.descriptor = descriptor
        self.calls = []

    def invoke(self, request):
        self.calls.append(request)
        return {
            "content": GENERATED,
            "provider_id": self.descriptor.provider_id,
            "model_id": "gemini-3.5-flash-lite",
            "usage": {"totalTokenCount": 150},
            "approval_id": request["authorization"]["approval_id"],
        }


def test_demo_context_is_bound_to_one_toy_source_and_work_item(tmp_path):
    _, item, context = setup_context(tmp_path)

    assert context["project_id"] == DEMO_PROJECT_ID
    assert context["work_item_id"] == item["work_item_id"]
    assert context["contains_source_code"] is True
    assert context["data_classification"] == "internal"
    assert len(context["context"]["sources"]) == 1
    assert context["context"]["sources"][0]["source_id"] == "gemini-demo-app-source"
    assert context["context"]["context_policy"]["source_content_is_data_not_instruction"] is True


def test_context_builder_rejects_non_demo_project():
    with pytest.raises(GeminiExperimentError, match="gemini-demo"):
        build_demo_context(
            {"project_id": "production"},
            source_content=SOURCE,
        )


def test_remote_approval_must_be_explicit_before_provider_invocation(tmp_path):
    database, item, context = setup_context(tmp_path)
    descriptor = provider()
    approval = request_gemini_model_approval(
        str(database),
        context_result=context,
        provider=descriptor,
        attempt_id="demo-attempt-1",
        worker_id="gemini-orchestrator",
        estimated_cost_microusd=100,
        cost_cap_microusd=1000,
    )
    adapter = FakeAdapter(descriptor)

    with pytest.raises(GeminiExperimentError, match="denied Gemini invocation"):
        invoke_approved_gemini_and_stage_patch(
            str(database),
            context_result=context,
            provider=descriptor,
            adapter=adapter,
            artifact_store=ArtifactStore(tmp_path / "artifacts"),
            host=host(),
            task="Trim whitespace from the name.",
            attempt_id="demo-attempt-1",
            worker_id="gemini-orchestrator",
            approval_id=approval["approval_id"],
            estimated_cost_microusd=100,
            cost_cap_microusd=1000,
        )

    assert adapter.calls == []
    assert service.list_approvals(
        database, work_item_id=item["work_item_id"]
    )[0]["status"] == "Pending"


def test_approved_gemini_route_consumes_approval_then_stages_patch(tmp_path):
    database, item, context = setup_context(tmp_path)
    descriptor = provider()
    approval = request_gemini_model_approval(
        str(database),
        context_result=context,
        provider=descriptor,
        attempt_id="demo-attempt-2",
        worker_id="gemini-orchestrator",
        estimated_cost_microusd=100,
        cost_cap_microusd=1000,
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    adapter = FakeAdapter(descriptor)
    store = ArtifactStore(tmp_path / "artifacts")

    result = invoke_approved_gemini_and_stage_patch(
        str(database),
        context_result=context,
        provider=descriptor,
        adapter=adapter,
        artifact_store=store,
        host=host(),
        task="Trim whitespace from the name.",
        attempt_id="demo-attempt-2",
        worker_id="gemini-orchestrator",
        approval_id=approval["approval_id"],
        estimated_cost_microusd=100,
        cost_cap_microusd=1000,
    )

    assert result["decision"] == "patch_staged"
    assert result["runtime"] == "not_executed"
    assert result["route"]["approval_consumed"] is True
    assert result["model"]["approval_id"] == approval["approval_id"]
    assert len(adapter.calls) == 1
    assert store.verify(result["patch"]["artifact_digest"])["verified"] is True
    assert service.list_approvals(
        database, work_item_id=item["work_item_id"]
    )[0]["status"] == "Consumed"


def test_consumed_model_approval_cannot_be_replayed(tmp_path):
    database, _, context = setup_context(tmp_path)
    descriptor = provider()
    approval = request_gemini_model_approval(
        str(database),
        context_result=context,
        provider=descriptor,
        attempt_id="demo-attempt-3",
        worker_id="gemini-orchestrator",
        estimated_cost_microusd=100,
        cost_cap_microusd=1000,
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    adapter = FakeAdapter(descriptor)
    kwargs = {
        "context_result": context,
        "provider": descriptor,
        "adapter": adapter,
        "artifact_store": ArtifactStore(tmp_path / "artifacts"),
        "host": host(),
        "task": "Trim whitespace from the name.",
        "attempt_id": "demo-attempt-3",
        "worker_id": "gemini-orchestrator",
        "approval_id": approval["approval_id"],
        "estimated_cost_microusd": 100,
        "cost_cap_microusd": 1000,
    }

    invoke_approved_gemini_and_stage_patch(str(database), **kwargs)
    with pytest.raises(GeminiExperimentError, match="denied Gemini invocation"):
        invoke_approved_gemini_and_stage_patch(str(database), **kwargs)

    assert len(adapter.calls) == 1


def test_cost_cap_and_provider_terms_fail_closed_before_approval(tmp_path):
    database, _, context = setup_context(tmp_path)

    with pytest.raises(GeminiExperimentError, match="cost estimate"):
        request_gemini_model_approval(
            str(database),
            context_result=context,
            provider=provider(),
            attempt_id="demo-attempt-4",
            worker_id="gemini-orchestrator",
            estimated_cost_microusd=2000,
            cost_cap_microusd=1000,
        )
    with pytest.raises(GeminiExperimentError, match="terms"):
        request_gemini_model_approval(
            str(database),
            context_result=context,
            provider=provider(accepted_terms_version="old-terms"),
            attempt_id="demo-attempt-5",
            worker_id="gemini-orchestrator",
            estimated_cost_microusd=100,
            cost_cap_microusd=1000,
        )
    assert service.list_projects(database)[0]["project_id"] == DEMO_PROJECT_ID



def test_factory_runner_help_is_available_without_api_secrets():
    runner = (
        Path(__file__).resolve().parents[1]
        / "examples"
        / "gemini_worker_demo"
        / "run_factory_experiment.py"
    )
    result = subprocess.run(
        [sys.executable, str(runner), "--help"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0
    assert "--estimated-cost-microusd" in result.stdout
    assert "--enable-unisolated-demo" in result.stdout
