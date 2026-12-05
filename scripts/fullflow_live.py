#!/usr/bin/env python3
"""LIVE runner for the experimental full-flow profile (one real Gemini call). NOT part of the sf CLI.

  fullflow_live.py pricing  ...   write the owner-declared pricing file and print its sha256 (no network)
  fullflow_live.py prepare  ...   real DB: idea -> spec -> plan; creates PENDING approvals; prints exact scope (no network)
  fullflow_live.py run      ...   after the OWNER approved both approvals: the single gated model call + sandboxed tests

Fails closed at every missing input: pinned reviewer, reviewer-signed adapter + model-qualification manifests,
pricing sha, terms decision, signed local-5 proof, both approvals. The API key is read from GEMINI_API_KEY only.
Nothing here signs or approves anything.
"""
import argparse, hashlib, json, os, sys
from datetime import datetime, timezone
from pathlib import Path

from software_factory import experimental_full_flow as ff
from software_factory import service
from software_factory.coordinator import Coordinator
from software_factory.gemini_text_adapter import GeminiTextModelAdapter
from software_factory.inference import HostResources, ModelCandidate, TaskRequirements
from software_factory.local_sandbox import LocalSandboxQualificationGate
from software_factory.model_invocation import QualifiedProviderBinding, compute_adapter_source_digest
from software_factory.model_qualification_attestation import ModelQualificationAttestationGate
from software_factory.models import ModelEgressBroker, ModelProviderDescriptor
from software_factory.pricing_policy import PricingPolicy
from software_factory.provider_adapter_attestation import ProviderAdapterAttestationGate
from software_factory.review_package import ReviewPackageSpec
from software_factory.runtime import LocalSandboxRuntime
from software_factory.secret_redaction import install_script_guards, redact

REPO = Path(__file__).resolve().parent.parent
HOME = Path.home() / ".software-factory"
PRICING = HOME / "pricing" / "gemini-pricing.json"
PINS = HOME / "trust" / "pins" / "reviewers.json"
TRUST = HOME / "trust" / "attestors.json"
ADAPTER_MANIFEST = HOME / "review" / "provider-adapter.json"
MODEL_MANIFEST = HOME / "review" / "model-qualification.json"
TERMS = HOME / "terms-decision.json"
REPORT = HOME / "proofs" / "local-5" / "report.json"
DB = HOME / "fullflow" / "factory.sqlite3"
STATE = HOME / "fullflow" / "state.json"
SUMS = "docs/implementation/gemini-review/SHA256SUMS"
ADAPTER_SRC = "src/software_factory/gemini_text_adapter.py"
OWNER_SIGNER = "owner-approval"
PROVIDER = "google-gemini"
MAX_IN, MAX_OUT = 1_000_000, 65_536  # owner-approved caps (still mandatory and enforced)
COST_CAP_MICROUSD = 1  # tripwire: a free-declared policy must price the worst case at 0


def die(message):
    print("REFUSED:", redact(message))
    sys.exit(2)


def private_dir(path):
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def package_spec():
    lines = [l.split("  ", 1)[1] for l in (REPO / SUMS).read_text().splitlines() if l.strip()]
    return ReviewPackageSpec(root=REPO, sums_path=SUMS, required_paths=frozenset(lines), adapter_path=ADAPTER_SRC,
                             scope_dirs=("src/software_factory",), require_running_tree=True)


def load_json(path, what):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        die(f"{what} missing or unreadable: {path}")


def terms():
    t = load_json(TERMS, "terms decision")
    for key in ("terms_version", "decided_by", "decided_at"):
        if not isinstance(t.get(key), str) or not t[key].strip():
            die(f"terms decision needs a non-empty {key}")
    return t


def load_policy(sha):
    return PricingPolicy.load(PRICING, expected_sha256=sha)


def cmd_pricing(a):
    private_dir(PRICING.parent)
    doc = {"schema_version": 1, "policy_version": a.policy_version, "provider_id": PROVIDER, "currency": "USD",
           "source": {"url": a.source_url, "retrieved_at": datetime.now(timezone.utc).isoformat(),
                      "document_sha256": a.document_sha256},
           "models": {a.model_id: {"tier": "free_declared", "model_version": a.model_version,
                                   "input_microusd_per_million_tokens": 0, "output_microusd_per_million_tokens": 0,
                                   "declaration": {"declared_by": a.declared_by, "declared_at": datetime.now(timezone.utc).date().isoformat(),
                                                   "statement": a.statement}}}}
    raw = json.dumps(doc, indent=1, sort_keys=True).encode()
    if PRICING.exists():
        die("pricing file already exists; remove it deliberately to replace it")
    fd = os.open(PRICING, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)
    sha = hashlib.sha256(raw).hexdigest()
    load_policy(sha)  # must validate under the real loader
    print("pricing written:", PRICING, "\nPIN THIS sha256 (pass as --pricing-sha256):", sha)


def build_runtime_parts(a, *, with_key):
    """Everything both prepare and run need, derived only from the reviewer-signed manifests."""
    t = terms()
    policy = load_policy(a.pricing_sha256)
    manifest = load_json(MODEL_MANIFEST, "model-qualification manifest")
    claim = manifest.get("claim") or die("model-qualification manifest has no claim")
    model_id, model_version = claim["model_id"], manifest.get("model_version")
    if claim["provider_id"] != PROVIDER or policy.tier_for(model_id) != "free_declared":
        die("claim provider/model does not match the declared-free pricing entry")
    descriptor = ModelProviderDescriptor(
        provider_id=PROVIDER, is_local=False, available=True, terms_version=t["terms_version"],
        accepted_terms_version=t["terms_version"], eligible_classifications=tuple(claim["eligible_classifications"]),
        supports_source_code=claim["supports_source_code"])
    key = os.environ.get("GEMINI_API_KEY", "").strip() if with_key else "unused-in-prepare"
    if not key:
        die("GEMINI_API_KEY is not set in this shell")
    adapter = GeminiTextModelAdapter(descriptor=descriptor, model_id=model_id, api_key=key, model_version=model_version)
    digest = compute_adapter_source_digest(adapter)
    package = package_spec()
    if a.owner_self_review:  # OWNER OVERRIDE: not independent review; labelled in every run output
        own = dict(independent_signers={}, owner_signer_ids={OWNER_SIGNER}, allow_owner_self_review=True,
                   trust_store_path=TRUST, package=package)
        adapter_gate = ProviderAdapterAttestationGate(manifest_path=ADAPTER_MANIFEST, **own)
        model_gate = ModelQualificationAttestationGate(adapter_digest=digest, model_version=model_version,
                                                       manifest_path=MODEL_MANIFEST, **own)
    else:
        adapter_gate = ProviderAdapterAttestationGate.from_pinned_file(
            PINS, manifest_path=ADAPTER_MANIFEST, trust_store_path=TRUST, package=package)
        model_gate = ModelQualificationAttestationGate.from_pinned_file(
            PINS, adapter_digest=digest, model_version=model_version, manifest_path=MODEL_MANIFEST,
            trust_store_path=TRUST, package=package)
    candidate = ModelCandidate(
        model_id=model_id, provider=descriptor, qualification_digest=claim["qualification_digest"],
        host_fingerprint=claim["host_fingerprint"], supported_task_types=tuple(claim["supported_task_types"]),
        quality_score=claim["quality_score"], max_context_tokens=claim["max_context_tokens"],
        min_cpu_cores=claim["min_cpu_cores"], min_ram_mb=claim["min_ram_mb"], min_vram_mb=claim["min_vram_mb"],
        required_accelerator=claim["required_accelerator"], estimated_latency_ms=claim["estimated_latency_ms"],
        eligible_classifications=tuple(claim["eligible_classifications"]),
        supports_source_code=claim["supports_source_code"], estimated_cost_microusd=claim["estimated_cost_microusd"])
    return dict(descriptor=descriptor, adapter=adapter, digest=digest, adapter_gate=adapter_gate, model_gate=model_gate,
                candidate=candidate, policy=policy, model_version=model_version)


def host_resources():
    ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_AVPHYS_PAGES") // (1024 * 1024)
    return HostResources(host_fingerprint=hashlib.sha256(b"fullflow-live-host").hexdigest(),
                         cpu_cores=os.cpu_count() or 1, available_ram_mb=max(1, ram), available_vram_mb=0,
                         accelerator="cpu")


def generator_for(state, parts, task, approval_id):
    c = parts["candidate"]
    requirements = TaskRequirements(
        task_type=c.supported_task_types[0], minimum_quality=0.5, context_tokens=2000,
        data_classification=c.eligible_classifications[0], contains_source_code=False,
        maximum_latency_ms=max(c.estimated_latency_ms, 1), cost_cap_microusd=COST_CAP_MICROUSD)
    gateway = dict(
        host=host_resources(), task=requirements, candidates=[c],
        provider_adapters={PROVIDER: QualifiedProviderBinding(parts["adapter"], parts["digest"])},
        qualification_verifier=parts["model_gate"], adapter_qualification_verifier=parts["adapter_gate"],
        broker=ModelEgressBroker(), remote_approval_id=approval_id, max_input_tokens=MAX_IN, max_output_tokens=MAX_OUT,
        pricing_policy=parts["policy"], pricing_model_versions={c.model_id: parts["model_version"]})
    item = service_item(state)
    return ff.GatewayGenerator(DB, work_item=item, gateway_kwargs=gateway, cost_cap_microusd=COST_CAP_MICROUSD,
                               estimated_cost_microusd=c.estimated_cost_microusd, task=task)


def service_item(state):
    return state["work_item"]


def task_from(state):
    return ff.SLUGIFY if state["task"]["name"] == "slugify" else ff.generic_task(state["task"]["idea"])


def model_scope(state, parts, context_digest):
    c, p = parts["candidate"], parts["policy"]
    worst = p.worst_case_microusd(provider_id=PROVIDER, model_id=c.model_id, model_version=parts["model_version"], policy_version=p.policy_version, max_input_tokens=MAX_IN, max_output_tokens=MAX_OUT)
    return {"project_id": ff.PROJECT_ID, "work_item_id": state["work_item"]["work_item_id"],
            "attempt_id": state["attempt_id"], "worker_id": ff.WORKER_ID, "provider_id": PROVIDER,
            "terms_version": parts["descriptor"].terms_version,
            "data_classification": c.eligible_classifications[0], "contains_source_code": "false",
            "cost_cap_microusd": str(COST_CAP_MICROUSD), "estimated_cost_microusd": str(c.estimated_cost_microusd),
            "model_id": c.model_id, "max_input_tokens": str(MAX_IN), "max_output_tokens": str(MAX_OUT),
            "pricing_policy_version": p.policy_version, "pricing_policy_sha256": p.sha256,
            "worst_case_cost_microusd": str(worst), "pricing_tier": p.tier_for(c.model_id)}


def cmd_prepare(a):
    private_dir(DB.parent)
    parts = build_runtime_parts(a, with_key=False)
    task = ff.SLUGIFY if a.idea is None else ff.generic_task(a.idea)
    prepared = ff.prepare_full_flow(DB, task)
    worker_approval = ff.request_worker_approval(DB, prepared)
    state = {"work_item": prepared["work_item"], "work_item_version": prepared["work_item_version"],
             "dispatch_id": prepared["dispatch_id"], "attempt_id": prepared["attempt_id"],
             "plan_id": prepared["plan_id"], "delegation_id": prepared["delegation_id"], "task_digest": prepared["task_digest"], "policy_digest": prepared["policy_digest"],
             "task": {"name": task.name, "idea": task.idea}, "worker_approval_id": worker_approval["approval_id"]}
    digest = generator_for(state, parts, task, "pending").build_request(
        {"project_id": ff.PROJECT_ID, "work_item_id": state["work_item"]["work_item_id"],
         "attempt_id": state["attempt_id"], "worker_id": ff.WORKER_ID})["context_digest"]
    scope = model_scope(state, parts, digest)
    model_approval = service.request_approval(
        DB, work_item_id=state["work_item"]["work_item_id"], action="model.remote", subject_digest=digest,
        scope=scope, ttl_seconds=3600)
    state["model_approval_id"] = model_approval["approval_id"]
    STATE.write_text(json.dumps(state))
    os.chmod(STATE, 0o600)
    print(json.dumps({"EXACT_LIVE_RUN": {"review_assurance": parts["adapter_gate"].assurance, "model_id": scope["model_id"], "model_version": parts["model_version"],
                                         "calls": 1, "max_input_tokens": MAX_IN, "max_output_tokens": MAX_OUT,
                                         "pricing_tier": scope["pricing_tier"], "task": task.name,
                                         "data_leaving_machine": "idea text + fixed instructions only (no source, no files)"},
                      "approvals_to_decide_as_owner": {"worker.execute": worker_approval["approval_id"],
                                                       "model.remote": model_approval["approval_id"]}}, indent=1))
    print("Decide each with: sf approval approve --id <ID> --expected-version 0 (interactive confirmation)")


def cmd_run(a):
    if not a.i_approve_one_live_call:
        die("pass --i-approve-one-live-call only after deciding both approvals yourself")
    state = load_json(STATE, "prepared state")
    parts = build_runtime_parts(a, with_key=True)
    task = task_from(state)
    os.environ[ff.ENV_OPT_IN] = "1"
    prepared = {"work_item": state["work_item"], "work_item_version": state["work_item_version"],
                "dispatch_id": state["dispatch_id"], "attempt_id": state["attempt_id"],
                "plan_id": state["plan_id"], "delegation_id": state["delegation_id"], "task_digest": state["task_digest"], "policy_digest": state["policy_digest"], "task": task}
    contract = ff.build_dispatch_contract(DB, prepared, approval_id=state["worker_approval_id"])
    # consumes the owner-approved worker.execute approval, then binds the attempt to its delegation
    ff.enqueue_attempt(DB, contract, plan_id=state["plan_id"], delegation_id=state["delegation_id"])
    sandbox = LocalSandboxRuntime(qualification_gate=LocalSandboxQualificationGate(REPORT, TRUST),
                                  workspace_root=HOME / "fullflow" / "ws")
    runtime = ff.FullFlowRuntime(database_path=DB, sandbox=sandbox, enabled=True, task=task,
                                 generate=generator_for(state, parts, task, state["model_approval_id"]))
    result = Coordinator(DB, runtime).run_next(worker_id=ff.WORKER_ID)
    print(json.dumps({"review_assurance": parts["adapter_gate"].assurance, "attempt_status": result["status"], "evidence": runtime.reports[0] if runtime.reports else None},
                     indent=1, default=str))


def main():
    install_script_guards()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("pricing")
    for flag in ("--model-id", "--model-version", "--declared-by", "--statement", "--source-url", "--document-sha256"):
        s.add_argument(flag, required=True)
    s.add_argument("--policy-version", default="gemini-free-declared-1")
    for name in ("prepare", "run"):
        s = sub.add_parser(name)
        s.add_argument("--pricing-sha256", required=True)
        s.add_argument("--owner-self-review", action="store_true",
                       help="owner override: the owner key may sign the manifests (NOT independent review)")
        if name == "prepare":
            s.add_argument("--idea", default=None, help="plain-text idea; omit for the built-in slugify demo")
        else:
            s.add_argument("--i-approve-one-live-call", action="store_true")
    a = p.parse_args()
    {"pricing": cmd_pricing, "prepare": cmd_prepare, "run": cmd_run}[a.cmd](a)


if __name__ == "__main__":
    main()
