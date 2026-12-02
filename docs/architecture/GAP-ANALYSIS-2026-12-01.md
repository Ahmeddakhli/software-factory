# Software Factory V6 — Architecture Gap Analysis

**Date:** 2026-12-02  
**Repository:** `Ahmeddakhli/software-factory`  
**Audited ref:** `main`  
**Audited commit:** `1c31b807e9cab74c03c36ecb397443ff79443349`  
**Scope:** Read-only review of the Factory repository, its architecture/implementation documents, source tree, TransitX onboarding manifest, and latest GitHub Actions run. No TransitX repository was accessed. No project code was executed.

## Executive assessment

The current repository is a meaningful executable foundation, not a documentation-only prototype. It already implements durable project/WorkItem state, SQLite persistence, approvals, policy resolution, dispatch contracts and attempts, context/artifact handling, skill inventory, model-egress authorization, verification/review evidence, and a metadata-only Tool Gateway.

It is **not yet a qualified autonomous software factory**. Since the original audit, the repository has gained an experimental single-attempt Coordinator path, a fixed-command GitHub Actions Worker smoke, an ACA Sandbox G-A evidence canary, and Ed25519 image/report attestation primitives. These are meaningful foundations, but they do not prove a host/guest isolation boundary, do not provide a qualified coding Worker, and do not yet enforce Tool Gateway operations inside a qualified sandbox. Real project-code execution remains disabled. This is the correct safety posture until G-A/G-B and independent verification gates pass.

The immediate goal should be to complete one low-risk TransitX task end-to-end—not to add a broad agent swarm, dashboard, cloud runner, or production deployment system.

## Repository and CI snapshot

- Private repository; default branch `main`.
- Audited commit: `1c31b807e9cab74c03c36ecb397443ff79443349` — merged ACA Sandbox G-A evidence canary.
- PR #62 was merged after its branch passed 522 tests and SonarCloud quality gate (0 new issues, 0 security hotspots).
- Post-merge `Factory CI` passed; the post-merge `Experimental Worker Smoke` also succeeded and ran the fixed `python -m pytest` command (522 tests) on an ephemeral GitHub Actions runner.
- The smoke passes through the experimental Coordinator/runtime path, but explicitly claims no filesystem/network isolation and passes no secrets to the subprocess. It is not a qualified sandbox or coding Worker.
- The source tree contains a Python CLI, SQLite persistence, implementation docs, a project manifest for TransitX, and focused tests for the implemented modules.

## Capability matrix

| Capability | Current evidence | Assessment |
|---|---|---|
| Independent, multi-project Factory | Project registry and declarative project manifests | Implemented foundation |
| WorkItem lifecycle and audit events | Versioned state transitions and append-only event records | Implemented foundation |
| Scoped approvals | Digest-bound, expiring, single-use approval ledger | Implemented foundation; identity/authentication limitations documented |
| Policy resolution | Layered, deny-by-default policy resolver | Implemented foundation |
| Dispatch contract and attempts | Contract validation, idempotency, leases, fencing, cancellation | Implemented foundation |
| Context and artifact integrity | Project/role-filtered context bundles and content-addressed artifacts | Implemented foundation |
| Skills governance | Local inventory, content digests, unreviewed-by-default behavior | Implemented foundation |
| Model egress authorization | Local-first routing policy and explicit remote-egress approval | Authorization foundation only; no inference adapter/routing execution |
| Tool Gateway | Hash-only, lease-bound, single-use capabilities | Authorization metadata only; tools are not executed |
| Verification evidence | Per-criterion evidence records and trusted/untrusted status distinctions | Evidence foundation; no independent execution pipeline |
| Independent review | Structured review records and reviewer identity separation | Evidence foundation; not yet integrated into real Worker delivery |
| Runtime supervisor | Fixture runtime plus experimental GitHub Actions execution path | Experimental only; not a qualified sandbox |
| Experimental Worker path | One fixed `python -m pytest` attempt through Coordinator on ephemeral Actions runner | Demonstrated for trusted Factory tests only; no untrusted project execution |
| ACA Sandbox G-A canary | One-shot ACA sandbox/disk-image lifecycle, deny-all egress readback, fixed diagnostic probe, cleanup evidence | Implemented; no live Azure run; cannot qualify G-A alone |
| Trusted sandbox attestation | Ed25519 report verifier, owner-signed image attestation, pinned trust-store primitives | Implemented primitives; independent G-A reviewer evidence/signature still absent |

| Local OS sandbox | ACA canary evidence plus existing local preflight/proof schema | Not qualified; required filesystem/process/policy/verifier checks remain NotRun |
| Trusted sandbox attestation | Ed25519 report verifier and pinned public-key trust store; owner image attestation | Building blocks exist; no complete independent G-A proof/signature |
| Real coding Worker | No qualified OpenCode/Aider/local coding adapter in the source tree | Missing |
| Coordinator/scheduler | Coordinator can consume a dispatch attempt and run the experimental CI runtime | Basic orchestration path demonstrated; production/local worker scheduling and recovery remain incomplete |
| Resource-Aware Inference Layer | Captured in research/design decisions | Not implemented as an executable routing layer |
| Git worktree/workspace manager | Not found in current implementation tree | Missing |
| End-to-end TransitX task | Manifest exists; project state recorded as empty | Blocked on project discovery and execution qualification |
| Cloud execution / deployment | Explicitly disabled or post-MVP | Correctly deferred |

## Critical gaps and risks

### G0 — Safe real execution is not available

Evidence:
- `LocalSandboxRuntime.assert_qualified()` remains fail-closed and raises `RuntimeNotQualified`.
- PR #62 adds a one-shot ACA Sandbox canary with preflight gates, digest-pinned image attestation, deny-all egress policy readback, bounded create waits, and fail-closed cleanup.
- The canary deliberately leaves filesystem isolation, workspace write boundary, process namespace, policy integrity, and verifier integrity as `NotRun`; it cannot qualify G-A by itself.
- Ed25519 report verification and owner-signed image-attestation primitives now exist, but a separately pinned independent reviewer must still attest the complete G-A evidence.
- No live Azure sandbox has been provisioned by CI; CI uses fake clients only.
- The Tool Gateway authorizes exact operation/resource metadata but does not yet enforce/execute operations inside a qualified sandbox.

Impact: No Worker may execute untrusted project code safely yet. Do not bypass this gate.

### G1 — Orchestration and Worker integration are incomplete

The repository has persistent dispatch attempts, leases, fencing, cancellation, and a Coordinator path demonstrated by one experimental CI Worker attempt. It still lacks a qualified coding-agent adapter, a local production scheduler, robust end-to-end retry/reconciliation evidence, and a worktree manager.

Impact: The Factory can execute a fixed trusted verification command in an ephemeral CI runner, but cannot yet select, launch, monitor, cancel, retry, and reconcile a real coding Worker task end-to-end.

### G1 — Resource-Aware Inference is design-only

The research captures the intended responsibilities—task requirements, host resources, model qualification, privacy, cost, bounded fallback, and route evidence—but the source tree has no executable Resource-Aware Inference module or qualified provider adapters.

Impact: Model egress authorization exists, but actual local/remote inference selection and execution do not.

### G1 — Independent verification must be connected to the execution path

Evidence records and review structures exist, but the system still needs a trusted clean verification environment that independently checks the exact patch/base digest and runs project-declared checks without trusting Worker claims.

Impact: A generated patch cannot yet be accepted as verified.

### G1 — TransitX onboarding is intentionally incomplete

`projects/transitx/project.json` identifies `Ahmeddakhli/TransitX`, but records the repository as empty and leaves workspace root, language, runtime, and build/test/lint commands unknown.

Impact: No project task can be planned reliably until discovery facts are established. This audit did not access the TransitX repository because project-repository access is separately gated.

### G2 — Operational hardening remains open

The architecture decision register still lists evidence work for Linux isolation, coding-agent selection, local model qualification, full state-transition guards, encrypted backup/restore, GitHub App permissions, and measured resource limits. The CI workflow also needs a later supply-chain review (including immutable action pinning); this is not the immediate execution blocker.

## Recommended implementation order

1. **Complete G-A evidence and independent qualification:** use the merged ACA canary only as a bounded evidence collector; do not treat its `not_qualified` report as a pass. Obtain independent host/guest evidence for filesystem/workspace boundaries, process namespaces, policy/verifier integrity, resource limits, network denial, and teardown; pin the independent reviewer key separately and keep runtime disabled until every required check and signature verifies.
2. **Close G-B Tool Gateway enforcement:** connect capabilities to actual operations inside the qualified sandbox; use safe path resolution, exact argv allowlists, no shell, bounded output, environment allowlists, and revocation on lease/cancellation/expiry.
3. **Build the single-Worker vertical slice:** add a minimal Coordinator/queue loop and one qualified local coding-agent adapter. Keep concurrency at one Worker for the first real pilot; retain the accepted hard ceiling of two concurrent Workers until resource measurements justify more.
4. **Connect independent verification and review:** verify exact base/patch digests in a separate clean environment; map acceptance criteria to observed evidence; preserve independent reviewer context.
5. **Implement Resource-Aware Inference:** provider-neutral adapters, task/resource profiles, model qualification registry, local-first selection, explicit remote-egress approval, bounded fallback, and auditable route decisions. Do not make a remote provider mandatory.
6. **Complete TransitX discovery only after the owner-authorized access gate:** inspect the actual repository, establish stack/workspace/commands from evidence, then update the manifest. Do not infer project facts from the Factory manifest.
7. **Run the first real low-risk TransitX task:** intake → adaptive SDD → plan/tasks → approval → isolated execution → independent verification → review → Draft PR handoff. No merge or deployment is part of this pilot.

## What not to build now

- No multi-agent swarm or more than two concurrent Workers.
- No dashboard, vector database, Kubernetes, Temporal/DBOS, or broad integration catalogue.
- No cloud execution before the security proof and explicit enablement.
- No automatic merge, release, or production deployment.
- No replacement of the existing approval, policy, dispatch, artifact, or evidence foundations without a demonstrated defect.

## Decision reconciliation required

- The decision register permits a maximum of two concurrent Workers, while research notes describe one Worker for the MVP. Recommended operational interpretation: **one Worker in the first real pilot; two is a hard upper bound, not the initial target**.
- Keep Spec Kit as a replaceable SDD adapter and avoid duplicating its generic workflow/template features inside Factory Core.
- Keep the Resource-Aware Inference Layer as a distinct, provider-neutral policy/routing component; do not collapse it into a vendor gateway.

## Exit criteria for the first real pilot

The first TransitX task is eligible only when:
- G-A is passed on the actual execution host with trusted attestation.
- G-B enforces capabilities inside that sandbox.
- One local Worker adapter is qualified and cannot access unapproved credentials, network destinations, or paths.
- The Coordinator can recover from timeout, cancellation, and stale leases.
- Independent verification and review are bound to the exact patch/base revision.
- TransitX project discovery is complete from authorized source inspection.
- The task is low-risk, explicitly approved, and produces a Draft PR with truthful evidence.

**Conclusion:** Preserve the current foundation. The next engineering milestone is not “more agents”; it is a provably isolated, independently verified, one-Worker execution path.
