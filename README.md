# Software Factory

A local-first, spec-driven workspace for building and operating multiple software projects.

## Current implementation

The first executable foundation is available as a Python 3.12+ CLI:
- Initialize a local SQLite Factory database with versioned schema migrations.
- Register and list projects.
- Create and list WorkItems with explicit acceptance criteria.
- Enforce a versioned WorkItem lifecycle with atomic append-only status-change events.
- Validate strict, declarative project manifests without executing their declared commands.
- Diagnose project onboarding completeness from registered manifest facts.
- Record expiring, digest-bound, single-use approval decisions for exact WorkItem operations.
- Resolve exact operation permissions across factory, project, role, task, environment, and skill policy layers.
- Validate digest-bound Worker dispatch contracts without executing project code.
- Persist idempotent dispatch attempts with one-time approvals, leases, fencing, and cancellation.
- Coordinate one queued attempt per Worker ID through a SQLite-backed Coordinator and Runtime Supervisor; fixture-only until a real sandbox is qualified.
- Record append-only per-criterion verification evidence while keeping fixture results untrusted.
- Record structured, read-only review evidence with distinct reviewer identity and an explicit untrusted-fixture mode.
- Store immutable SHA-256 artifacts and prepare exact-scope owner-approved Draft PR handoff packages.
- Inventory local skills by content digest while keeping all newly discovered skills unreviewed and non-executable.
- Route model requests local-first and require exact per-attempt approval for any remote egress.
- Build project-isolated, role-filtered, digest-bound context bundles under explicit byte budgets.
- Resolve a registered project's GitHub repository to a secret-filtered workspace at an explicit immutable commit SHA.
- Inspect sandbox host capabilities and validate digest-bound G-A proof reports without enabling unqualified Worker execution.
- Define a fail-closed ACA Sandbox runtime adapter contract that verifies image identity, all egress protocols, workspace provenance, and cleanup before execution.
- Issue one-time, lease-bound Tool Gateway capabilities with automatic fencing revocation.
- Record append-only domain events for project registration, WorkItem creation and status changes, and approval decisions.
- Run the automated test suite in GitHub Actions.

**Readiness:** this is a substantial tested foundation, not yet a complete autonomous end-to-end factory. See [Factory readiness and end-to-end acceptance](docs/implementation/FACTORY-READINESS-AND-ACCEPTANCE.md) for the evidence-based status, safe acceptance scenario, and remaining gates. Run `sf readiness` for the unified, read-only status of implemented foundations and blocking execution gates.

See [Local-first Quickstart](docs/operations/LOCAL-FIRST-QUICKSTART.md) for a current first-time install and safe sample-project intake sequence. See [Foundation v0.1](docs/implementation/FOUNDATION-v0.1.md) for installation, commands, verification, and current limitations.
See [Project manifests](docs/implementation/PROJECT-MANIFESTS.md) for the schema and TransitX onboarding snapshot.
See [Digest-bound approvals](docs/implementation/APPROVALS.md) for the experimental approval ledger and its security boundaries.
See [Policy resolver](docs/implementation/POLICY-RESOLVER.md) for deny-always-wins semantics and default-deny behavior.
See [Dispatch contract](docs/implementation/DISPATCH-CONTRACT.md) for the Worker handoff schema and execution boundaries.
See [Dispatch attempts](docs/implementation/DISPATCH-ATTEMPTS.md) for idempotency, lease, fencing, and cancellation semantics.
See [Runtime supervisor](docs/implementation/RUNTIME-SUPERVISOR.md) for fixture-only operation and the G-A execution gate.
See [Experimental Worker Mode](docs/implementation/EXPERIMENTAL-WORKER-MODE.md) for the fixed-command, disposable-CI smoke runtime and its limitations.
See [Resource-Aware Inference](docs/implementation/RESOURCE-AWARE-INFERENCE.md) for local-first model selection and remote-egress controls.
See [Coordinator queue](docs/implementation/COORDINATOR-QUEUE.md) for one-at-a-time dispatch and lease recovery.
See [Verification evidence](docs/implementation/VERIFICATION-EVIDENCE.md) for per-criterion evidence and the trusted verification gate.
See [Independent review](docs/implementation/INDEPENDENT-REVIEW.md) for reviewer identity, structured findings, and the read-only trust boundary.
See [Delivery handoff](docs/implementation/DELIVERY-HANDOFF.md) for immutable artifacts, final owner approval, and the disabled GitHub push boundary.
See [Skill inventory](docs/implementation/SKILL-INVENTORY.md) for local discovery roots, digest verification, and the unreviewed trust default.
See [Model egress](docs/implementation/MODEL-EGRESS.md) for local-first routing and exact remote approval requirements.
See [Context Builder](docs/implementation/CONTEXT-BUILDER.md) for project isolation, role filtering, provenance, and context budgets.
See [Local Sandbox Proof Suite](docs/implementation/LOCAL-SANDBOX-PROOF.md) for the G-A proof contract and trusted-attestation gate.
See [Tool Gateway](docs/implementation/TOOL-GATEWAY.md) for capability token scope, replay protection, and fencing revocation.
See [Cloud sandbox candidates](docs/research/CLOUD-SANDBOX-CANDIDATES.md) for the current ACA Sandboxes, Dynamic Sessions, and GitHub Actions comparison.
See [ADR-003: ACA Sandboxes](docs/decisions/ADR-003-azure-container-apps-sandboxes.md) for the selected Worker execution substrate and provisioning gates.
See [Azure Code Interpreter client](docs/implementation/AZURE-CODE-INTERPRETER.md) for the guarded session API client and pool-policy requirements.
See [Azure ARM pool policy](docs/implementation/AZURE-ARM-POOL-POLICY.md) for read-only ARM verification and Entra role boundaries.
See [Azure pool operations](docs/implementation/AZURE-POOL-OPERATIONS.md) for the dry-run-first provisioner, rollback, and billing controls.
See [Azure G-A canary](docs/implementation/AZURE-CODE-INTERPRETER-CANARY.md) for the billable fixed-code integration test and its evidence limits.

## Development with GitHub Codespaces

Codespaces is supported as an optional development and test environment; it does not change the Factory's local-first runtime architecture.

1. Open the repository on the branch containing your work and choose **Code → Codespaces → Create codespace**.
2. Choose a **2-core** machine to keep the environment modest.
3. Wait for the Python 3.12 environment and development dependencies to finish installing.
4. Run the checks below.

```bash
sf --help
python -m pytest
```

See [Codespaces development guide](docs/implementation/CODESPACES.md) for cost controls, scope, and security limitations. Stop the Codespace when finished and review your account's current included usage and spending limits before creating one.

## Working principles

- Keep each project isolated and explicitly scoped.
- Follow the Spec-Driven Development lifecycle.
- Require human approval for sensitive decisions and production-impacting actions.
- Verify changes with evidence before proposing a merge.
- Workers are not permitted to execute against real project repositories until the local sandbox proof suite passes.

See [Secure workspace snapshots](docs/implementation/WORKSPACE-SNAPSHOTS.md) for source packaging and secret-filtering boundaries.

See [GitHub App Source Integration](docs/implementation/GITHUB-APP-SOURCE.md) for read-only repository acquisition and credential boundaries.
See [Project source resolver](docs/implementation/PROJECT-SOURCE-RESOLVER.md) for project-bound repository selection and immutable commit requirements.
See [GitHub Actions Verification](docs/implementation/GITHUB-ACTIONS-VERIFICATION.md) for read-only CI check observation on immutable commits.

See [ACA Sandbox pilot plan](docs/implementation/ACA-SANDBOX-PILOT-PLAN.md) for the side-effect-free cost and safety preflight.

See [ACA G-A evidence canary](docs/implementation/ACA-GA-CANARY.md) for the explicitly authorized, spend-gated, one-shot Azure isolation evidence run.

See [AI Workforce Layer v1](docs/implementation/AI-WORKFORCE-V1.md) for the hybrid team model, graduated autonomy, planning contract, and execution boundaries. See the [AI Workforce architecture specification](docs/architecture/AI-WORKFORCE-V1-SPEC.md) and [ADR-0009](docs/architecture/adr/0009-hybrid-ai-workforce-graduated-autonomy.md) for the evidence review and design decision.

See [ADR-0010](docs/architecture/adr/0010-immutable-workforce-delegations.md) and [ADR-0011](docs/architecture/adr/0011-workforce-dispatch-contract-bridge.md) for persistent delegation and dispatch contract boundaries.

See [ADR-0012](docs/architecture/adr/0012-hybrid-executor-adapter-registry.md) for the explicit Agent/Worker/Tool adapter contract and registry boundary.

See [ADR-0013](docs/architecture/adr/0013-workforce-context-role-mapping.md) for Workforce role-to-context mapping and digest binding. See [ADR-0014](docs/architecture/adr/0014-append-only-workforce-delegation-lifecycle.md) for append-only delegation lifecycle and trusted-completion gating. See [ADR-0015](docs/architecture/adr/0015-lease-bound-tool-gateway-execution-handoff.md) for the qualified-runtime Tool Gateway execution boundary. See [ADR-0016](docs/architecture/adr/0016-qualified-model-invocation-gateway.md) for provider invocation behind Resource-Aware Inference and Model Egress Broker. See [ADR-0017](docs/architecture/adr/0017-gemini-text-provider-adapter.md) for the generic Gemini text adapter. See [ADR-0018](docs/architecture/adr/0018-independent-provider-adapter-attestation.md) for independent signed adapter qualification.

See [Spec Kit scaffold inventory](docs/implementation/SPEC-KIT-SCAFFOLD-INVENTORY.md) and [ADR-0019](docs/architecture/adr/0019-read-only-spec-kit-scaffold-inventory.md) for the pinned, read-only SDD scaffold inventory and adoption boundary.
