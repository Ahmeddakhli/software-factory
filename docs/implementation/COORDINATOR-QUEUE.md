# Single-Worker Coordinator and Dispatch Queue

The Coordinator adds a small Factory-owned queue loop over persistent dispatch attempts. It processes at most one queued attempt per call and delegates execution to RuntimeSupervisor.

## Queue semantics

- The next Created attempt for a Worker is selected by `created_at`, then `attempt_id`.
- Queue selection and lease claim happen in one SQLite `BEGIN IMMEDIATE` transaction.
- A Worker ID may have only one Running attempt at a time, including attempts with an expired lease until the Coordinator reclaims or expires them.
- A live lease returns `Busy`; an expired lease is reclaimed with a new random token and incremented fencing token.
- A contract that has expired is marked Expired before another queued attempt is considered.
- The Coordinator processes no more than one attempt per invocation. It does not automatically retry failures or create additional Workers.

## Fixture-only command

The current CLI uses deterministic fixture results only; it does not execute project commands:

```bash
sf coordinator status
sf coordinator run-next \
  --worker-id implementer-01 \
  --fixture-id unit-tests \
  --fixtures-file fixtures.json
```

Fixture JSON is a mapping from fixture ID to a bounded result:

```json
{
  "unit-tests": {
    "exit_code": 0,
    "stdout": "fixture checks passed",
    "stderr": "",
    "artifacts": []
  }
}
```

The CLI validates the fixture shape and passes the selected result to FixtureRuntime. Fixture output is not evidence that project code or tests were run.

## Runtime boundary

- `Coordinator` and `RuntimeSupervisor` use the persistent lease/fencing ledger.
- `FixtureRuntime` is the only currently qualified adapter in this path.
- `LocalSandboxRuntime` still fails before a queue item is claimed.
- No Worker process, shell, model, network request, project file, Git push, Draft PR, merge, or deployment is invoked.

## Concurrency

The dispatch store enforces a global maximum of **one Running attempt** across all Worker IDs. The check and claim share the same SQLite `BEGIN IMMEDIATE` transaction, so concurrent Coordinator processes cannot claim different Worker IDs beyond the cap.

- A second Worker receives `Busy` while another attempt is Running.
- Direct claim calls fail closed with a concurrency-limit error when another attempt owns the slot.
- An expired lease belonging to another Worker still occupies the global slot until that Worker reclaims/finishes it or an explicit recovery operation changes its state. This avoids silently allowing overlapping execution after lease expiry.
- The Coordinator does not automatically spawn Workers or retry failures.
- Increasing the cap above one requires sandbox qualification, resource measurements, and file-conflict controls.
