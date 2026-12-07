# Security and execution hardening roadmap

**Baseline:** `main` at `4f50e703a82a238c771370ff8c44d1a87e806588`  
**Roadmap branch:** `feat/roadmap-hardening-2026-12`  
**Status:** Assessment in progress; no implementation gate is declared closed by this document.

This roadmap is intentionally evidence-based. A source file or passing unit test is not, by itself, proof that a security boundary is qualified. The Factory Constitution and `docs/WORKFLOW.md` remain authoritative: security-boundary changes, merge, release, production actions, paid services, and external data sharing require explicit owner approval.

## Current verified observations

- The repository's current README describes a tested foundation, not a complete autonomous end-to-end Factory.
- `LocalSandboxRuntime` fails closed without a qualification gate and rechecks qualification before execution.
- `RuntimeSupervisor` and the experimental full-flow path exist, but the exact lease/fencing identity passed across supervisor-to-runtime boundaries must be proven end-to-end with adversarial tests.
- The dispatch store uses transactional claim/reclaim and a monotonically changing fencing value; this does not alone prove that a downstream runtime rejects stale lease holders at the point of execution.
- Approval documentation explicitly distinguishes trusted host identity from the experimental caller-asserted local CLI path. Caller assertion is not strong authentication.
- The experimental full-flow documentation is stale in at least one place: it says dispatch binding is not used, while the current source imports and calls workforce binding/verification functions. Reconcile docs against current code and tests before treating either statement as authoritative.
- `docs/implementation/gemini-review/SHA256SUMS` exists, but its current contents must be regenerated and verified against the exact reviewed file set after all edits. Never modify signed evidence or invent signatures.
- GitHub Actions previously showed the experimental worker smoke job failing on a runner that lacks the required user-systemd/DBus cgroup environment. That is an environment limitation and a not-qualified result, not a passing sandbox qualification.

## Ordered work

| ID | Workstream | Required evidence | Current status |
|---|---|---|---|
| R1 | Lease/fencing integrity | Runtime execution must be bound to the authoritative attempt, worker, dispatch, lease token, fencing generation, expiry, and contract digest; stale/reclaimed leases rejected in adversarial tests | Open |
| R2 | TOCTOU and authorization protocol | Define the exact authorization linearization point; prevent stale authorization from reaching side-effecting execution; never hold SQLite write locks across provider HTTP | Open |
| R3 | Approval principal trust | Ensure caller-asserted decisions cannot authorize a real Worker or remote call; require verifiable host identity/signature, exact scope/digest, expiry, replay protection | Open |
| R4 | Package integrity | Include executable entrypoints in the reviewed package boundary or make scripts thin wrappers; verify artifact digests from a clean checkout | Open |
| R5 | Local sandbox qualification | Keep local-5 evidence immutable; owner signs the exact fresh proof report; execute generated code only through the qualified runtime; prove the execution actually ran untrusted code inside the sandbox | Owner-gated / Open |
| R6 | Usage, cost, and lease lifecycle | Test usage persistence, provider-reported token accounting, pricing version/digest, failure paths, lease expiry, cancellation, and idempotency | Open |
| R7 | Secret handling and live-script tests | Fake transport only; scan for secret-shaped values without printing matches; test scripts in disposable databases and temporary directories | Open |
| R8 | Documentation and checksums | Reconcile all operational docs to current source; regenerate and verify SHA256SUMS from the intended exact file list | Open |
| R9 | CI and independent review | Unit CI green; host-specific sandbox qualification reported honestly; independent reviewer records findings separately from author | Open |
| R10 | Final readiness report | Gate-by-gate evidence, limitations, and owner-only actions; no global COMPLETE claim while any required gate remains open | Open |

## Execution policy

1. Work only on the dedicated feature branch; do not write to `main`.
2. Use fake provider transports and temporary test databases. No external provider requests or billable cloud resources.
3. Do not inspect, print, copy, or commit API keys, private keys, environment files, or credential-bearing environment values.
4. Do not modify local-5 signed evidence, sandbox isolation primitives, or qualification trust roots without a narrowly scoped design, adversarial tests, and the required owner/security review.
5. Do not call an unsupported CI runner a qualified sandbox.
6. Do not merge, deploy, or claim independent review without the required evidence and explicit approval.
7. Every closed item must link to code, tests, CI run, and review evidence. Otherwise it remains open.

## Immediate next action

Perform a full source-and-test trace of R1 and R2, then implement the smallest fail-closed change on this branch. If the correct authorization protocol cannot be proven with the available local environment, document the gap and keep live execution disabled.

## Evidence update — documentation commit CI

- Commit `66e705e910b8434f8a0089ea8d427a1a5a90237e` passed the repository's standard GitHub Factory CI job.
- The run executed the complete pytest suite: **1,223 passed in 127.17s** (Python 3.12.16). This validates the current branch's documentation-only changes against the existing test suite; it does not validate unimplemented runtime changes or local host sandbox qualification.
- The separate experimental worker smoke workflow is not covered by this run. Its earlier failure on the hosted runner due to missing user-systemd/DBus remains a distinct not-qualified environment result.

## Additional approval-path finding

The approval ledger already supports a host-authenticated owner assertion and records it in `approval_decision_principal_bindings`. However, `service.decide_approval` explicitly permits generic operation approvals to remain `caller_asserted` when no trusted decision identity is supplied. The dispatch-creation path currently checks that a `worker.execute` approval is Approved and matches its digest/scope, but the inspected approval lookup does not require a matching externally-attested decision-principal binding for that approval version. Therefore, the trusted identity capability exists, but it is not yet a mandatory enforcement condition for Worker dispatch. R3 remains open; do not describe approvals as externally authenticated until dispatch creation enforces that condition and tests reject caller-asserted approvals.

## Packaging boundary finding

The inspected `pyproject.toml` uses setuptools package discovery only under `src` (`[tool.setuptools.packages.find]` with `where = ["src"]`). The full-flow entrypoints under `scripts/` are therefore not installed package modules. In particular, `scripts/fullflow_run.py`, `fullflow_setup.py`, `fullflow_live.py`, and `fullflow_site.py` contain substantial orchestration and security-sensitive policy, rather than thin wrappers. The live and setup scripts also implement owner signing/approval workflows and load credentials at invocation time.

R4 remains open. The safe refactor is to move reusable orchestration and policy into reviewed `src/software_factory` modules, retain tiny CLI wrappers under `scripts/`, and explicitly separate owner-interactive signing/live-run entrypoints from ordinary package APIs. Do not simply include the existing large scripts wholesale in the wheel: first separate their owner-only actions, test imports and command behavior, then bind the resulting package files into the review manifest.

## R1 implementation update — lease context handoff

The feature branch now passes attempt/dispatch/worker/contract identity, lease token, and fencing generation from `RuntimeSupervisor` into runtimes declaring `requires_dispatch_binding`. `FullFlowRuntime` revalidates the persisted contract and Workforce binding, requires the context, checks the authoritative lease, and repeats the checks before the model call, after the response, and before sandbox execution. Direct invocation without a valid context is rejected. Adversarial tests cover missing context, forged lease token, and stale fencing generation; a supervisor test covers losing the lease while recording a runtime failure.

**R1 is partially implemented, not closed.** External-call TOCTOU remains because a database check cannot be atomic with a remote HTTP side effect. ADR-0022's one-shot invocation reservation and explicit indeterminate state are still required. The latest branch-head CI run #2018 for commit `8f1b727b8646e09447cbf2d4862ccccd0db48b57` completed successfully with **1,227 passed in 139.38s** (Python 3.12.16). The preceding code-bearing run #2017 also passed 1,227 tests in 128.87s. CI success validates the committed test suite, not the unimplemented reservation protocol or live host qualification. R1 remains partial until the invocation reservation and indeterminate-state protocol is implemented and tested.


## R2 implementation update — authenticated Worker approval

The dispatch store now requires an externally attested owner decision for the exact current `worker.execute` approval version. It joins the immutable decision-principal binding to the one-time assertion-consumption ledger and checks the exact operation ID/audience, owner role, and high assurance inside the dispatch transaction. Caller-asserted approvals remain non-authorizing.

Test fixtures for orchestration, full-flow, Workforce lifecycle, dispatch binding, and Gemini dispatch now use ephemeral signed owner identities. A forged owner-shaped binding without its matching consumed assertion is rejected. The CI smoke script no longer self-approves or creates a dispatch when no host identity provider is available.

Latest CI #2036 passed **1,229 tests in 129.02s** on commit `79f8276234fbaae132e2a7f48d28edc85fe29729`.

**R2 dispatch approval check: implemented and test-verified. Overall Worker readiness remains blocked** by the absence of a production host identity adapter, unqualified local sandbox evidence, and the unresolved external-call TOCTOU reservation/indeterminate-state protocol. No PR, merge, or deployment has occurred.
