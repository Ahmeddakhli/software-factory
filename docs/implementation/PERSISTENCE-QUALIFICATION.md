# Persistence Qualification — Current Evidence

**Scope:** SQLite control-plane persistence and dispatch-attempt storage.  
**Current schema:** v17.  
**Status:** Strong automated regression coverage for the tested paths; not a production-readiness claim.

## Evidence exercised in the repository test suite

The current implementation and tests cover:

- Project and WorkItem creation with transactional event append.
- Rollback when event append fails.
- Append-only event update/delete protection.
- Project-scoped WorkItem listing and duplicate project rejection.
- Versioned schema migrations, migration-once behavior, rejection of a newer unsupported schema, and preservation of existing records across migrations.
- Interrupted migration recovery: a deliberately failing v17 migration rolls back both its DDL and schema-version update; the original migration can then be applied successfully.
- Concurrent project and WorkItem writes from independent threads, with corresponding event records.
- Optimistic concurrency for WorkItem lifecycle transitions using expected versions; stale concurrent writers are rejected.
- SQLite writer lock timeout under a deliberately held `BEGIN IMMEDIATE` lock; the competing write fails after the configured five-second busy timeout without leaving a partial project record.
- Idempotent dispatch-attempt creation for an identical contract; reusing the same attempt identity with a changed contract/workspace digest is rejected as an idempotency conflict.
- Exact approval consumption, lease ownership, fencing, and cancellation behavior in the dispatch and coordinator test suites.

Relevant regression suites include `tests/test_persistence.py`, `tests/test_dispatch_store.py`, and the Coordinator/lease/Workforce lifecycle tests. Always check CI against the exact commit being evaluated; this document is not a live CI status feed.

## Still outstanding

- Event replay semantics: events are append-only audit records, but there is no general event reducer/replay contract. The accepted MVP direction is a transactional outbox, not full Event Sourcing.
- Broader idempotency contracts for every command/request type; the current evidence above is specifically for dispatch-attempt creation and its immutable contract.
- Backup encryption, restore drill, key-loss procedure, retention policy, and access-control review (O-007).
- Stress/resource measurements on the intended local Linux host (O-010).
- Production operational qualification, including host durability assumptions, filesystem behavior, monitoring, and recovery under real workload.

## Safe next sequence

1. Keep the tested SQLite transaction, migration, lock-timeout, and dispatch-idempotency behavior covered by CI.
2. Resolve O-007 through a documented threat analysis and owner-approved backup/key strategy before implementing backup/restore commands.
3. Measure CPU, RAM, disk, process, and concurrency limits on the intended target host before qualifying Worker concurrency.
4. Keep Worker execution disabled until the separate G-A/G-B proof and integration gates pass.

Do not infer that event replay, encrypted backup, restore readiness, or production durability exists merely because SQLite WAL and transactional writes are present.

No production data, project application repository, model provider, or Worker is used by the persistence regression tests described here.
