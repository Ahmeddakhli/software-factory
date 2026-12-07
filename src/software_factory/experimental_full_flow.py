"""Isolated, opt-in experimental profile: idea -> spec -> plan -> attempt -> Coordinator -> Worker ->
approved Gemini call -> generated code -> tests in the signed local sandbox -> evidence.

Nothing here is on by default and nothing is exposed through the CLI. It never replaces a security
check: the model call goes only through ``invoke_resource_aware_model`` (exact approval, caps, pricing,
qualification), generated code runs only in ``LocalSandboxRuntime`` (network denied, env cleared, only the
disposable workspace writable), tests are authored by the Factory (not the model), and there is exactly
one model call per runtime instance with no retry.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from software_factory import dispatch_store, service
from software_factory.context import build_context
from software_factory.lease_validation import assert_active_dispatch_lease
from software_factory.model_invocation import invoke_resource_aware_model
from software_factory.runtime import ExecutionResult, LocalSandboxRuntime, RuntimeNotQualified
from software_factory.secret_redaction import redact as _redact
from software_factory.sdd_contracts import validate_specification
from software_factory.workforce import ExecutorCandidate, plan_workforce
from software_factory.workforce_dispatch import prepare_dispatch_contract
from software_factory.workforce_lifecycle import bind_dispatch_attempt, verify_dispatch_binding
from software_factory.workforce_persistence import get_workforce_plan, persist_workforce_plan

PROFILE = "experimental-full-flow"
ENV_OPT_IN = "SF_EXPERIMENTAL_FULL_FLOW"
PROJECT_ID = "fullflow-demo"
WORKER_ID = "fullflow-worker"
WORKER_QUALIFICATION_DIGEST = hashlib.sha256(b"fullflow-worker-v1").hexdigest()
WORKER_CANDIDATE = ExecutorCandidate(WORKER_ID, "worker", ("qa_engineer",), ("verification",),
                                     WORKER_QUALIFICATION_DIGEST)
TARGET_FILE = "slugify.py"
TESTS_FILE = "test_slugify.py"
ARGV = ["/usr/bin/python3", "-m", "unittest", "-v", "test_slugify"]
IDEA = "Provide a pure Python function slugify(text) that turns text into a lowercase URL slug."
MAX_FILES = 1
MAX_FILE_BYTES = 16 * 1024
MAX_MODEL_CALLS = 1

TESTS_SOURCE = '''import unittest
from slugify import slugify


class SlugifyTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(slugify("Hello, World!"), "hello-world")

    def test_collapses_and_trims_separators(self):
        self.assertEqual(slugify("  a   b  "), "a-b")
        self.assertEqual(slugify("--A__b--"), "a-b")

    def test_empty_and_symbols_only(self):
        self.assertEqual(slugify(""), "")
        self.assertEqual(slugify("!!!"), "")

    def test_digits_kept(self):
        self.assertEqual(slugify("Version 2 Release"), "version-2-release")

    def test_rejects_non_strings(self):
        for bad in (None, 5, b"x", ["a"]):
            with self.assertRaises(TypeError):
                slugify(bad)


if __name__ == "__main__":
    unittest.main()
'''

TASK_INSTRUCTIONS = (
    "Write the Python module slugify.py defining slugify(text). Lowercase ASCII letters and digits only; "
    "runs of any other characters become a single '-'; no leading or trailing '-'; non-str input raises "
    "TypeError. Reply with ONLY a JSON object {\"files\": {\"slugify.py\": \"<complete source>\"}}. "
    "No markdown, no other files, no imports beyond the standard library."
)


@dataclass(frozen=True)
class TaskSpec:
    """One idea the profile can produce. ``tests_source`` is Factory-authored; when None the model also writes
    the tests, which is a lower-assurance mode that the evidence report states explicitly."""

    name: str
    idea: str
    files: tuple[str, ...]
    tests_file: str
    tests_source: str | None
    argv: tuple[str, ...]
    instructions: str

    @property
    def tests_authored_by(self) -> str:
        return "factory" if self.tests_source is not None else "model (lower assurance)"


SLUGIFY = TaskSpec("slugify", IDEA, (TARGET_FILE,), TESTS_FILE, TESTS_SOURCE, tuple(ARGV), TASK_INSTRUCTIONS)


def generic_task(idea: str) -> TaskSpec:
    """Any short plain-text idea; the model writes solution.py AND test_solution.py (unittest, stdlib only)."""
    if not isinstance(idea, str) or not 10 <= len(idea.strip()) <= 1000 or "\x00" in idea:
        raise FullFlowError("idea must be 10-1000 characters of text")
    text = idea.strip()
    return TaskSpec(
        "generic", text, ("solution.py", "test_solution.py"), "test_solution.py", None,
        ("/usr/bin/python3", "-m", "unittest", "-v", "test_solution"),
        "Implement the idea as the Python module solution.py and write unittest tests in test_solution.py "
        "(import from solution). Standard library only; no file, network or process access. Reply with ONLY "
        "a JSON object {\"files\": {\"solution.py\": \"<source>\", \"test_solution.py\": \"<source>\"}}. "
        "No markdown.")


class FullFlowError(RuntimeError):
    """Raised for any refusal or failed boundary in the experimental profile."""


def redact(text: str) -> str:
    return _redact(text)  # central, format-independent redaction (exact env values, known shapes, assignments)


def full_flow_status() -> dict[str, Any]:
    return {
        "profile": PROFILE,
        "default": "disabled",
        "enabled_requires": ["explicit constructor flag", f"environment {ENV_OPT_IN}=1", "signed local sandbox proof"],
        "exposed_through_cli": False,
        "model_calls_per_runtime": MAX_MODEL_CALLS,
        "automatic_retry": False,
        "generated_code_runs_in": "local-sandbox (network denied, env cleared)",
        "tests_authored_by": "factory",
    }


def parse_generated_files(content: str, task: TaskSpec = SLUGIFY) -> dict[str, str]:
    """Strictly parse the model reply into exactly the task's allowed file set."""
    if not isinstance(content, str) or not content.strip() or len(content.encode("utf-8")) > 64 * 1024:
        raise FullFlowError("model reply is empty or too large")
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
    try:
        value = json.loads(body)
    except ValueError as error:
        raise FullFlowError("model reply is not valid JSON") from error
    files = value.get("files") if isinstance(value, dict) and set(value) == {"files"} else None
    if not isinstance(files, dict) or set(files) != set(task.files):
        raise FullFlowError("model reply must contain exactly the allowed files")
    for name, source in files.items():
        if not isinstance(source, str) or not source.strip() or "\x00" in source:
            raise FullFlowError("generated file content is invalid")
        if len(source.encode("utf-8")) > MAX_FILE_BYTES:
            raise FullFlowError("generated file exceeds the size limit")
        try:
            compile(source, name, "exec")  # syntax check only; never executed on the host
        except (SyntaxError, ValueError) as error:
            raise FullFlowError("generated file is not valid Python") from error
    return dict(files)


# ---- pipeline: idea -> WorkItem -> specification -> plan -> approval request -> attempt ----
def prepare_full_flow(database_path: str | Path, task: TaskSpec = SLUGIFY) -> dict[str, Any]:
    """Real intake, validated specification, persisted plan. Creates no approval and no attempt."""
    service.initialize(database_path)
    try:
        service.register_project(database_path, project_id=PROJECT_ID, name="Full-flow synthetic demo",
                                 repository="local/fullflow-demo")
    except ValueError:
        pass  # already registered
    item = service.create_work_item(
        database_path, project_id=PROJECT_ID, title=f"Idea: {task.name}"[:120], description=task.idea,
        acceptance_criteria=(["Hello, World! becomes hello-world", "Non-string input raises TypeError"]
                             if task.name == "slugify" else ["The generated tests pass in the sandbox"]))
    specification = validate_specification({
        "schema_version": 1, "artifact_type": "specification", "artifact_id": f"spec-{item['work_item_id'][:8]}",
        "project_id": PROJECT_ID, "work_item_id": item["work_item_id"], "title": f"Idea: {task.name}"[:120],
        "problem_statement": task.idea, "goals": ["A small, pure, tested Python module"], "non_goals": ["I/O or network"],
        "requirements": [{"id": "REQ-001", "statement": task.idea[:900],
                          "kind": "functional", "priority": "P0"}],
        "acceptance_criteria": [{"id": "AC-001", "requirement_ids": ["REQ-001"], "given": "the generated module and its unit tests",
                                 "when": "the tests run in the sandbox", "then": "all tests pass",
                                 "verification_method": "unit test"}],
        "success_criteria": [{"id": "SC-001", "metric": "unit tests", "target": "all pass", "measurement": "unittest"}],
        "assumptions": [], "dependencies": [], "unresolved_questions": [],
    })
    # "test" is the only task type whose single delegation has no prerequisites, so it is the only one a lifecycle
    # binding can accept without a trusted completion of an earlier task (that gate is deliberately not weakened).
    plan = plan_workforce(item, task_type="test", risk="low", candidates=[WORKER_CANDIDATE],
                          qualification_verifier=_verify_worker_claim)
    for version, target in enumerate(["Clarifying", "Specified", "Planned", "Ready"]):
        service.transition_work_item(database_path, work_item_id=item["work_item_id"], target_status=target,
                                     expected_version=version)
    # Persist at the FINAL WorkItem version so the plan, the contract and the binding all name the same version.
    persisted = persist_workforce_plan(database_path, plan, expected_work_item_version=4,
                                       qualification_verifier=_verify_worker_claim)
    delegation = _worker_delegation(get_workforce_plan(database_path, plan_id=persisted["plan_id"]))
    return {"work_item": item, "work_item_version": 4, "specification": specification, "plan": persisted,
            "plan_id": persisted["plan_id"], "delegation_id": delegation["delegation_id"],
            "dispatch_id": str(uuid.uuid4()), "attempt_id": str(uuid.uuid4()),
            # canonical digest of the persisted delegation task contract; NOT derived from the idea text
            "task_digest": delegation["task_digest"], "task": task,
            "policy_digest": hashlib.sha256(b"fullflow-policy-v1").hexdigest()}


def _verify_worker_claim(claim: dict[str, Any]) -> bool:
    return (claim.get("executor_id") == WORKER_ID and claim.get("executor_kind") == "worker"
            and claim.get("role_id") == "qa_engineer" and claim.get("project_id") == PROJECT_ID
            and claim.get("qualification_digest") == WORKER_QUALIFICATION_DIGEST)


def _worker_delegation(plan_record: dict[str, Any]) -> dict[str, Any]:
    found = [d for d in plan_record["delegations"] if d["executor_id"] == WORKER_ID and d["executor_kind"] == "worker"]
    if len(found) != 1 or found[0]["status"] != "Prepared":
        raise FullFlowError("the persisted plan must hold exactly one Prepared full-flow Worker delegation")
    return found[0]


def request_worker_approval(database_path: str | Path, prepared: dict[str, Any]) -> dict[str, Any]:
    """Creates a PENDING worker.execute approval. Only the owner can approve it."""
    return service.request_approval(
        database_path, work_item_id=prepared["work_item"]["work_item_id"], action="worker.execute",
        subject_digest=prepared["task_digest"],
        scope={"project_id": PROJECT_ID, "work_item_id": prepared["work_item"]["work_item_id"],
               "dispatch_id": prepared["dispatch_id"], "attempt_id": prepared["attempt_id"],
               "policy_digest": prepared["policy_digest"]})


def build_dispatch_contract(database_path: str | Path, prepared: dict[str, Any], *, approval_id: str) -> dict[str, Any]:
    """Contract derived from the PERSISTED delegation (role, worker, task digest), never from the idea text."""
    now = datetime.now(timezone.utc)
    plan_record = get_workforce_plan(database_path, plan_id=prepared["plan_id"])
    delegation = next((d for d in plan_record["delegations"] if d["delegation_id"] == prepared["delegation_id"]), None)
    if delegation is None or delegation["task_digest"] != prepared["task_digest"]:
        raise FullFlowError("prepared state does not match the persisted delegation")
    return prepare_dispatch_contract(
        plan_record, delegation, worker_id=WORKER_ID, dispatch_id=prepared["dispatch_id"],
        attempt_id=prepared["attempt_id"], policy_digest=prepared["policy_digest"], approval_ids=[approval_id],
        created_at=now.isoformat(), expires_at=(now + timedelta(minutes=10)).isoformat(),
        capabilities=_capabilities(prepared), limits={"wall_seconds": 30, "cpu_seconds": 20, "memory_mb": 512,
                                                      "max_output_bytes": 64 * 1024})


def _capabilities(prepared: dict[str, Any]) -> dict[str, Any]:
    return {
        "filesystem": {"read_paths": ["src", "tests"], "write_paths": ["src"]},
        "process": {"allowed_argv": [list(prepared.get("task", SLUGIFY).argv)], "max_processes": 8},
        "network": "deny", "model": "none", "git": "none", "deployment": "none"}


def enqueue_attempt(database_path: str | Path, contract: dict[str, Any], *, plan_id: str,
                    delegation_id: str) -> dict[str, Any]:
    """Persist the attempt (the store atomically consumes the exact, owner-approved worker.execute approval),
    then bind it to its delegation. If binding fails the attempt is cancelled, so nothing runnable is left."""
    attempt = dispatch_store.create_dispatch_attempt(database_path, contract)
    try:
        bind_dispatch_attempt(database_path, plan_id=plan_id, delegation_id=delegation_id,
                              attempt_id=contract["attempt_id"])
    except Exception:
        try:
            dispatch_store.cancel_dispatch_attempt(database_path, attempt_id=contract["attempt_id"],
                                                   reason="dispatch binding failed")
        except Exception:  # noqa: BLE001 - the original binding error is the one that matters
            pass
        raise
    return attempt


# ---- model call: only through the approval-gated gateway ----
class GatewayGenerator:
    """Builds the context and calls ``invoke_resource_aware_model``; denial or non-invocation is an error."""

    def __init__(self, database_path: str | Path, *, work_item: dict[str, Any], gateway_kwargs: dict[str, Any],
                 cost_cap_microusd: int, estimated_cost_microusd: int, context_budget_bytes: int = 16000,
                 task: TaskSpec = SLUGIFY) -> None:
        self.task = task
        self.database_path, self.work_item, self.gateway_kwargs = database_path, work_item, dict(gateway_kwargs)
        self.cost_cap, self.estimated = cost_cap_microusd, estimated_cost_microusd
        self.budget = context_budget_bytes

    def build_request(self, contract: dict[str, Any]) -> dict[str, Any]:
        item = dict(self.work_item)
        item["description"] = f"{item['description']}\n\n{self.task.instructions}"
        context = build_context(item, role="implementer", budget_bytes=self.budget, sources=[])["context"]
        digest = hashlib.sha256(
            json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        request = {
            "project_id": contract["project_id"], "work_item_id": contract["work_item_id"],
            "attempt_id": contract["attempt_id"], "worker_id": contract["worker_id"], "context_digest": digest,
            "context_bundle": context, "data_classification": context["data_classification"],
            "contains_source_code": context["contains_source_code"],
            "estimated_cost_microusd": self.estimated, "cost_cap_microusd": self.cost_cap,
        }
        return request

    def __call__(self, contract: dict[str, Any]) -> str:
        request = self.build_request(contract)
        result = invoke_resource_aware_model(
            self.database_path, context_request=request, **self.gateway_kwargs)
        if result.get("decision") != "allow" or result.get("model_invoked") is not True:
            raise FullFlowError(f"model gateway refused the call: {result.get('reason_code', 'unknown')}")
        return result["response"]["content"]


@dataclass
class _Pending:
    files: dict[str, str] | None = None


class FullFlowRuntime:
    """RuntimeAdapter: one gated model call, strict file parsing, then tests inside the sandbox."""

    runtime_name = PROFILE
    requires_dispatch_binding = True  # RuntimeSupervisor then always runs verify_dispatch_binding before execute()

    def __init__(self, *, database_path: str | Path, sandbox: LocalSandboxRuntime,
                 generate: Callable[[dict[str, Any]], str], enabled: bool = False, max_model_calls: int = MAX_MODEL_CALLS, task: TaskSpec = SLUGIFY) -> None:
        self.task = task
        if type(enabled) is not bool or max_model_calls != MAX_MODEL_CALLS:
            raise ValueError("enabled must be a boolean and the model-call budget is fixed at 1")
        self.database_path = database_path
        self.sandbox, self.generate, self.enabled = sandbox, generate, enabled
        self.model_calls = 0
        self.reports: list[dict[str, Any]] = []
        self._pending = _Pending()
        sandbox.command_provider = lambda contract: list(self.task.argv)
        sandbox.workspace_populator = self._populate

    def assert_qualified(self) -> None:
        if not self.enabled or os.environ.get(ENV_OPT_IN) != "1":
            raise RuntimeNotQualified(
                f"{PROFILE} is disabled: it needs the explicit flag and {ENV_OPT_IN}=1 (not a qualification)")
        self.sandbox.assert_qualified()  # the signed, host-bound local sandbox proof is still mandatory

    def _populate(self, contract: dict[str, Any], workspace: Path) -> None:
        files = self._pending.files
        if files is None:
            raise FullFlowError("no validated generated files to place in the workspace")
        extra = {self.task.tests_file: self.task.tests_source} if self.task.tests_source is not None else {}
        for name, source in {**files, **extra}.items():
            target = workspace / name
            target.write_text(source, encoding="utf-8")
            target.chmod(0o600)

    def _check_binding(self, contract: dict[str, Any], execution_context: dict[str, Any] | None) -> None:
        """Revalidate the authoritative lease and Workforce binding at each execution boundary."""
        attempt_id = contract.get("attempt_id")
        if (
            execution_context.get("attempt_id") != attempt_id
            or execution_context.get("dispatch_id") != contract.get("dispatch_id")
            or execution_context.get("contract_digest") != contract.get("contract_digest")
            or execution_context.get("worker_id") != contract.get("worker_id")
            or not isinstance(execution_context.get("worker_id"), str)
            or not isinstance(execution_context.get("lease_token"), str)
            or type(execution_context.get("fencing_token")) is not int
        ):
            raise FullFlowError("lease-bound execution context does not match the dispatch contract")
        stored = dispatch_store.get_dispatch_attempt(self.database_path, attempt_id=attempt_id)["contract"]
        if stored != contract:
            raise FullFlowError("contract differs from the persisted attempt")
        # Preserve the domain-specific binding failure for callers and tests; a missing or
        # stale Workforce binding must be rejected before lease-context parsing.
        verify_dispatch_binding(self.database_path, attempt_id=attempt_id, require_running=True)
        if not isinstance(execution_context, dict):
            raise FullFlowError("lease-bound execution context is required")
        required = ("attempt_id", "dispatch_id", "worker_id", "contract_digest", "lease_token", "fencing_token")
        if any(key not in execution_context for key in required):
            raise FullFlowError("lease-bound execution context is incomplete")
        if (
            execution_context.get("attempt_id") != attempt_id
            or execution_context.get("dispatch_id") != contract.get("dispatch_id")
            or execution_context.get("contract_digest") != contract.get("contract_digest")
            or execution_context.get("worker_id") != contract.get("worker_id")
            or not isinstance(execution_context.get("worker_id"), str)
            or not isinstance(execution_context.get("lease_token"), str)
            or type(execution_context.get("fencing_token")) is not int
        ):
            raise FullFlowError("lease-bound execution context does not match the dispatch contract")
        try:
            assert_active_dispatch_lease(
                self.database_path,
                attempt_id=attempt_id,
                worker_id=execution_context["worker_id"],
                lease_token=execution_context["lease_token"],
                fencing_token=execution_context["fencing_token"],
            )
        except Exception:
            raise FullFlowError("lease is no longer valid") from None

    def execute(
        self,
        contract: dict[str, Any],
        *,
        fixture_id: str | None = None,
        execution_context: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        if fixture_id is not None:
            raise ValueError("fixture ids are not accepted")
        self.assert_qualified()
        self._check_binding(contract, execution_context)  # authoritative lease + binding before model invocation
        if self.model_calls >= MAX_MODEL_CALLS:
            raise FullFlowError("model-call budget exhausted: no retries and no second call")
        self.model_calls += 1  # counted before the call, so a failed call is never retried
        report: dict[str, Any] = {"profile": PROFILE, "attempt_id": contract.get("attempt_id"), "model_calls": 1,
                                  "task": self.task.name, "tests_authored_by": self.task.tests_authored_by,
                                  "tests_sha256": (hashlib.sha256(self.task.tests_source.encode()).hexdigest()
                                                   if self.task.tests_source is not None else None)}
        self.reports.append(report)
        try:
            reply = self.generate(contract)
            self._check_binding(contract, execution_context)  # stale lease/binding -> discard reply, run nothing
            files = parse_generated_files(reply, self.task)
            report["generated_sha256"] = {name: hashlib.sha256(src.encode()).hexdigest() for name, src in files.items()}
            self._pending.files = files
            self._check_binding(contract, execution_context)  # revalidate immediately before generated code runs
            result = self.sandbox.execute(contract)
        finally:
            self._pending.files = None
        stdout, stderr = redact(result.stdout), redact(result.stderr)
        report.update({"exit_code": result.exit_code, "tests_passed": result.exit_code == 0,
                       "stdout_sha256": hashlib.sha256(stdout.encode()).hexdigest(), "sandbox_runtime": "local-sandbox"})
        return ExecutionResult(result.exit_code, stdout, stderr, result.artifacts)


def build_full_flow_coordinator(database_path: str | Path, *, report_path: str | Path, trust_store_path: str | Path,
                                workspace_root: str | Path, generate: Callable[[dict[str, Any]], str],
                                enabled: bool = False):
    """Coordinator over the profile; every run re-verifies the signed local sandbox proof. Not a CLI path."""
    from software_factory.coordinator import Coordinator
    from software_factory.local_sandbox import LocalSandboxQualificationGate

    sandbox = LocalSandboxRuntime(
        qualification_gate=LocalSandboxQualificationGate(report_path, trust_store_path),
        workspace_root=workspace_root)
    return Coordinator(database_path, FullFlowRuntime(database_path=database_path, sandbox=sandbox, generate=generate, enabled=enabled))
