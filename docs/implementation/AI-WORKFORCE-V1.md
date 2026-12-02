# AI Workforce Layer v1 — Implementation Notes

**Status:** Planning core implemented; execution intentionally disabled  
**Related:** [Architecture specification](../architecture/AI-WORKFORCE-V1-SPEC.md), [ADR-0009](../architecture/adr/0009-hybrid-ai-workforce-graduated-autonomy.md)

## Implemented

The `software_factory.workforce` module provides:

- `list_roles()`: deterministic provider-neutral built-in role catalogue.
- `ExecutorCandidate`: immutable executor descriptor with role, capability, kind, and qualification digest.
- `plan_workforce(...)`: deterministic team composition, risk-bounded autonomy, qualification-aware assignment, and task DAG generation.
- `WorkforceError`: fail-closed validation errors.

Example:

```python
from software_factory.workforce import plan_workforce

plan = plan_workforce(
    {
        "work_item_id": "work-123",
        "project_id": "transitx",
        "title": "Fix booking validation",
        "description": "Reject invalid booking input.",
        "acceptance_criteria": ["Invalid input is rejected"],
    },
    task_type="bugfix",
    risk="low",
    requested_autonomy="L1",
)

assert plan["team_pattern"] == "hybrid"
assert plan["execution_enabled"] is False
```

To assign executor candidates, the caller must provide a trusted `qualification_verifier`. The verifier receives a role-specific claim containing the executor ID, executor kind, qualification digest, project ID, and WorkItem ID. Only literal `True` accepts the candidate. Without a verifier, candidates remain unassigned.

## Safety properties

- The module has no database, network, process, model-provider, Git, or deployment integration.
- It cannot transition a WorkItem or create/consume approvals.
- It cannot mint capabilities or alter policy.
- Risk clamps requested autonomy to the v1 ceiling.
- Developer, QA, Code Reviewer, Architect, and Security Reviewer independence constraints are enforced.
- Task dependencies are sequential in v1; no parallel dispatch is requested.
- `execution_enabled` and `dispatch_performed` are always false.

## Verification

Run:

```bash
python -m pytest tests/test_workforce.py -q
python -m pytest
```

The GitHub Actions Factory CI workflow runs the full suite on the implementation PR.

## Not implemented yet

- CLI commands and persisted Workforce plans/events.
- Live Agent/Worker adapters or model calls.
- Coordinator dispatch from Workforce plans.
- Multi-agent messaging, dynamic replanning, retries, or concurrency.
- Trusted qualification registry/signature root.
- Runtime isolation qualification and capability-token enforcement.

Do not enable execution by changing the output flags. Execution requires a separate implementation that integrates existing Policy, Approval, Context, Resource-Aware Inference, Tool Gateway, Coordinator, and qualified Runtime boundaries.


## CLI

List roles:

```bash
sf workforce roles
```

Create a JSON input file (inside the current working directory):

```json
{
  "work_item": {
    "work_item_id": "work-123",
    "project_id": "transitx",
    "title": "Fix booking validation",
    "description": "Reject invalid booking input.",
    "acceptance_criteria": ["Invalid input is rejected"]
  },
  "task_type": "bugfix",
  "risk": "low",
  "requested_autonomy": "L1"
}
```

Generate a plan:

```bash
sf workforce plan --file workforce.json
```

The CLI deliberately does not accept executor candidates because it has no configured trusted qualification registry. It therefore produces an unstaffed plan and never dispatches it.


## Persistent delegation v1

The next implementation increment adds immutable plan/delegation persistence in the existing Factory SQLite database (schema v9). It does not introduce a second queue.

Persist only against a registered WorkItem already in Planned or Ready state:

```bash
sf --db ~/.software-factory/factory.sqlite3 workforce plan --file workforce.json --persist
```

The persistence transaction:
- verifies the plan SHA-256 digest and schema boundary;
- checks the registered project, WorkItem, exact current version, and acceptance criteria;
- independently re-runs the trusted qualification verifier for every assigned executor;
- writes an immutable Workforce plan and one immutable delegation envelope per role task;
- appends WorkforcePlanPersisted and WorkforceDelegationPrepared audit events;
- derives Prepared, BlockedUnassigned, or BlockedDependency state from qualification and DAG dependencies.

Assigned executors cannot be persisted without a trusted verifier. The verifier must return literal True for every role-specific claim. The CLI currently has no trusted qualification registry configured and does not accept candidate executors, so CLI-created plans remain unassigned and blocked by design.

Inspect persisted plans:

```bash
sf --db ~/.software-factory/factory.sqlite3 workforce plans --work-item WORK_ITEM_UUID
sf --db ~/.software-factory/factory.sqlite3 workforce show --plan-id PLAN_UUID
```

Plan and delegation records are append-only and immutable. Replanning requires a new WorkItem version or a different plan digest.

### Dispatch boundary

A Prepared delegation is a durable, qualified *proposal*, not an execution authorization. It is not a DispatchRequest and does not create worker.execute approval, a lease, capability tokens, or a Coordinator attempt. The next integration must map role contracts to the existing dispatch schema and obtain existing policy/approval/runtime gates. Do not call a model or worker from this persistence module.


## Dispatch contract bridge v1

The next bridge maps one persisted, ready Worker delegation to the existing Dispatch Contract schema:

```bash
sf --db ~/.software-factory/factory.sqlite3 workforce dispatch-contract --file dispatch-request.json
```

The input file binds plan ID, delegation ID, Worker ID, dispatch/attempt UUIDs, exact policy digest, approval IDs, timestamps, capabilities, limits, and optional immutable workspace descriptor.

The bridge:
- verifies the persisted plan and delegation membership/digests;
- accepts only a Prepared delegation assigned to an executor of kind worker;
- requires worker_id to equal the qualified executor ID;
- maps Workforce roles to the existing planner/implementer/verifier/reviewer dispatch roles;
- validates the result through the existing strict dispatch contract validator.

It prints a validated contract only. It does not persist a dispatch attempt, consume approvals, claim a lease, issue capabilities, invoke a Worker, or start the Coordinator. The normal Dispatch Store remains responsible for consuming exact approvals, and the existing Coordinator remains the sole dispatch authority.

A delegation with dependencies remains BlockedDependency even when its upstream tasks are assigned. Assignment is not task completion; downstream delegation is not released until a future lifecycle integration records verified prerequisite completion.


## Hybrid adapter registry

The module `software_factory.workforce_adapters` defines explicit AgentAdapter, WorkerAdapter, and ToolAdapter contracts plus a metadata-only WorkforceAdapterRegistry.

- Registration requires an immutable ExecutorCandidate and the kind-specific preparation method.
- Executor IDs are unique; lookup can require an expected adapter kind.
- Candidate metadata is returned in deterministic order for the existing Workforce planner.
- Registry description exposes only non-secret metadata and always reports invocation disabled.
- Registration and lookup never call adapter methods.

The registry is an integration seam, not a live provider/CLI/tool plugin loader. Concrete Agent invocation must pass Resource-Aware Inference and Model Egress Broker; Worker execution must pass the dispatch/approval/Coordinator/runtime gates; Tool execution must pass the lease-bound Tool Gateway. No adapter can grant itself capabilities.

## Workforce role context integration

The module `software_factory.workforce_context` maps Workforce roles into the existing Context Builder's approved role filters:

- Product Analyst / Architect → planner
- Developer / Docs Writer → implementer
- QA Engineer → verifier
- Security Reviewer / Code Reviewer → reviewer

The wrapper delegates all project isolation, source trust, role filtering, classification, and byte-budget enforcement to the existing Context Builder. It adds the Workforce role to the context before recomputing the digest, so the context digest binds both the Factory context role and the exact Workforce role. No project files are read and no network request is performed by the wrapper.


## Readiness status

Inspect the current Workforce integration gates without side effects:

```bash
sf workforce status
```

The status command is read-only. It reports planning/persistence/context/contract preparation availability separately from live invocation. Agent invocation remains disabled because provider invocation is not enabled generically; Worker execution remains disabled until G-A/G-B runtime qualification; Tool invocation remains disabled until a lease-bound Tool Gateway execution adapter exists; downstream tasks remain blocked until trusted delegation completion evidence can release dependencies.


## Append-only delegation lifecycle v1

Schema v10 adds an append-only event stream for binding a persisted Worker delegation to an already-created Factory dispatch attempt and recording trusted completion.

Commands:

```bash
sf --db ~/.software-factory/factory.sqlite3 workforce lifecycle --plan-id PLAN_UUID
sf --db ~/.software-factory/factory.sqlite3 workforce bind-attempt \
  --plan-id PLAN_UUID --delegation-id DELEGATION_UUID --attempt-id ATTEMPT_UUID
sf --db ~/.software-factory/factory.sqlite3 workforce complete-delegation \
  --plan-id PLAN_UUID --delegation-id DELEGATION_UUID --verification-id VERIFICATION_UUID
```

The binding operation is deliberately downstream of normal dispatch creation. It accepts only an existing attempt whose contract digest, project, WorkItem, WorkItem version, Worker identity, role mapping, and task digest exactly match the immutable delegation. It creates no approval, attempt, lease, capability, or process.

Completion is accepted only when the bound attempt is Succeeded and the referenced verification is trusted, passing, bound to the same attempt and contract digest, and contains passing non-fixture evidence for every WorkItem acceptance criterion. Fixture verification can never release a dependent task.

The lifecycle view is a projection over immutable plan/delegation rows, append-only lifecycle events, dispatch attempts, and verification evidence. A downstream task is reported ReadyForDispatch only after every declared prerequisite has a recorded trusted completion. The underlying persisted delegation envelope is never updated.

Important current limitation: the trusted verification adapter remains disabled. The lifecycle and rejection gates are implemented, but no dependent task can become trusted-complete until an independently qualified verifier writes trusted evidence. Agent and Tool delegations also remain outside the process-Worker dispatch bridge. Live invocation remains disabled.


## Resource-aware Agent invocation v1

The module `software_factory.workforce_agent_invocation` adds a bounded API for
invoking a prepared Agent delegation through the existing model gateway. It
reloads the authoritative WorkItem from SQLite and builds the role-filtered
context internally through the existing Context Builder; callers supply source
records, not a preassembled context bundle.

Before any model invocation it reloads the plan and delegation from the
Factory database, verifies the immutable plan digest and current WorkItem
version/state, checks the Prepared delegation and exact Agent assignment,
re-runs the trusted Agent qualification verifier, and binds the role-filtered
context to the delegation's project, WorkItem, role, and acceptance criteria.

The role maps to a model task type (for example Product Analyst → analysis,
Architect → design, Developer → code, QA → test). Model selection and provider
qualification remain owned by Resource-Aware Inference and the independent
provider-adapter attestation gate. Remote calls still require the exact
one-time Model Egress Broker approval scoped to the delegation ID and context.

The Agent returns bounded text only. The module does not issue tool
capabilities, dispatch a Worker, start a process, change WorkItem state, or
complete/release a delegation. It appends metadata-only invocation events;
response text is returned to the caller and is not persisted in the audit event.

The implementation is an API seam, not a default-enabled Agent registry or
CLI. The Workforce status remains disabled until trusted executor/model
qualification and provider attestation are configured. Tests use fake local
providers only; no live model request or network access occurs.
