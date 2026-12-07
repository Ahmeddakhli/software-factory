# Dispatch attempt store (experimental)

Schema v4 adds a persistent dispatch-attempt ledger. It builds on the validated contract and approval ledger.

## Creation

`create_dispatch_attempt`:
- Validates the dispatch contract and rejects expired contracts.
- Requires the WorkItem to be in `Ready` at the exact version captured by the contract.
- Verifies each referenced approval belongs to that WorkItem, is for `worker.execute`, is approved and unexpired, and matches the task digest plus project, WorkItem, dispatch, attempt, and policy scope.
- Requires an authenticated owner decision binding for the approval's exact current version, with high assurance and a matching one-time assertion-consumption record whose operation ID and audience bind that approval/version. Caller-asserted approvals cannot authorize dispatch.
- Consumes those approvals and inserts the dispatch attempt in one SQLite transaction.
- Uses `dispatch_id` as the idempotency key. Repeating the same contract returns the existing attempt; reusing the ID with a changed contract digest is rejected.

## Lease and fencing API

The Python service exposes:
- `claim_dispatch_attempt`: claims or reclaims an attempt and returns a random one-time lease token plus a monotonically increasing fencing token.
- `renew_dispatch_lease`: renews a current lease without changing its fencing generation.
- `finish_dispatch_attempt`: records success/failure only with the current worker, lease token, fencing token, and unexpired lease.
- `cancel_dispatch_attempt`: cancels a Created/Running attempt, clears the lease, and increments the fencing token.
- `get_dispatch_attempt` / `list_dispatch_attempts`: inspect records without exposing the stored lease-token hash.

Lease tokens are stored only as SHA-256 hashes. Reclaiming an expired lease increments the fencing token, invalidating the previous worker. Concurrent claims and approval consumption are serialized with SQLite `BEGIN IMMEDIATE`.

## CLI

```bash
sf dispatch create --file <dispatch-contract.json>
sf dispatch list --work-item <work-item-uuid>
sf dispatch cancel --attempt-id <attempt-uuid> --reason "Owner cancelled"
```

Claim/renew/finish are service APIs, not CLI commands, so bearer lease tokens are not casually printed into terminal history. The Worker runtime adapter will call these APIs directly.

## Enforcement boundaries

This store does not start a process or execute the contract. It does not make Codespaces a sandbox, enforce OS-level filesystem/network restrictions, recompute task/policy digests from authoritative source, or protect the SQLite database from direct host-level writes. It is an orchestration ledger and dispatch-authorization gate, not a complete host security boundary.

Before a real Worker is enabled, the runtime must enforce the contract in a qualified sandbox, and every filesystem/process/network/model operation must pass through the Tool Gateway. Cancellation/fencing must be wired to process termination and cleanup. The current Codespaces namespace preflight remains unqualified.
