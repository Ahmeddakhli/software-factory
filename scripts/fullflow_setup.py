#!/usr/bin/env python3
"""One-time setup for the live full-flow run, in OWNER SELF-REVIEW mode (not independent review).

  fullflow_setup.py adapter-sign  --pricing-sha256 H   build + sign (you confirm) the adapter manifest   (no network)
  fullflow_setup.py eval-prepare  --pricing-sha256 H   10 PENDING model.remote approvals, one per eval case (no network)
  fullflow_setup.py eval-run      --pricing-sha256 H --i-approve-ten-live-calls
                                                       the 10 gated calls (you must have approved all 10) -> evidence
  fullflow_setup.py qual-sign     --pricing-sha256 H   build + sign (you confirm) the model-qualification manifest

Signing uses the owner key and ONLY happens when you type SIGN. Nothing is signed or approved on your behalf.
The key is read from GEMINI_API_KEY (eval-run only).
"""
import argparse, base64, hashlib, json, os, sys, time, uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fullflow_live as live
from software_factory import model_evaluation as me
from software_factory import service
from software_factory.gemini_text_adapter import GeminiTextModelAdapter
from software_factory.inference import ModelCandidate, TaskRequirements
from software_factory.model_invocation import (
    QualifiedProviderBinding, compute_adapter_source_digest, invoke_resource_aware_model)
from software_factory.model_qualification_attestation import (
    build_model_qualification_manifest, finalize_model_qualification_manifest,
    model_qualification_signing_payload)
from software_factory.models import ModelEgressBroker, ModelProviderDescriptor
from software_factory.secret_redaction import install_script_guards
from software_factory.provider_adapter_attestation import (
    ProviderAdapterAttestationGate, build_provider_adapter_manifest, finalize_provider_adapter_manifest,
    provider_adapter_manifest_signing_payload)

HOME = live.HOME
OWNER_KEY = HOME / "attestation" / "owner-ed25519.pem"
EVIDENCE = HOME / "review" / "eval-evidence.json"
EVAL_STATE = HOME / "fullflow" / "eval-state.json"
MODEL_ID = "gemini-3.5-flash-lite"
CLASSES = ["internal", "public"]
TASK_TYPES = ["analysis", "implementation"]
EVAL_IN, EVAL_OUT = live.MAX_IN, live.MAX_OUT  # same owner-approved caps as the live run
BOOTSTRAP_DIGEST = hashlib.sha256(b"software-factory-eval-bootstrap:gemini-3.5-flash-lite:v1").hexdigest()
EVAL_WORKER = "eval-worker"


def sums_digest():
    return hashlib.sha256((live.REPO / live.SUMS).read_bytes()).hexdigest()


def descriptor():
    t = live.terms()
    return ModelProviderDescriptor(
        provider_id=live.PROVIDER, is_local=False, available=True, terms_version=t["terms_version"],
        accepted_terms_version=t["terms_version"], eligible_classifications=tuple(CLASSES), supports_source_code=False)


def make_adapter(key, model_version):
    return GeminiTextModelAdapter(descriptor=descriptor(), model_id=MODEL_ID, api_key=key, model_version=model_version)


def model_version_of(a):
    return live.load_policy(a.pricing_sha256)._doc["models"][MODEL_ID]["model_version"]


CONFIRM = {"sign": False}


def owner_sign(payload, summary):
    from cryptography.hazmat.primitives import serialization
    print(summary)
    if CONFIRM["sign"]:
        print("--confirm-sign given: you confirm signing exactly the manifest summarised above (OWNER key, self-review).")
    elif input("Type SIGN to sign this exact manifest with the OWNER key (self-review, not independent): ") != "SIGN":
        live.die("aborted; nothing signed")
    import getpass
    data = OWNER_KEY.read_bytes()
    try:
        key = serialization.load_pem_private_key(data, None)
    except TypeError:  # encrypted key: ask for the passphrase (never stored or printed)
        try:
            key = serialization.load_pem_private_key(data, getpass.getpass("Owner key passphrase: ").encode())
        except (TypeError, ValueError):
            live.die("owner key could not be loaded (wrong passphrase?)")
    except (OSError, ValueError):
        live.die("owner key could not be loaded")
    return key.sign(payload)


def write_private(path, data):
    live.private_dir(path.parent)
    path.write_text(data)
    os.chmod(path, 0o600)


def times():
    now = datetime.now(timezone.utc)
    return now.isoformat(), (now + timedelta(days=30)).isoformat()


def cmd_adapter_sign(a):
    version = model_version_of(a)
    adapter = make_adapter("unused-no-network", version)
    issued, expires = times()
    manifest = build_provider_adapter_manifest(
        provider_id=live.PROVIDER, adapter_digest=compute_adapter_source_digest(adapter), package_digest=sums_digest(),
        model_ids=[MODEL_ID], is_local=False, terms_version=live.terms()["terms_version"],
        eligible_classifications=CLASSES, supports_source_code=False, signer_id=live.OWNER_SIGNER,
        issued_at=issued, expires_at=expires)
    sig = owner_sign(provider_adapter_manifest_signing_payload(manifest),
                     f"ADAPTER MANIFEST: adapter_digest={manifest['adapter_digest']}\n package_digest={manifest['package_digest']}\n"
                     f" model={MODEL_ID} classes={CLASSES} source_code=False expires={expires}")
    write_private(live.ADAPTER_MANIFEST, json.dumps(finalize_provider_adapter_manifest(manifest, signature=sig)))
    print("signed:", live.ADAPTER_MANIFEST)


def eval_parts(a, key):
    policy = live.load_policy(a.pricing_sha256)
    version = model_version_of(a)
    adapter = make_adapter(key, version)
    digest = compute_adapter_source_digest(adapter)
    gate = ProviderAdapterAttestationGate(
        manifest_path=live.ADAPTER_MANIFEST, trust_store_path=live.TRUST, independent_signers={},
        owner_signer_ids={live.OWNER_SIGNER}, allow_owner_self_review=True, package=live.package_spec())
    cand = ModelCandidate(
        model_id=MODEL_ID, provider=adapter.descriptor, qualification_digest=BOOTSTRAP_DIGEST, host_fingerprint=None,
        supported_task_types=("analysis",), quality_score=0.85, max_context_tokens=32_000, min_cpu_cores=1,
        min_ram_mb=1, min_vram_mb=0, required_accelerator=None, estimated_latency_ms=30_000,
        eligible_classifications=("public",), supports_source_code=False, estimated_cost_microusd=0)
    return policy, version, adapter, digest, gate, cand


def eval_scope(policy, version, cand, desc, ctx_digest, item, attempt):
    worst = policy.worst_case_microusd(provider_id=live.PROVIDER, model_id=MODEL_ID, model_version=version,
                                       policy_version=policy.policy_version, max_input_tokens=EVAL_IN,
                                       max_output_tokens=EVAL_OUT)
    return {"project_id": live.ff.PROJECT_ID, "work_item_id": item, "attempt_id": attempt, "worker_id": EVAL_WORKER,
            "provider_id": live.PROVIDER, "terms_version": desc.terms_version, "data_classification": "public",
            "contains_source_code": "false", "cost_cap_microusd": str(live.COST_CAP_MICROUSD),
            "estimated_cost_microusd": "0", "model_id": MODEL_ID, "max_input_tokens": str(EVAL_IN),
            "max_output_tokens": str(EVAL_OUT), "pricing_policy_version": policy.policy_version,
            "pricing_policy_sha256": policy.sha256, "worst_case_cost_microusd": str(worst),
            "pricing_tier": policy.tier_for(MODEL_ID)}


def case_request(case, item, attempt):
    ctx = me.case_context(case, project_id=live.ff.PROJECT_ID, work_item_id=item)
    digest = hashlib.sha256(json.dumps(ctx, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"project_id": live.ff.PROJECT_ID, "work_item_id": item, "attempt_id": attempt, "worker_id": EVAL_WORKER,
            "context_digest": digest, "context_bundle": ctx, "data_classification": "public",
            "contains_source_code": False, "estimated_cost_microusd": 0,
            "cost_cap_microusd": live.COST_CAP_MICROUSD}


def cmd_eval_prepare(a):
    live.private_dir(live.DB.parent)
    policy, version, adapter, digest, gate, cand = eval_parts(a, "unused-no-network")
    service.initialize(live.DB)
    try:
        service.register_project(live.DB, project_id=live.ff.PROJECT_ID, name="Full-flow synthetic demo",
                                 repository="local/fullflow-demo")
    except ValueError:
        pass
    item = service.create_work_item(live.DB, project_id=live.ff.PROJECT_ID, title="Model evaluation (synthetic)",
                                    description="Fixed public synthetic evaluation prompts.",
                                    acceptance_criteria=["Evaluation evidence recorded"])["work_item_id"]
    cases = []
    for case in me.CASES:
        attempt = f"eval-{case.case_id}-{uuid.uuid4().hex[:8]}"
        request = case_request(case, item, attempt)
        approval = service.request_approval(
            live.DB, work_item_id=item, action="model.remote", subject_digest=request["context_digest"],
            scope=eval_scope(policy, version, cand, adapter.descriptor, request["context_digest"], item, attempt),
            ttl_seconds=3600)
        cases.append({"case_id": case.case_id, "attempt_id": attempt, "approval_id": approval["approval_id"]})
    write_private(EVAL_STATE, json.dumps({"work_item_id": item, "cases": cases}))
    print(json.dumps({"EXACT_EVAL_RUN": {"model": MODEL_ID, "calls": 10, "max_input_tokens": EVAL_IN,
                                         "max_output_tokens": EVAL_OUT, "data": "10 fixed public synthetic prompts",
                                         "pricing_tier": policy.tier_for(MODEL_ID)},
                      "approve_each_with": "sf approval approve --id <ID> --expected-version 0",
                      "approval_ids": [c["approval_id"] for c in cases]}, indent=1))


def cmd_eval_approve(a):
    """OWNER decision: approve the 10 pending eval approvals (caller-asserted local approval, as the sf CLI's flag)."""
    state = json.loads(Path(EVAL_STATE).read_text())
    print(f"You are approving 10 one-time model.remote calls: model={MODEL_ID}, 10 fixed public synthetic prompts, "
          f"max_input_tokens={EVAL_IN}, max_output_tokens={EVAL_OUT}, tier=free_declared, 1 call each.")
    if not a.confirm_approve:
        if input("Type APPROVE to approve all 10 exact approvals: ") != "APPROVE":
            live.die("aborted; nothing approved")
    for c in state["cases"]:
        service.decide_approval(live.DB, approval_id=c["approval_id"], decision="Approved", expected_version=0)
    print("approved 10 approvals (expire in 1 hour from creation)")


def cmd_eval_run(a):
    if not a.i_approve_ten_live_calls:
        live.die("pass --i-approve-ten-live-calls only after approving all 10 approvals yourself")
    key = os.environ.get("GEMINI_API_KEY", "").strip() or live.die("GEMINI_API_KEY is not set in this shell")
    state = json.loads(Path(EVAL_STATE).read_text())
    policy, version, adapter, digest, gate, cand = eval_parts(a, key)
    by_case = {c["case_id"]: c for c in state["cases"]}
    verifier = lambda r: (r.get("provider_id") == live.PROVIDER and r.get("model_id") == MODEL_ID
                          and r.get("qualification_digest") == BOOTSTRAP_DIGEST)

    def invoke(case):
        c = by_case[case.case_id]
        request = case_request(case, state["work_item_id"], c["attempt_id"])
        task = TaskRequirements(task_type="analysis", minimum_quality=0.5, context_tokens=2000,
                                data_classification="public", contains_source_code=False,
                                maximum_latency_ms=30_000, cost_cap_microusd=live.COST_CAP_MICROUSD)
        result = invoke_resource_aware_model(
            live.DB, host=live.host_resources(), task=task, candidates=[cand], context_request=request,
            provider_adapters={live.PROVIDER: QualifiedProviderBinding(adapter, digest)},
            qualification_verifier=verifier, adapter_qualification_verifier=gate,
            broker=ModelEgressBroker(), remote_approval_id=c["approval_id"], max_input_tokens=EVAL_IN, max_output_tokens=EVAL_OUT,
            pricing_policy=policy, pricing_model_versions={MODEL_ID: version})
        if result.get("decision") != "allow" or result.get("model_invoked") is not True:
            live.die(f"gateway refused {case.case_id}: {result.get('reason_code', 'unknown')}")
        return result["response"]

    evidence = me.run_evaluation(invoke, clock=time.monotonic, adapter_digest=digest, package_digest=sums_digest(),
                                 provider_id=live.PROVIDER, model_id=MODEL_ID, model_version=version,
                                 max_input_tokens=EVAL_IN, max_output_tokens=EVAL_OUT)
    write_private(EVIDENCE, json.dumps(evidence))
    print(json.dumps(evidence["aggregates"], indent=1), "\nevidence:", EVIDENCE)


def cmd_qual_sign(a):
    policy = live.load_policy(a.pricing_sha256)
    evidence = json.loads(EVIDENCE.read_text())
    me.verify_evidence(evidence)  # regrades and checks thresholds; raises if the model did not qualify
    record = me.build_router_record(evidence, pricing_policy=policy, max_context_tokens=32_000)
    # OWNER OVERRIDE: the owner extends the evaluated record to the task types / classes the full-flow run uses.
    record["supported_task_types"] = tuple(TASK_TYPES)
    record["eligible_classifications"] = tuple(CLASSES)
    issued, expires = times()
    manifest = build_model_qualification_manifest(
        adapter_digest=evidence["adapter_digest"], package_digest=sums_digest(), model_version=evidence["model_version"],
        claim=record, signer_id=live.OWNER_SIGNER, issued_at=issued, expires_at=expires)
    sig = owner_sign(model_qualification_signing_payload(manifest),
                     f"MODEL QUALIFICATION: {MODEL_ID} v={evidence['model_version']} pass_rate={evidence['aggregates']['pass_rate']}\n"
                     f" injection_failures={evidence['aggregates']['injection_failures']} tasks={TASK_TYPES} classes={CLASSES}\n"
                     f" adapter_digest={manifest['adapter_digest']} expires={expires}")
    write_private(live.MODEL_MANIFEST, json.dumps(finalize_model_qualification_manifest(manifest, signature=sig)))
    print("signed:", live.MODEL_MANIFEST)


def main():
    install_script_guards()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("adapter-sign", "eval-prepare", "eval-approve", "eval-run", "qual-sign"):
        s = sub.add_parser(name)
        s.add_argument("--pricing-sha256", required=True)
        if name in ("adapter-sign", "qual-sign"):
            s.add_argument("--confirm-sign", action="store_true", help="skip the typed SIGN prompt (your explicit confirmation)")
        if name == "eval-approve":
            s.add_argument("--confirm-approve", action="store_true", help="skip the typed APPROVE prompt (your explicit approval)")
        if name == "eval-run":
            s.add_argument("--i-approve-ten-live-calls", action="store_true")
    a = p.parse_args()
    CONFIRM["sign"] = bool(getattr(a, "confirm_sign", False))
    {"adapter-sign": cmd_adapter_sign, "eval-prepare": cmd_eval_prepare, "eval-approve": cmd_eval_approve, "eval-run": cmd_eval_run,
     "qual-sign": cmd_qual_sign}[a.cmd](a)


if __name__ == "__main__":
    main()
