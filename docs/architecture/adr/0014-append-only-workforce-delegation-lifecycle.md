# ADR-0014: Append-only Workforce Delegation Lifecycle

**Status:** Accepted for lifecycle v1  
**Date:** 2026-12-02

## Context

Workforce plans and delegation envelopes are immutable, but downstream tasks must not become dispatchable merely because their prerequisites were assigned. The Factory already owns dispatch attempts and verification evidence. A Workforce-owned mutable status field or second queue would duplicate lifecycle authority and weaken auditability.

## Decision

1. Keep persisted plan and delegation rows immutable.
2. Add schema v10 append-only delegation lifecycle events.
3. Bind a delegation only to an already-created Factory dispatch attempt whose exact contract digest, task digest, project, WorkItem, WorkItem version, Worker identity, and mapped role match the immutable envelope.
4. Permit one dispatch binding per delegation in v1.
5. Record completion only after the bound attempt has succeeded and a matching trusted verification has passed every acceptance criterion with non-fixture evidence.
6. Derive downstream readiness from recorded trusted completion events for every prerequisite.
7. Keep the existing Dispatch Store and Coordinator as the sole owners of attempt creation, approvals, leases, fencing, and runtime invocation.
8. Keep Agent and Tool invocation separate from process Worker dispatch.
9. Keep live execution disabled until trusted verification and runtime qualification are independently established.

## Consequences

- Delegation history is auditable and append-only.
- Replays of the same binding/completion are idempotent; conflicting bindings/completions fail closed.
- Fixture evidence cannot complete a delegation or release dependents.
- Lifecycle readiness can be inspected without starting processes or creating dispatch attempts.
- The current trusted verifier is not qualified, so the completion API intentionally rejects all fixture evidence and the release gate remains closed until a trusted evidence producer exists.

## Alternatives considered

- Mutate delegation status rows: rejected because persisted envelopes are immutable and mutation erases history.
- Treat dispatch success as task completion: rejected because process success is not independent acceptance verification.
- Treat assignment or a prepared dispatch contract as completion: rejected because neither proves work was executed or verified.
- Allow fixture verification to release dependencies: rejected because fixture evidence is explicitly untrusted.
- Create a Workforce-owned queue: rejected because the Factory Coordinator and Dispatch Store already own dispatch authority.
