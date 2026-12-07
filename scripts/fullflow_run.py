#!/usr/bin/env python3
"""Runner for the experimental full-flow profile (NOT part of the sf CLI).

  fullflow_run.py check                     readiness checklist for a live run (no network, never prints secrets)
  fullflow_run.py simulate [--demo NAME]    whole pipeline with a SCRIPTED model reply in a temp dir:
                                            real intake/spec/plan/approval/attempt/Coordinator/Worker/sandbox,
                                            NO Gemini, NO network, NO cost. The model step is labelled SIMULATED.
There is deliberately no live mode here: a live Gemini run needs the exact configuration and your approval.
"""
import argparse, json, os, shutil, sys, tempfile
from pathlib import Path

from software_factory import experimental_full_flow as ff
from software_factory.secret_redaction import install_script_guards
from software_factory.coordinator import Coordinator
from software_factory.local_sandbox import LocalSandboxQualificationGate
from software_factory.runtime import LocalSandboxRuntime, RuntimeNotQualified

HOME = Path.home() / ".software-factory"
REPORT = HOME / "proofs" / "local-5" / "report.json"
TRUST = HOME / "trust" / "attestors.json"
LIVE_INPUTS = {
    "pricing policy (pinned sha256)": HOME / "pricing" / "gemini-pricing.json",
    "pinned reviewer file": HOME / "trust" / "pins" / "reviewers.json",
    "signed adapter manifest": HOME / "review" / "provider-adapter.json",
    "signed model-qualification manifest": HOME / "review" / "model-qualification.json",
    "terms/data-use decision record": HOME / "terms-decision.json",
}

FIB_SOLUTION = '''def fib(n):
    if type(n) is not int:
        raise TypeError("n must be an int")
    if n < 0:
        raise ValueError("n must be >= 0")
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a
'''
FIB_TESTS = '''import unittest
from solution import fib


class FibTests(unittest.TestCase):
    def test_values(self):
        self.assertEqual([fib(i) for i in range(8)], [0, 1, 1, 2, 3, 5, 8, 13])

    def test_large(self):
        self.assertEqual(fib(50), 12586269025)

    def test_validation(self):
        with self.assertRaises(ValueError):
            fib(-1)
        for bad in (1.5, "3", None, True):
            with self.assertRaises(TypeError):
                fib(bad)


if __name__ == "__main__":
    unittest.main()
'''
SLUG_SOLUTION = ("import re\n\n\ndef slugify(text):\n    if not isinstance(text, str):\n        raise TypeError('text')\n"
                 "    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')\n")
DEMOS = {
    "slugify": (ff.SLUGIFY, {"slugify.py": SLUG_SOLUTION}),
    "fibonacci": (ff.generic_task("Provide fib(n) returning the n-th Fibonacci number with input validation"),
                  {"solution.py": FIB_SOLUTION, "test_solution.py": FIB_TESTS}),
}


def check():
    rows = []
    try:
        LocalSandboxQualificationGate(REPORT, TRUST).assert_qualified()
        rows.append(("signed local sandbox proof (local-5)", True, "qualified for this host and runner"))
    except Exception as error:
        rows.append(("signed local sandbox proof (local-5)", False, type(error).__name__))
    for label, path in LIVE_INPUTS.items():
        rows.append((label, path.is_file(), str(path)))
    rows.append(("GEMINI_API_KEY set in this shell", bool(os.environ.get("GEMINI_API_KEY")), "boolean only"))
    for label, ok, note in rows:
        print(f"[{'OK ' if ok else 'MISSING'}] {label}  ({note})")
    ready = all(ok for _, ok, _ in rows)
    print("LIVE RUN:", "inputs present - still needs your explicit approval of the exact run" if ready else "NOT READY")
    return 0


def simulate(demo="slugify", gate=None, workspace_parent=None, owner_approval=None):
    task, files = DEMOS[demo]
    os.environ[ff.ENV_OPT_IN] = "1"
    temp = Path(tempfile.mkdtemp(prefix="sf-fullflow-sim-", dir=workspace_parent))
    try:
        db = temp / "factory.sqlite3"
        prepared = ff.prepare_full_flow(db, task)
        approval = ff.request_worker_approval(db, prepared)
        if owner_approval is None:
            raise RuntimeNotQualified(
                "simulation requires a host-authenticated owner approval callback; "
                "caller-asserted self-approval is not an execution authorization"
            )
        owner_approval(db, approval["approval_id"])
        contract = ff.build_dispatch_contract(db, prepared, approval_id=approval["approval_id"])
        ff.enqueue_attempt(db, contract, plan_id=prepared["plan_id"], delegation_id=prepared["delegation_id"])
        sandbox = LocalSandboxRuntime(qualification_gate=gate or LocalSandboxQualificationGate(REPORT, TRUST),
                                      workspace_root=temp / "ws")
        reply = json.dumps({"files": files})
        runtime = ff.FullFlowRuntime(database_path=db, sandbox=sandbox, generate=lambda c: reply, enabled=True, task=task)
        result = Coordinator(db, runtime).run_next(worker_id=ff.WORKER_ID)
        execution = result.get("execution", {})
        return {"SIMULATED_MODEL": True, "gemini_called": False, "idea": task.idea, "attempt_status": result["status"],
                "plan_id": prepared["plan"]["plan_id"], "specification": prepared["specification"]["artifact_id"],
                "tests_authored_by": task.tests_authored_by, "evidence": runtime.reports[0],
                "test_output_tail": (execution.get("stderr", "") + execution.get("stdout", ""))[-600:],
                "workspace_cleaned": not (temp / "ws").exists() or not any((temp / "ws").iterdir())}
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def main():
    install_script_guards()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    s = sub.add_parser("simulate"); s.add_argument("--demo", choices=sorted(DEMOS), default="slugify")
    args = parser.parse_args()
    if args.cmd == "check":
        return check()
    try:
        print(json.dumps(simulate(args.demo), indent=2, default=str))
    except RuntimeNotQualified as error:
        print("REFUSED:", error); return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
