"""Run the one-task Gemini -> Factory approval -> Coordinator demo flow.

This script is interactive by design. It requires separate human confirmations
for remote Gemini egress and unisolated demo execution. It never commits,
pushes, opens a PR, merges, or deploys.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import platform
import sys
import uuid

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from software_factory import service
from software_factory.artifacts import ArtifactStore
from software_factory.gemini_demo_runtime import (
    DEMO_PROJECT_ID,
    TARGET_RELATIVE,
)
from software_factory.gemini_dispatch import (
    request_demo_worker_approval,
    enqueue_approved_demo_dispatch,
    run_approved_demo_dispatch,
)
from software_factory.gemini_experiment import (
    DEMO_MODEL_ID,
    build_demo_context,
    invoke_approved_gemini_and_stage_patch,
    request_gemini_model_approval,
)
from software_factory.inference import HostResources
from software_factory.gemini_provider import GeminiDeveloperApiAdapter
from software_factory.models import ModelProviderDescriptor

DATA_ROOT = Path.home() / ".software-factory" / "gemini-demo"
DATABASE = DATA_ROOT / "factory.sqlite3"
ARTIFACT_ROOT = DATA_ROOT / "artifacts"
REPOSITORY_ID = "Ahmeddakhli/software-factory"
ORCHESTRATOR_ID = "gemini-orchestrator"
DEFAULT_TASK = "Trim surrounding whitespace from the name before returning the greeting."
EXPECTED_ORIGINAL_SHA256 = "39b1508d5837c7428d1e93b70bc05e82db69dc1ebe031271bff4f8722b8688a0"


def _host_resources() -> HostResources:
    try:
        ram_mb = int(
            os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_AVPHYS_PAGES") / (1024 * 1024)
        )
    except (AttributeError, KeyError, ValueError, OSError):
        ram_mb = 2048
    fingerprint = hashlib.sha256(
        f"{platform.node()}|{platform.machine()}|{os.cpu_count()}".encode("utf-8")
    ).hexdigest()
    return HostResources(
        host_fingerprint=fingerprint,
        cpu_cores=max(1, os.cpu_count() or 1),
        available_ram_mb=max(1, ram_mb),
        available_vram_mb=0,
        accelerator="cpu",
    )


def _confirm(expected: str, prompt: str) -> bool:
    print(prompt)
    try:
        answer = input(f"Type exactly: {expected}\n> ").strip()
    except EOFError:
        return False
    return answer == expected


def _get_or_register_demo_project() -> None:
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    service.initialize(DATABASE)
    try:
        project = service.get_project(DATABASE, project_id=DEMO_PROJECT_ID)
    except ValueError:
        service.register_project(
            DATABASE,
            project_id=DEMO_PROJECT_ID,
            name="Gemini Toy Demo",
            repository=REPOSITORY_ID,
        )
        return
    if project["repository"] != REPOSITORY_ID:
        raise RuntimeError("gemini-demo is registered to an unexpected repository")


def _new_ready_work_item() -> dict:
    item = service.create_work_item(
        DATABASE,
        project_id=DEMO_PROJECT_ID,
        title="Trim whitespace in the Gemini demo greeting",
        description=(
            "Update only the demo greet(name) function so surrounding whitespace "
            "is trimmed before the existing greeting format is returned."
        ),
        acceptance_criteria=[
            "greet trims leading and trailing whitespace from name",
            "greet preserves the existing Hello, name! output format",
        ],
    )
    for version, status in enumerate(("Clarifying", "Specified", "Planned", "Ready")):
        transition = service.transition_work_item(
            DATABASE,
            work_item_id=item["work_item_id"],
            target_status=status,
            expected_version=version,
        )
        # transition_work_item returns only transition metadata. Preserve the
        # original WorkItem fields required by Context Builder and advance the
        # version/status from the persisted transition result.
        item["status"] = transition["status"]
        item["version"] = transition["version"]
        item["updated_at"] = transition["updated_at"]
    return item


def _provider() -> ModelProviderDescriptor:
    terms = os.environ.get("GEMINI_TERMS_VERSION", "").strip()
    accepted = os.environ.get("GEMINI_ACCEPTED_TERMS_VERSION", "").strip()
    if not terms or not accepted or terms != accepted:
        raise RuntimeError(
            "Set GEMINI_TERMS_VERSION and GEMINI_ACCEPTED_TERMS_VERSION to the "
            "same current terms version only after reviewing and accepting the provider terms."
        )
    return ModelProviderDescriptor(
        provider_id="google-gemini",
        is_local=False,
        available=True,
        terms_version=terms,
        accepted_terms_version=accepted,
        eligible_classifications=("internal",),
        supports_source_code=True,
    )


def run_experiment(args: argparse.Namespace) -> int:
    if not args.enable_unisolated_demo:
        raise RuntimeError(
            "Refusing to start: pass --enable-unisolated-demo to acknowledge that "
            "the fixed demo pytest process runs as the current Codespace user."
        )
    if not os.environ.get("GEMINI_API_KEY"):
        raise RuntimeError("GEMINI_API_KEY is not configured in this Codespace.")
    if args.cost_cap_microusd < 1 or args.estimated_cost_microusd < 0:
        raise RuntimeError("cost cap must be non-zero and estimate must be non-negative.")
    if args.estimated_cost_microusd > args.cost_cap_microusd:
        raise RuntimeError("estimated cost exceeds the supplied cost cap.")

    provider = _provider()
    target = ROOT / TARGET_RELATIVE
    if target.is_symlink() or not target.is_file():
        raise RuntimeError("The fixed demo target is missing or is a symbolic link.")
    source_bytes = target.read_bytes()
    if hashlib.sha256(source_bytes).hexdigest() != EXPECTED_ORIGINAL_SHA256:
        raise RuntimeError(
            "The demo target is not at the reviewed original baseline. "
            "Restore examples/gemini_worker_demo/src/demo_app.py before this experiment."
        )
    source = source_bytes.decode("utf-8")
    store = ArtifactStore(ARTIFACT_ROOT)
    _get_or_register_demo_project()
    work_item = _new_ready_work_item()
    context = build_demo_context(work_item, source_content=source)
    attempt_id = str(uuid.uuid4())

    model_approval = request_gemini_model_approval(
        str(DATABASE),
        context_result=context,
        provider=provider,
        attempt_id=attempt_id,
        worker_id=ORCHESTRATOR_ID,
        estimated_cost_microusd=args.estimated_cost_microusd,
        cost_cap_microusd=args.cost_cap_microusd,
    )
    print("\nMODEL EGRESS APPROVAL")
    print(f"WorkItem: {work_item['work_item_id']}")
    print(f"Provider/model: google-gemini / {DEMO_MODEL_ID}")
    print(f"Terms version: {provider.terms_version}")
    print("Data classification: internal; source code: yes")
    print(f"Context SHA-256: {context['context_digest']}")
    print(f"Estimated cost: {args.estimated_cost_microusd} micro-USD")
    print(f"Local preflight cap: {args.cost_cap_microusd} micro-USD")
    print("Important: this is a local preflight estimate, not a provider-enforced billing cap.")
    if not _confirm(
        "APPROVE MODEL EGRESS",
        "This consumes one model.remote approval and sends the toy source to Google's Gemini API.",
    ):
        service.decide_approval(
            DATABASE,
            approval_id=model_approval["approval_id"],
            decision="Denied",
            expected_version=0,
        )
        print("Model egress denied; no Gemini request was sent.")
        return 2
    service.decide_approval(
        DATABASE,
        approval_id=model_approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )

    adapter = GeminiDeveloperApiAdapter(provider, model=DEMO_MODEL_ID)
    model_result = invoke_approved_gemini_and_stage_patch(
        str(DATABASE),
        context_result=context,
        provider=provider,
        adapter=adapter,
        artifact_store=store,
        host=_host_resources(),
        task=DEFAULT_TASK,
        attempt_id=attempt_id,
        worker_id=ORCHESTRATOR_ID,
        approval_id=model_approval["approval_id"],
        estimated_cost_microusd=args.estimated_cost_microusd,
        cost_cap_microusd=args.cost_cap_microusd,
    )

    patch = json.loads(store.get_bytes(model_result["patch"]["artifact_digest"]).decode("utf-8"))
    diff = difflib.unified_diff(
        source.splitlines(keepends=True),
        patch["replacement_utf8"].splitlines(keepends=True),
        fromfile="demo_app.py (before)",
        tofile="demo_app.py (proposed)",
    )
    print("\nPROPOSED PATCH (not applied yet)")
    print("".join(diff))
    print(f"Patch artifact SHA-256: {model_result['patch']['artifact_digest']}")
    print(f"Original SHA-256: {model_result['patch']['original_sha256']}")
    print(f"Replacement SHA-256: {model_result['patch']['replacement_sha256']}")
    print(f"Gemini usage metadata: {model_result['model']['usage']}")

    if not _confirm(
        "APPROVE DEMO EXECUTION",
        "The patch passed the strict greet-only AST allowlist. The fixed pytest process is still unisolated.",
    ):
        print("Patch remains staged for review; no Worker dispatch was created.")
        print(f"WorkItem: {work_item['work_item_id']}")
        print(f"Patch artifact: {model_result['patch']['artifact_digest']}")
        return 0

    worker_approval = request_demo_worker_approval(
        DATABASE,
        work_item=work_item,
        patch_artifact_digest=model_result["patch"]["artifact_digest"],
        artifact_store=store,
    )
    print("\nWORKER DISPATCH POLICY")
    print("Filesystem write: exactly the demo source file")
    print("Process: exactly the fixed demo pytest command")
    print("Network: deny | Model: none | Git: none | Deployment: none")
    if not _confirm(
        "APPROVE WORKER DISPATCH",
        "This consumes one worker.execute approval and applies the staged patch in the unisolated demo runtime.",
    ):
        service.decide_approval(
            DATABASE,
            approval_id=worker_approval["approval"]["approval_id"],
            decision="Denied",
            expected_version=0,
        )
        print("Worker execution denied; the patch remains staged.")
        return 2
    service.decide_approval(
        DATABASE,
        approval_id=worker_approval["approval"]["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    attempt = enqueue_approved_demo_dispatch(
        DATABASE,
        dispatch_contract=worker_approval["dispatch_contract"],
    )
    result = run_approved_demo_dispatch(
        DATABASE,
        artifact_store=store,
        work_item_id=work_item["work_item_id"],
        demo_mode_enabled=True,
    )
    print("\nFACTORY RESULT")
    print(f"Dispatch attempt: {attempt['attempt_id']}")
    print(f"Runtime: {result.get('runtime')}")
    print(f"Attempt status: {result.get('status')}")
    print(f"WorkItem status: {result.get('work_item_final_status')}")
    print(f"Fencing token: {result.get('fencing_token')}")
    execution = result.get("execution", {})
    print(execution.get("stdout", ""), end="")
    if execution.get("stderr"):
        print(execution["stderr"], file=sys.stderr)
    print("No commit, push, PR, merge, or deployment was performed.")
    return 0 if result.get("status") == "Succeeded" else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run one manually approved Gemini -> Factory -> demo Coordinator experiment."
    )
    parser.add_argument(
        "--estimated-cost-microusd",
        type=int,
        required=True,
        help="Your conservative preflight cost estimate in micro-USD.",
    )
    parser.add_argument(
        "--cost-cap-microusd",
        type=int,
        required=True,
        help="Explicit local preflight ceiling in micro-USD (not a provider billing cap).",
    )
    parser.add_argument(
        "--enable-unisolated-demo",
        action="store_true",
        help="Acknowledge that the fixed demo pytest process is not OS-sandboxed.",
    )
    args = parser.parse_args()
    try:
        return run_experiment(args)
    except (RuntimeError, ValueError) as error:
        print(f"Gemini Factory experiment stopped: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
