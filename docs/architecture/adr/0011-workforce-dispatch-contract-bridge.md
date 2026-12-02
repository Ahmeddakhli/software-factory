# ADR-0011: Workforce-to-Dispatch Contract Bridge

**Status:** Accepted for dispatch bridge v1  
**Date:** 2026-12-02

## Context

Workforce role tasks are persisted as immutable delegation envelopes. The Factory already has a strict Dispatch Contract, exact worker.execute approvals, a Dispatch Store with idempotency and leases, a Tool Gateway, and a single Coordinator. Creating a second dispatch queue would duplicate authority.

Workforce executors are hybrid: Agents, Workers, and Tools are not interchangeable. The existing dispatch schema v1 is specifically a process-Worker contract.

## Decision

1. Add a pure bridge that converts one persisted Prepared Worker delegation into the existing dispatch contract schema.
2. Verify the persisted plan digest, delegation membership, task digest, WorkItem version, project, and task scope before mapping.
3. Accept only executor_kind=worker and require worker_id to exactly match the qualified executor_id and the existing lowercase slug contract.
4. Map Workforce roles to the existing dispatch roles: analyst/architect to planner, developer/docs writer to implementer, QA to verifier, security/code reviewer to reviewer.
5. Validate the generated payload using the existing strict dispatch validator.
6. Return the contract only. Do not create dispatch attempts, consume approvals, issue leases/capabilities, invoke Workers, or run the Coordinator.
7. Leave Agent execution behind model routing/egress and Tool execution behind the Tool Gateway; neither is treated as a process Worker.
8. Keep dependent tasks BlockedDependency until verified prerequisite completion is recorded by a later lifecycle integration.

## Alternatives considered

- Add a Workforce-owned queue: rejected because Coordinator and Dispatch Store already own queueing and attempts.
- Treat Agent and Tool adapters as Workers: rejected because their trust, invocation, and capability models differ.
- Let Workforce create dispatch attempts directly: rejected because it would bypass the existing approval/dispatch service boundary.
- Map role names by convention without validating persisted records: rejected because it risks stale or cross-plan delegation.
- Dispatch every assigned DAG node immediately: rejected because assignment does not imply dependency completion.

## Consequences

Positive:
- Workforce uses the existing dispatch schema and authority.
- Role mapping is explicit, deterministic, and testable.
- Exact approval consumption remains in Dispatch Store.
- No new execution permissions are granted.

Negative:
- Only process Worker delegations are bridgeable in v1.
- The bridge is a contract preparation step, not an execution workflow.
- Downstream tasks need a verified completion lifecycle before becoming ready.

## Follow-up

- Add an authenticated qualification trust root and adapter inventory.
- Integrate approval lookup/creation using existing policy and Approval services.
- Add a Coordinator-owned state machine that releases dependencies only after trusted verification/review.
- Implement concrete Worker adapters only behind qualified runtimes.
- Implement Agent adapters through Resource-Aware Inference and Model Egress Broker.
- Implement Tool adapters through Tool Gateway capabilities.
