# Persistence Qualification — Current Evidence

**Scope:** SQLite intake/persistence foundation, based on the accepted SQLite/WAL direction.
**Status:** Partial qualification; not a production-readiness claim.

## Evidence currently exercised in GitHub Actions

The test suite covers:

- Project and WorkItem creation with transactional event append.
- Rollback when event append fails.
- Append-only event update/delete protection.
- Project-scoped WorkItem listing.
- Duplicate project rejection.
- Schema migration applied once and rejection of a newer unsupported schema.
- Concurrent project + WorkItem writes from independent threads, with corresponding event records.
- A committed project registration remains readable after the writing subprocess exits immediately after the service call.
- A writer can complete intake after a short-lived competing SQLite writer lock is released.

The latest test run is GitHub Actions on Python 3.12. It passed the package-install and pytest steps.

## Boundaries of this evidence

This is not a complete qualification of O-001/O-006 or the full persistence design.

Still outstanding:

- Busy-lock timeout behavior under a deliberately held writer lock.
- Migration interruption during DDL and recovery from the resulting database state.
- Event replay semantics (no event reducer or replay contract exists yet).
- Idempotency keys and duplicate dispatch/request handling (no dispatch contract exists yet).
- Optimistic concurrency/version fencing (not implemented).
- Backup encryption, restore drill, and key-loss procedure (O-007).
- Stress/resource measurements on the intended local Linux host (O-010).

Do not infer that these capabilities exist merely because SQLite WAL and transactional writes are present.

## Safe next sequence

1. Define public contracts for event replay and idempotency before adding their tests.
2. Add targeted lock-timeout and interrupted-migration tests.
3. Record measured host resource limits before qualifying worker concurrency.
4. Keep worker execution disabled until the separate sandbox proof suite passes.

No production data, project application repository, model provider, or Worker is used by this qualification.