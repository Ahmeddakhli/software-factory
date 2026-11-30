# ADR-0002: SQLite State and Transactional Outbox

**Status:** Accepted  
**Date:** 2026-12-01

## Context

The MVP is a personal, local-first Factory. Durable state is needed for WorkItems, attempts, approvals, leases, events, and audit. A distributed database or broker is not justified.

## Decision

Use one SQLite database with WAL, foreign keys, versioned migrations, short transactions, optimistic concurrency, and a single logical writer coordinator for sensitive state changes. Store large artifacts outside SQLite.

Use a Transactional Outbox: update aggregate state and insert the corresponding event record in the same transaction. Event handlers are idempotent. The event log is not a full Event Sourcing source of truth in MVP.

## Alternatives considered

- **PostgreSQL from day one:** deferred; adds operational requirements without proven need.
- **Separate database per module:** rejected; complicates atomic cross-module use cases.
- **In-memory events only:** rejected; loses recoverability after process failure.
- **Full Event Sourcing:** rejected for MVP due to additional model and migration complexity.

## Consequences

Positive:
- Simple local operation and atomic state/outbox updates.
- Durable event processing and recovery.
- A future repository adapter can support PostgreSQL.

Negative:
- SQLite serializes writes; contention must be managed.
- Cross-module transactions require explicit ownership and coordination.

## Follow-up

Test crash recovery, busy handling, event replay, idempotency, migrations, and concurrency. Keep transactions out of long-running Worker executions.
