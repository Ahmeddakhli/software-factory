"""Offline tests of the experimental full-flow profile: fake Gemini transport, ephemeral test-only gates,
temp databases. No network, no real key, no production data."""
import hashlib
import json
import os
from datetime import datetime, timezone

import pytest

from pricing_support import limits_scope, make_policy
from test_local_sandbox_runtime import _OkGate, _gate, _signed_report, usable
from software_factory import dispatch_store, experimental_full_flow as ff, service
from approval_support import approve_worker_execution
from software_factory.coordinator import Coordinator
from software_factory.gemini_text_adapter import GeminiTextModelAdapter
from software_factory.inference import HostResources, ModelCandidate, TaskRequirements
from software_factory.model_invocation import QualifiedProviderBinding, compute_adapter_source_digest
from software_factory.models import ModelEgressBroker, ModelProviderDescriptor
from software_factory.runtime import LocalSandboxRuntime, RuntimeNotQualified

GOOD = ("import re\n\n\ndef slugify(text):\n    if not isinstance(text, str):\n        raise TypeError('text')\n"
        "    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')\n")
WRONG = "def slugify(text):\n    return text\n"
MODEL = "gemini-3.5-flash-lite"


def reply(source):
    return json.dumps({"files": {"slugify.py": source}})


def gemini_response(source):
    return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": reply(source)}]}}],
            "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 120}, "modelVersion": "v1"}


class FakeTransport:
    def __init__(self, source=GOOD):
        self.calls, self.source = [], source

    def post_json(self, url, *, headers, body, timeout_seconds, max_response_bytes):
        self.calls.append({"url": url, "body": json.loads(body)})
        return gemini_response(self.source)


@pytest.fixture(autouse=True)
def opt_in(monkeypatch):
    monkeypatch.setenv(ff.ENV_OPT_IN, "1")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


def make_world(tmp_path, *, generate=None, enabled=True, approve_worker=True):
    db = tmp_path / "factory.sqlite3"
    prepared = ff.prepare_full_flow(db)
    worker_approval = ff.request_worker_approval(db, prepared)
    if approve_worker:
        approve_worker_execution(db, worker_approval["approval_id"])
    contract = ff.build_dispatch_contract(db, prepared, approval_id=worker_approval["approval_id"])
    if approve_worker:
        ff.enqueue_attempt(db, contract, plan_id=prepared["plan_id"], delegation_id=prepared["delegation_id"])
    sandbox = LocalSandboxRuntime(qualification_gate=_OkGate(), workspace_root=tmp_path / "ws")
    runtime = ff.FullFlowRuntime(database_path=db, sandbox=sandbox, generate=generate or (lambda c: reply(GOOD)), enabled=enabled)
    return db, prepared, contract, runtime, Coordinator(db, runtime), worker_approval


def test_prepare_runs_real_intake_spec_and_plan_but_creates_no_approval_grant_or_attempt(tmp_path):
    db = tmp_path / "f.sqlite3"
    prepared = ff.prepare_full_flow(db)
    assert prepared["specification"]["artifact_type"] == "specification" and prepared["plan"]["plan_id"]
    item = service.list_work_items(db, project_id=ff.PROJECT_ID) if hasattr(service, "list_work_items") else None
    pending = ff.request_worker_approval(db, prepared)
    assert pending["status"] == "Pending"
    assert dispatch_store.list_dispatch_attempts(db, work_item_id=prepared["work_item"]["work_item_id"]) == []


def test_attempt_cannot_be_enqueued_without_owner_approval(tmp_path):
    db, prepared, contract, *_ = make_world(tmp_path, approve_worker=False)
    with pytest.raises(ValueError):
        ff.enqueue_attempt(db, contract, plan_id=prepared["plan_id"], delegation_id=prepared["delegation_id"])


def test_disabled_by_default_and_without_env_and_before_any_lease(tmp_path, monkeypatch):
    db, prepared, contract, runtime, coord, _ = make_world(tmp_path, enabled=False)
    with pytest.raises(RuntimeNotQualified):
        coord.run_next(worker_id=ff.WORKER_ID)
    assert dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])["status"] == "Created"
    runtime.enabled = True
    monkeypatch.delenv(ff.ENV_OPT_IN)
    with pytest.raises(RuntimeNotQualified):
        coord.run_next(worker_id=ff.WORKER_ID)
    assert ff.full_flow_status()["exposed_through_cli"] is False


def test_signed_sandbox_proof_is_still_mandatory(tmp_path):
    db = tmp_path / "f.sqlite3"
    report, pub = _signed_report(sign=False)
    gate = _gate(tmp_path, report, pub)
    coord = ff.build_full_flow_coordinator(db, report_path=gate.report_path, trust_store_path=gate.trust_store_path,
                                           workspace_root=tmp_path / "w", generate=lambda c: reply(GOOD), enabled=True)
    with pytest.raises(RuntimeNotQualified):
        coord.runtime.assert_qualified()


@usable
def test_full_pipeline_good_code_passes_factory_authored_tests_in_the_sandbox(tmp_path):
    db, prepared, contract, runtime, coord, _ = make_world(tmp_path)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["status"] == "Succeeded" and result["runtime"] == ff.PROFILE
    assert "OK" in result["execution"]["stderr"]  # unittest summary
    report = runtime.reports[0]
    assert report["tests_passed"] and report["model_calls"] == 1 and set(report["generated_sha256"]) == {"slugify.py"}
    assert list((tmp_path / "ws").iterdir()) == []  # disposable workspace removed
    assert dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])["status"] == "Succeeded"


@usable
def test_wrong_generated_code_fails_the_attempt_honestly(tmp_path):
    db, prepared, contract, runtime, coord, _ = make_world(tmp_path, generate=lambda c: reply(WRONG))
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["status"] == "Failed" and runtime.reports[0]["tests_passed"] is False
    assert dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])["status"] == "Failed"


@pytest.mark.parametrize("content", [
    "not json", json.dumps({"files": {"other.py": "x=1"}}), json.dumps({"files": {"slugify.py": GOOD, "evil.py": "x"}}),
    json.dumps({"files": {"../slugify.py": GOOD}}), json.dumps({"files": {"slugify.py": "def ("}}),
    json.dumps({"files": {"slugify.py": "x" * 20000}}), json.dumps({"slugify.py": GOOD}), "", json.dumps({"files": {"slugify.py": ""}}),
])
def test_reply_parser_rejects_everything_except_the_one_allowed_valid_file(content):
    with pytest.raises(ff.FullFlowError):
        ff.parse_generated_files(content)


def test_parser_accepts_fenced_json():
    assert ff.parse_generated_files("```json\n" + reply(GOOD) + "\n```") == {"slugify.py": GOOD}


def test_generation_failure_marks_attempt_failed_runs_nothing_and_never_retries(tmp_path):
    calls = []

    def boom(contract):
        calls.append(1)
        raise ff.FullFlowError("gateway refused")
    db, prepared, contract, runtime, coord, _ = make_world(tmp_path, generate=boom)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["status"] == "Failed" and result["error_type"] == "FullFlowError"
    assert calls == [1] and runtime.model_calls == 1
    assert not (tmp_path / "ws").exists() or list((tmp_path / "ws").iterdir()) == []
    with pytest.raises((ff.FullFlowError, ValueError)):  # a second execute is refused: no retry, no 2nd call
        runtime.execute(contract)
    assert calls == [1]


def test_model_call_budget_cannot_be_raised():
    with pytest.raises(ValueError):
        ff.FullFlowRuntime(database_path='x', sandbox=LocalSandboxRuntime(), generate=lambda c: "", enabled=True, max_model_calls=2)


def test_secrets_are_redacted_from_results():
    assert "AIza" not in ff.redact("key=AIzaSyA1234567890abcdefghijk in output")
    assert "secret" not in ff.redact("x-goog-api-key: secret-value")


@usable
def test_generated_code_cannot_read_outside_files_use_network_or_write_outside_its_workspace(tmp_path):
    secret_db = tmp_path / "secret-store.db"
    secret_db.write_text("PRODUCTION-SECRET")
    outside = tmp_path / "outside-marker"
    probe = f'''
import socket
def slugify(text):
    if not isinstance(text, str):
        raise TypeError("t")
    return text
def _probe():
    out = []
    try:
        open({str(secret_db)!r}).read(); out.append("ESCAPED-READ")
    except OSError:
        out.append("READ-BLOCKED")
    try:
        open({str(outside)!r}, "w").write("x"); out.append("ESCAPED-WRITE")
    except OSError:
        out.append("WRITE-BLOCKED")
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=2); out.append("ESCAPED-NET")
    except OSError:
        out.append("NET-BLOCKED")
    print(" ".join(out))
_probe()
'''
    db, prepared, contract, runtime, coord, _ = make_world(tmp_path, generate=lambda c: reply(probe))
    result = coord.run_next(worker_id=ff.WORKER_ID)
    text = result["execution"]["stdout"] + result["execution"]["stderr"]
    assert "ESCAPED" not in text and "READ-BLOCKED" in text and "WRITE-BLOCKED" in text and "NET-BLOCKED" in text
    assert not outside.exists() and secret_db.read_text() == "PRODUCTION-SECRET"


@usable
def test_runaway_generated_code_is_killed_cleaned_up_and_recorded_failed(tmp_path):
    loop = "def slugify(text):\n    return text\nwhile True:\n    pass\n"
    db, prepared, contract, runtime, coord, _ = make_world(tmp_path, generate=lambda c: reply(loop))
    runtime.sandbox.limits = __import__("software_factory.local_sandbox", fromlist=["Limits"]).Limits(wall_seconds=2)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["status"] == "Failed" and result["execution"]["exit_code"] == 124
    assert list((tmp_path / "ws").iterdir()) == []
    import subprocess
    units = subprocess.run(["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", "sf-sandbox-*"],
                           capture_output=True, text=True).stdout
    assert "sf-sandbox" not in units


# ---- the real gateway path with a fake Gemini transport ----
def gateway_world(tmp_path, *, policy="ok", approve_model=True, qualify=True, price_version="v1"):
    db, prepared, contract, runtime, coord, _ = make_world(tmp_path)
    item = {**prepared["work_item"]}
    provider = ModelProviderDescriptor(provider_id="google-gemini", is_local=False, available=True,
                                       terms_version="test-terms", accepted_terms_version="test-terms",
                                       eligible_classifications=("internal", "public", "confidential", "restricted"),
                                       supports_source_code=True)
    transport = FakeTransport()
    adapter = GeminiTextModelAdapter(descriptor=provider, model_id=MODEL, api_key="test-only-key",
                                     transport=transport, model_version="v1")
    digest = compute_adapter_source_digest(adapter)
    pricing = make_policy(MODEL, provider_id="google-gemini", rate_in=2000, rate_out=100000)
    probe_gen = ff.GatewayGenerator(db, work_item=item, gateway_kwargs={}, cost_cap_microusd=1000,
                                    estimated_cost_microusd=140)
    request = probe_gen.build_request(contract)
    classification = request["data_classification"]
    task = TaskRequirements(task_type="implementation", minimum_quality=0.5, context_tokens=1000,
                            data_classification=classification, contains_source_code=request["contains_source_code"],
                            maximum_latency_ms=60000, cost_cap_microusd=1000)
    candidate = ModelCandidate(
        model_id=MODEL, provider=provider, qualification_digest=hashlib.sha256(b"q").hexdigest(),
        host_fingerprint=None, supported_task_types=("implementation",), quality_score=0.9, max_context_tokens=32000,
        min_cpu_cores=1, min_ram_mb=1, min_vram_mb=0, required_accelerator=None, estimated_latency_ms=3000,
        eligible_classifications=(classification,), supports_source_code=request["contains_source_code"],
        estimated_cost_microusd=140)
    host = HostResources(host_fingerprint=hashlib.sha256(b"h").hexdigest(), cpu_cores=2, available_ram_mb=4096,
                         available_vram_mb=0, accelerator="cpu")
    approval_id = None
    if approve_model:
        scope = {"project_id": ff.PROJECT_ID, "work_item_id": contract["work_item_id"],
                 "attempt_id": contract["attempt_id"], "worker_id": contract["worker_id"],
                 "provider_id": "google-gemini", "terms_version": "test-terms",
                 "data_classification": classification,
                 "contains_source_code": str(request["contains_source_code"]).lower(),
                 "cost_cap_microusd": "1000", "estimated_cost_microusd": "140", "model_id": MODEL,
                 **limits_scope(pricing, max_input=20_000, max_output=1000, worst=140)}
        approval = service.request_approval(db, work_item_id=contract["work_item_id"], action="model.remote",
                                            subject_digest=request["context_digest"], scope=scope)
        service.decide_approval(db, approval_id=approval["approval_id"], decision="Approved", expected_version=0)
        approval_id = approval["approval_id"]
    kwargs = dict(
        host=host, task=task, candidates=[candidate],
        provider_adapters={"google-gemini": QualifiedProviderBinding(adapter, digest)},
        qualification_verifier=lambda r: qualify, adapter_qualification_verifier=lambda c: qualify,
        broker=ModelEgressBroker(), remote_approval_id=approval_id, max_input_tokens=20_000,
        max_output_tokens=1000, pricing_policy=None if policy is None else pricing,
        pricing_model_versions={MODEL: price_version})
    generator = ff.GatewayGenerator(db, work_item=item, gateway_kwargs=kwargs, cost_cap_microusd=1000,
                                    estimated_cost_microusd=140)
    runtime.generate = generator
    return db, contract, runtime, coord, transport


@usable
def test_real_gateway_path_with_fake_transport_runs_the_full_pipeline(tmp_path):
    db, contract, runtime, coord, transport = gateway_world(tmp_path)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["status"] == "Succeeded"
    assert len(transport.calls) == 1
    sent = transport.calls[0]["body"]
    assert sent["generationConfig"]["maxOutputTokens"] == 1000
    assert "test-only-key" not in json.dumps(runtime.reports) and "test-only-key" not in json.dumps(result)


@pytest.mark.parametrize("variant,expect", [
    ({"approve_model": False}, "refused"),                 # no exact egress approval
    ({"policy": None}, None),                              # missing pricing policy
    ({"price_version": "v9"}, None),                       # priced model version does not match the adapter
    ({"qualify": False}, None),                            # invalid qualification
])
def test_gateway_refusals_fail_the_attempt_and_send_nothing(tmp_path, variant, expect):
    db, contract, runtime, coord, transport = gateway_world(tmp_path, **variant)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["status"] == "Failed" and transport.calls == []
    assert runtime.reports[0].get("generated_sha256") is None
    assert not (tmp_path / "ws").exists() or list((tmp_path / "ws").iterdir()) == []


def test_status_declares_no_cli_exposure_and_cli_source_has_no_reference():
    import software_factory.cli as cli
    from pathlib import Path
    source = Path(cli.__file__).read_text()
    assert "experimental_full_flow" not in source and "FullFlowRuntime" not in source


# ---- generic ideas (model also writes the tests: lower assurance, stated in the evidence) ----
def test_generic_task_validates_the_idea_and_declares_lower_assurance():
    task = ff.generic_task("Compute the n-th Fibonacci number safely")
    assert task.tests_authored_by.startswith("model") and task.files == ("solution.py", "test_solution.py")
    for bad in ("short", "x" * 1001, "ok idea here\x00 bad", 5):
        with pytest.raises(ff.FullFlowError):
            ff.generic_task(bad)


def test_generic_parser_requires_exactly_both_files():
    task = ff.generic_task("Compute the n-th Fibonacci number safely")
    both = json.dumps({"files": {"solution.py": "x = 1\n", "test_solution.py": "y = 2\n"}})
    assert set(ff.parse_generated_files(both, task)) == {"solution.py", "test_solution.py"}
    for content in (json.dumps({"files": {"solution.py": "x = 1\n"}}),
                    json.dumps({"files": {"solution.py": "x", "test_solution.py": "y", "extra.py": "z"}}),
                    json.dumps({"files": {"solution.py": "x = 1\n", "test_solution.py": "def ("}})):
        with pytest.raises(ff.FullFlowError):
            ff.parse_generated_files(content, task)


@usable
@pytest.mark.parametrize("demo", ["slugify", "fibonacci"])
def test_runner_simulation_runs_the_whole_pipeline_with_a_labelled_scripted_model(tmp_path, demo):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("fullflow_run", Path(__file__).resolve().parent.parent / "scripts/fullflow_run.py")
    runner = importlib.util.module_from_spec(spec); spec.loader.exec_module(runner)
    out = runner.simulate(demo, gate=_OkGate(), workspace_parent=tmp_path, owner_approval=approve_worker_execution)
    assert out["SIMULATED_MODEL"] is True and out["gemini_called"] is False
    assert out["attempt_status"] == "Succeeded" and out["evidence"]["tests_passed"] and out["workspace_cleaned"]
    assert list(tmp_path.iterdir()) == []  # temp directory removed


def test_runner_check_never_prints_the_key(tmp_path, monkeypatch, capsys):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("fullflow_run2", Path(__file__).resolve().parent.parent / "scripts/fullflow_run.py")
    runner = importlib.util.module_from_spec(spec); spec.loader.exec_module(runner)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyDUMMYDUMMYDUMMYDUMMY123456")
    runner.check()
    captured = capsys.readouterr().out
    assert "AIzaSy" not in captured and "DUMMY" not in captured and "LIVE RUN:" in captured

def test_full_flow_runtime_rejects_direct_execution_without_lease_context(tmp_path):
    calls = []
    db, prepared, contract, runtime, coord, _ = make_world(
        tmp_path, generate=lambda value: calls.append(value) or reply(GOOD)
    )
    dispatch_store.claim_dispatch_attempt(
        db, attempt_id=contract["attempt_id"], worker_id=ff.WORKER_ID, lease_seconds=60
    )
    with pytest.raises(ff.FullFlowError, match="lease-bound execution context is required"):
        runtime.execute(contract)
    assert runtime.model_calls == 0
    assert calls == []


@pytest.mark.parametrize("tamper", ["lease_token", "fencing_token"])
def test_full_flow_runtime_rejects_forged_or_stale_lease_context(tmp_path, tamper):
    calls = []
    db, prepared, contract, runtime, coord, _ = make_world(
        tmp_path, generate=lambda value: calls.append(value) or reply(GOOD)
    )
    lease = dispatch_store.claim_dispatch_attempt(
        db, attempt_id=contract["attempt_id"], worker_id=ff.WORKER_ID, lease_seconds=60
    )
    context = {
        "attempt_id": contract["attempt_id"],
        "dispatch_id": contract["dispatch_id"],
        "worker_id": ff.WORKER_ID,
        "contract_digest": contract["contract_digest"],
        "lease_token": lease["lease_token"],
        "fencing_token": lease["fencing_token"],
    }
    if tamper == "lease_token":
        context["lease_token"] = "not-the-current-lease-token"
    else:
        context["fencing_token"] += 1

    with pytest.raises(ff.FullFlowError, match="lease is no longer valid"):
        runtime.execute(contract, execution_context=context)
    assert runtime.model_calls == 0
    assert calls == []

def test_supervisor_reports_lease_loss_without_masking_runtime_failure(tmp_path, monkeypatch):
    def fail_generation(_contract):
        raise RuntimeError("synthetic runtime failure")

    db, prepared, contract, runtime, coord, _ = make_world(tmp_path, generate=fail_generation)

    def stale_finish(*args, **kwargs):
        raise ValueError("stale fencing token")

    monkeypatch.setattr(dispatch_store, "finish_dispatch_attempt", stale_finish)
    result = coord.run_next(worker_id=ff.WORKER_ID)

    assert result["lease_lost"] is True
    assert result["execution_performed"] is False
    assert result["status"] == "Running"
    assert result["error_type"] == "RuntimeError"
