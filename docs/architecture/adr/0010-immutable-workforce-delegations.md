# ADR-0010: Immutable Workforce Plans and Delegation Envelopes

**Status:** Accepted for Workforce delegation v1  
**Date:** 2026-12-02

## Context

Workforce v1 creates a deterministic role-based task plan but does not persist it. The Factory already owns WorkItems, append-only events, policy, approvals, dispatch attempts, leases, and runtime qualification. Delegation needs durable traceability without creating a second queue or bypassing those authorities.

A plan digest proves content consistency, not executor identity or qualification. Assignment evidence must therefore be rechecked at the persistence boundary.

## Decision

1. Persist Workforce plans and per-role delegation envelopes in the existing SQLite control-plane database.
2. Bind every plan to the registered project, WorkItem, and exact WorkItem version.
3. Require the WorkItem to be in Planned or Ready state; do not transition it as a side effect.
4. Persist immutable plan/task JSON, SHA-256 digests, deterministic UUIDv5 identities, and append-only Factory events in one transaction.
5. Re-run a trusted qualification verifier at persistence time for every assigned executor. Only literal True accepts; missing or failed verification aborts the entire persistence operation.
6. Store unassigned roles as BlockedUnassigned. Store only dependency-free assigned tasks as Prepared. Any task with prerequisites remains BlockedDependency until a later lifecycle integration records verified prerequisite completion.
7. Expose read-only CLI commands for listing and showing plans.
8. Keep all delegation envelopes non-executable. Persistence must not create approvals, dispatch attempts, leases, capability tokens, model calls, process executions, Git actions, or deployments.

## Alternatives considered

- Create a separate Workforce queue: rejected because it duplicates Coordinator ownership and creates competing state.
- Write WorkItems for each role: deferred; the current WorkItem lifecycle is project-level and dispatch schema is worker-oriented. Role tasks remain immutable delegation envelopes until an explicit mapping design is approved.
- Trust the plan's qualification_checks field: rejected because a caller can forge a plan and recompute its digest.
- Persist without a registered WorkItem/version check: rejected because plans could become detached from authoritative project state.
- Immediately dispatch every prepared envelope: rejected because runtime isolation, action-specific approval, Worker qualification, and dispatch contract mapping remain separate gates.

## Consequences

Positive:
- Delegation plans are durable, deterministic, replay-safe, and auditable.
- Every delegation is bound to one immutable parent WorkItem version.
- Qualification is independently rechecked at the persistence boundary.
- Existing Factory database, events, and authority boundaries are reused.

Negative:
- Persisted plans cannot be edited; a changed plan requires a new WorkItem version or digest.
- A trusted qualification verifier must be supplied for assigned executors.
- Delegations remain prepared metadata and are not dispatched.
- No live Agent/Worker adapter is invoked in this milestone.

## Follow-up

- Define authenticated qualification attestations and a trust root.
- Map Workforce role contracts to existing dispatch roles without widening capabilities.
- Add a Coordinator-owned delegation scheduler only after sandbox and approval gates pass.
- Add real Agent/Worker adapters behind explicit provider and runtime contracts.


## Dispatch bridge follow-up

A separate Workforce-to-Dispatch bridge may prepare and validate an existing-schema dispatch contract for a Prepared delegation assigned to a Worker adapter. It verifies plan/delegation digests and membership, maps the Workforce role to the existing dispatch role, and binds the exact Worker identity. It only returns a validated contract; the Dispatch Store still consumes exact approvals and the Coordinator remains the sole dispatch authority. Agent and Tool executors are not process Workers and require their own adapters/gateways.
