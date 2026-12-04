# Software Factory — Readiness and End-to-End Acceptance Plan

**Snapshot:** schema v5 readiness model on `main` (2026-12-03)  
**Product status:** substantial local-first foundation; not yet an end-to-end autonomous software factory  
**Execution policy:** no untrusted project code, paid cloud provisioning, production data, or deployment during this acceptance phase.

This document separates implemented code, automated test evidence, environment qualification, and live operational proof. These are different claims and must never be conflated.

## Executive assessment

The repository contains a broad, test-backed set of foundations for intake, spec-driven artifacts, policy and approvals, source snapshots, Workforce planning and persistence, model routing, dispatch preparation, verification evidence, review, and delivery handoff.

The complete product loop is **not yet proven**. The critical missing proof is a real project moving safely from intake through implementation, independent verification, review, build-artifact export, and delivery in a qualified isolated runtime. Current Codespaces namespace probes fail with `Operation not permitted`; Worker execution therefore remains disabled. GitHub-hosted Experimental Worker Smoke is a fixed-command CI smoke check, not proof of project-code isolation.

No readiness percentage is published: counting modules or passing unit tests would overstate operational capability.

## Readiness matrix

| Area | Current state | Evidence / limitation | Acceptance gate |
|---|---|---|---|
| Python package, CLI, SQLite migrations | Implemented | Factory CI exercises unit, CLI, migration, rollback, and persistence tests | Clean install and full test suite on a supported owner environment |
| Project intake and manifests | Implemented, declarative | Manifest validation and onboarding diagnostics do not execute project commands | Complete a sample-project intake with explicit stack, commands, constraints, and acceptance criteria |
| WorkItem lifecycle and approvals | Implemented | Versioned transitions, exact-scope approvals, expiry/revocation and append-only events are tested | Run a full lifecycle with stale-writer, expiry, denial, revoke, and rollback cases |
| Spec-Driven Development | Implemented in stages | Factory SDD contracts, analysis/plan/tasks/evidence validation, revision registry, approvals and review status exist | One project’s artifacts must cross-validate and bind to one immutable WorkItem/revision chain |
| Spec Kit integration | Read-only / review-gated | Pinned inventory, preview, and explicit mapping validation; no automatic import, adoption, or execution | Validate a real scaffold, review mappings, then separately design a safe adoption transaction |
| Source acquisition and workspace packaging | Implemented with trust boundaries | GitHub source resolution, immutable commit binding, secret-filtered workspace/archive paths are tested | Acquire a disposable sample repository at an immutable SHA and verify secret/path/symlink rejection |
| Workforce planning and persistence | Implemented; planning only | Role plans, immutable delegations, context mapping, dispatch bridge, lifecycle and status exist; no live Worker execution | Produce a fully assigned, trusted plan and prove dependency release only after trusted completion |
| Agent/model invocation | Experimental API seam | Resource-aware gateway and Gemini adapter exist; tests use fake/local transports; no default-enabled live registry or end-to-end Agent tool loop | Explicitly configure a trusted adapter, run a bounded non-sensitive model task, record cost/latency and verify no response-text leakage |
| Model egress and provider trust | Guarded / opt-in | Exact one-time approval and independent provider-adapter attestation gates exist | Exercise local-first selection, deny-by-default remote egress, approval scope mismatch, revocation, and provider failure |
| Dispatch, Coordinator, leases, Tool Gateway | Implemented control-plane foundations | Durable attempts, fencing, lease validation and one-time capabilities exist; actual execution requires qualified runtime | Demonstrate lease expiry, stale fencing, capability replay rejection and cleanup against a qualified runtime |
| Verification and independent review | Partially implemented; trusted completion blocked | Evidence and review contracts exist; fixture evidence is untrusted; trusted verifier adapter is not enabled | Independent verifier must produce non-fixture evidence for every acceptance criterion; reviewer must be separately authenticated |
| Trusted human identity | Provider-neutral integration boundary implemented | Signed, session-bound, single-use assertions, persistent replay ledger and key revocation/rotation lifecycle exist; no production identity provider/session adapter is configured | Integrate a real authenticated host, independent signer keys, session binding, key rotation/revocation and reviewer separation |
| Delivery handoff | Prepared / approval-gated | Immutable artifacts and Draft PR handoff package foundations exist; project-repository push/merge/deploy are not enabled by this proof | Review an immutable handoff, approve exact digest, then test delivery against a disposable repository |
| Sandbox / Worker execution (G-A) | **Not qualified; disabled** | Codespaces user/mount, network and PID namespace probes fail; no effective isolation proof | Pass filesystem, process, CPU/memory/time, network egress, secret, policy/verifier integrity and cleanup proofs on the actual target host |
| Tool/runtime integration (G-B) | **Not qualified / not activated** | Tool Gateway contracts exist, but end-to-end runtime integration is not proven | Demonstrate that every tool call is lease-bound, policy-authorized, scoped, replay-resistant and impossible outside the qualified runtime |
| Staging / production deployment | Static/SPA broker implemented; live deployment disabled | Cloudflare Pages Direct Upload, exact approval, persistent run ledger, same-artifact promotion gates, health checks and rollback orchestration are implemented and tested with fake transport. The ACA SDK adapter and client factory are implemented for the pinned `azure-containerapps-sandbox==1.0.0b1` package in a separate Python 3.13+ environment; it applies/read-backs deny-all egress and supports manifest-verified build-output collection with source provenance. SDK contract tests use fakes; no owner-provisioned sandbox group/RBAC/credential or live provider drill exists, and runtime-to-deployment-broker orchestration remains absent | Independently review and qualify the SDK adapter in the intended isolated environment, configure owner-controlled sandbox group/RBAC and Pages projects/token, then run disposable Preview → Staging → Production and forced rollback drill |
| Backup, restore and operations | Encrypted full-instance backup/restore implemented; operational proof pending | AES-256-GCM, v2 bounded uncompressed archive (v1 restore compatible), owner-managed external key, SQLite online snapshot, content-addressed artifact verification, fresh-directory restore, and a non-destructive `sf backup drill` command; CI round-trip test exists, no host recovery drill yet | Verify offline recovery-key copy, run a disposable host-specific restore drill, measure RPO/RTO, and approve retention/access-control policy |

## What the current CI proves

- The Factory CI workflow installs the package on Python 3.12 and runs the complete pytest suite.
- The Experimental Worker Smoke workflow runs one fixed, allowlisted smoke attempt on a GitHub-hosted runner with no project-code execution claim.
- Passing CI proves the tested code paths passed on that runner and commit. It does not qualify the owner's Codespace, establish a production identity provider, prove a real external model call, or enable Worker execution.
- SonarCloud Quality Gate is static-analysis evidence, not runtime isolation evidence.

For every release candidate, record the exact commit SHA and require all relevant checks to finish with `success`. A queued, pending, cancelled, skipped, or missing check is not a pass.

## Safe end-to-end acceptance scenario

Use a disposable, non-sensitive sample project. Do not use TransitX production assets, credentials, customer data, or paid infrastructure.

1. **Intake:** register a sample project; validate its declarative manifest; record repository identity and explicit constraints.
2. **Specification:** create a WorkItem with measurable acceptance criteria; create the Factory SDD specification, plan, task DAG, analysis and verification-evidence contracts.
3. **Provenance:** register immutable artifact revisions; validate all cross-artifact references and digests; bind the revision chain to the WorkItem.
4. **Review:** request exact revision approval; use separately authenticated author and reviewer identities; test expiry, denial, revocation, session mismatch and assertion replay.
5. **Planning:** prepare a Workforce plan and immutable delegations; verify role/capability mapping, dependency ordering and context isolation.
6. **Model preparation:** verify local-first model selection and remote egress denial by default. Only use a fake/local provider until a separately approved real-provider test is planned.
7. **Execution gate:** verify that the current Codespaces environment remains `not_qualified` and Worker execution remains false. The test must prove denial, not try to bypass it.
8. **Verification:** run fixture-only verification and confirm it cannot mark evidence trusted or release downstream work. A trusted-completion test is blocked until an independently qualified verifier exists.
9. **Delivery:** prepare and inspect an immutable handoff package; verify that no repository push, merge, or deployment occurs without the exact approval and enabled delivery adapter.
10. **Recovery:** test encrypted database/artifact backup and fresh-directory restore, interrupted migration rollback, expired leases, stale fencing tokens, and cleanup. Automated backup/restore implementation, round-trip/negative tests, and `sf backup drill` exist; the host-specific drill has not yet been run, offline recovery-key verification and RPO/RTO measurements remain open.

### Required result record

For each step, record:

- exact commit SHA and environment fingerprint;
- command or API entry point and sanitized input fixture;
- expected and observed result;
- test/check URL and final conclusion;
- evidence class: `unit`, `integration`, `environment`, `independent-attestation`, or `production`;
- blockers and whether they are code, configuration, environment, or authorization blockers.

Never upgrade fixture evidence to trusted evidence. Never infer production readiness from a green CI badge.

## Remaining work, in priority order

### P0 — complete the safe integration loop without weakening execution gates
1. The existing intake → SDD → approval → Workforce-planning acceptance fixture remains in place. Its companion safe-acceptance scenario now covers resource-aware remote-model denial, encrypted backup/restore round-trip, deployment planning, and denied provider/runtime side effects using fakes only; no live execution is involved.
2. Implemented in `tests/test_safe_acceptance_scenario.py`: unqualified runtime, missing trusted owner identity, fixture-only verification, and unapproved remote-model egress each remain blocked; the scenario asserts no provider request or project code execution.
3. Complete the remaining ACA provider and deployment integration: `aca_sandbox_sdk_client.py` and `create_aca_sandbox_sdk_client` already implement the pinned `azure-containerapps-sandbox==1.0.0b1` adapter, and build-output collection already returns a bounded manifest-verified archive with source repository/revision provenance. The remaining gaps are independent qualification against the real SDK/provider in a separate Python 3.13+ environment, owner-provisioned sandbox group/RBAC and credential, and automated runtime-to-deployment-broker orchestration. Do not provision or invoke the provider until the required isolation and authorization gates are accepted.
4. Reconcile the remaining operator documentation and publish a tested first-time local install and safe sample-project command sequence.

### P1 — qualify integrations (G-A/G-B remain deferred)
1. Keep G-A and G-B deferred as previously agreed. Do not execute untrusted project code on the current Codespaces host or CI runners.
2. Independently source-review and qualify the existing ACA Sandbox SDK adapter (`src/software_factory/aca_sandbox_sdk_client.py`) against the pinned `azure-containerapps-sandbox==1.0.0b1` package in its separate Python 3.13+ environment. The adapter factory is implemented, but the Factory does not provision the sandbox group or RBAC and no owner credential/provider configuration or live qualification is present.
3. Integrate a real authenticated owner identity provider with the deployment approval authorizer. The broker deliberately defaults to no trusted owner identity and the CLI currently has no production host identity source.
4. Independently qualify trusted verification/review and the host identity integration; fixture evidence must remain untrusted.
5. Only after the above: run a disposable-repository delivery and deployment integration with exact approval, audit, health checks and rollback.

### P2 — operational readiness
1. Run a host-specific encrypted backup/restore drill, verify an offline recovery-key copy, and record RPO/RTO. Automated round-trip tests are not a substitute for this drill.
2. Configure owner-controlled Cloudflare Pages Preview, Staging and Production projects plus a least-privilege token; do not upgrade a plan or provision resources automatically.
3. Run a disposable Preview → Staging → Production promotion and forced rollback drill after the build runtime and artifact handoff are qualified.
4. Complete resource profiles, safe stress/recovery tests, retention, key rotation/loss/revocation procedures, and operational observability.
5. Only after these gates: consider the AI Office monitoring UI and broader autonomy.

## Explicitly out of scope for this acceptance run

- Provisioning Azure/ACA resources or incurring cloud charges.
- Creating, storing, or distributing signing private keys.
- Running arbitrary project code in Codespaces or CI.
- Enabling G-A/G-B, Worker execution, production model egress, project-repository push/merge, or deployment.
- Using production/customer data or real credentials.

## Definition of "complete"

The Factory is not end-to-end complete until a disposable real project has completed the entire loop with a qualified isolated Worker, independently trusted verification, separately authenticated review, exact-scope delivery approval, a successful delivery to a disposable target, and a demonstrated rollback/restore path. Until then, describe it as a substantial, tested foundation with execution and operations gates still open.


## Read-only readiness command

After installing the package, run:

```bash
sf readiness
```

The command emits a JSON snapshot of the control-plane foundations and the runtime, sandbox, Workforce, Coordinator, model, Tool Gateway, verification, review, and delivery gates. It does not initialize or open the Factory database, probe the host, make network requests, start processes, or execute project code. It is a configuration/status summary, not a substitute for the host-specific `sf sandbox inspect` proof suite or exact-commit CI checks. A disabled gate is reported as blocked; the command never enables it.


## Readiness report evidence semantics (schema v5)

The JSON report (schema v5) includes source-specific `gate_assessments`, the persistent deployment ledger/broker subsystem, and `evidence_boundaries`. Each gate reports:

- `source`: the exact subsystem field used to derive the gate.
- `source_status`: the observed value from that subsystem, kept distinct from the derived gate `status`.
- `implementation`: whether the path is implemented, fixture-only, payload-only, disabled by policy, or not implemented.
- `environment_qualification`: whether the relevant host/provider environment has been qualified.
- `reason`: the current subsystem-specific blocker or limitation.
- `operational_proof`: whether a real operational proof exists; currently `not_proven`.

The schema deliberately distinguishes these implementation states:

- Worker and Tool execution are implemented fail-closed paths, but remain `not_qualified` until host-specific isolation evidence is independently accepted.
- Agent invocation is implemented fail-closed but disabled pending a trusted executor registry, model qualification, provider attestation, and any required remote approval.
- Trusted verification and review remain fixture-only and unqualified; fixture evidence cannot become trusted operational evidence.
- Remote model invocation has adapter contracts, but provider invocation remains disabled pending qualification and policy approval.
- GitHub Draft PR creation currently has a payload contract only; the credential broker and protected push boundary are not integrated.
- Merge remains disabled by MVP policy.
- Static/SPA deployment has a Cloudflare Pages provider adapter, persistent approval-bound broker, append-only run lifecycle, exact Preview → Staging → Production promotion guard, health checks, and ledger-validated rollback targets. The ACA SDK adapter/client factory and bounded manifest-verified build-output collection are also implemented and covered by fake-SDK contract tests. The deployment gate remains blocked because G-A/G-B are deferred, the real ACA SDK/provider environment has not been independently qualified, no owner-provisioned sandbox group/RBAC or live credential is configured, automated runtime-to-deployment orchestration is absent, no trusted owner identity provider or owner-configured Pages credentials/projects are available, and no live operational drill has passed.

`automated_tests` remains `not_inspected_by_this_read_only_command`; CI must be checked separately against the exact commit SHA. `live_operational_proof` remains `not_proven` and `production_readiness` remains `not_established`. The report does not promote implementation or passing unit tests into operational claims.

This is intentionally a conservative evidence vocabulary, not a readiness percentage or a mechanism for enabling gates.


### Backup/restore and deployment gates in schema v5

The read-only report includes `backup_restore` and `deployment` gates. Backup implementation and a non-destructive local drill command are available, but the gate remains blocked until the operator runs the drill on the intended host, verifies an offline recovery-key copy, and measures RPO/RTO. Deployment infrastructure, the ACA SDK adapter/client factory, and bounded manifest-verified build-output collection are implemented, but the deployment gate remains blocked until G-A/G-B and the real SDK/provider environment are independently qualified, owner-controlled sandbox group/RBAC and credentials are configured, runtime-to-deployment orchestration is implemented, a trusted owner identity provider and Cloudflare Pages projects/least-privilege token are configured, and a disposable promotion/rollback drill passes. The readiness command never reads backup keys, provider credentials, or performs live operations.


## Deployment ledger inspection

The persistent deployment control plane can be inspected without provider calls:

- `sf deployment status` — ledger, broker, promotion-order and live-enable status.
- `sf deployment list --project-id PROJECT_ID [--environment preview|staging|production]` — list persisted runs.
- `sf deployment show --deployment-id UUID` — inspect one run and its current state.

These commands are read-only. A `Healthy` run requires provider deployment success and a passing HTTPS health check; a failed rollback or missing previous release is recorded as `RecoveryRequired`. The commands do not provision a provider account or enable deployment.


### Run a local backup/restore drill

Use the existing owner-managed key; this command does not generate or replace it:

    sf --db PATH_TO_FACTORY_DB backup drill --artifact-store PATH_TO_ARTIFACT_STORE --key-file PATH_TO_OFFLINE_BACKUP_KEY

The drill creates an encrypted backup in a temporary directory, restores it into another temporary directory, verifies the database digest/schema and every restored content-addressed artifact, reports backup/restore durations, then removes both temporary outputs. It does not modify the active Factory database or artifact store and does not upload anything. The result explicitly leaves offline-key-copy verification and RPO measurement unproven; those remain operator responsibilities.
