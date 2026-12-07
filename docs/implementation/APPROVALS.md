# Digest-bound approvals (experimental)

Schema v3 adds a local approval ledger for sensitive, one-operation requests.

## Bound fields

Each request is bound to:
- One WorkItem.
- One allowlisted action: `worker.execute`, `model.remote`, `git.push`, `git.merge`, `deploy.preview`, `deploy.staging`, or `deploy.production`.
- One lowercase SHA-256 digest.
- One exact, non-wildcard scope containing matching `project_id` and `work_item_id`.
- An expiry time (60 seconds to 24 hours).

An approval can be approved or denied once, revoked before consumption, and consumed once. Digest, action, and scope must match exactly. A changed artifact must receive a new digest and a new approval. All state changes and append-only events share one SQLite transaction. Version checks and serialized writers prevent stale decisions and concurrent double consumption.

## CLI

Request an approval:

```bash
sf approval request \
  --work-item <work-item-uuid> \
  --action worker.execute \
  --digest <sha256-of-exact-immutable-input> \
  --scope project_id=transitx \
  --scope work_item_id=<work-item-uuid> \
  --scope attempt_id=attempt-001 \
  --ttl-seconds 600
```

Approve or deny a pending request through the local experimental caller-asserted path (new requests start at version 0):

```bash
sf approval approve --id <approval-uuid> --expected-version 0 --allow-caller-asserted-local
sf approval deny --id <approval-uuid> --expected-version 0 --allow-caller-asserted-local
```

Revoke a pending or approved request using its current version:

```bash
sf approval revoke --id <approval-uuid> --expected-version 1 --allow-caller-asserted-local
```

The local path is disabled by default. The explicit flag is for isolated local experiments only; the CLI still requires an interactive terminal and typing the complete approval ID. It does not authenticate the human.

Consume the approval for the exact operation:

```bash
sf approval consume \
  --id <approval-uuid> \
  --action worker.execute \
  --digest <same-sha256> \
  --scope project_id=transitx \
  --scope work_item_id=<work-item-uuid> \
  --scope attempt_id=attempt-001
```

List approval records:

```bash
sf approval list --work-item <work-item-uuid>
```

## Security boundary and limitations

This is an experimental persistence and authorization mechanism, not a complete production identity system:
- The local caller-asserted CLI decision path is disabled by default and requires the explicit `--allow-caller-asserted-local` experimental flag. It still does not authenticate the human who ran the command.
- It does not compute the digest from a Git tree, patch, or artifact. The caller must supply a digest from the exact immutable input, and a future Tool Gateway must independently recompute and compare it.
- It does not itself grant a Worker filesystem, process, model, GitHub, or deployment capability.
- It does not protect the SQLite file from a host administrator or a process with direct write access.
- Never place credentials, tokens, passwords, or secret values in approval scope.

## Trusted owner identity for operation approvals

Generic operation approvals can be decided through `TrustedHostIdentity.decide_operation_approval`. The host must provide a signed, session-bound assertion with the `owner` role and an audience bound to the exact approval ID, decision, and next version:

`software-factory:approval:<approval-id>:<Approved|Denied|Revoked>:<next-version>`

The Factory verifies the assertion, consumes its assertion ID in the persistent replay ledger, and records an append-only `approval_decision_principal_bindings` row in the same transaction as the approval state/event update. The existing CLI path remains explicitly caller-asserted; it must not be treated as production human authentication. SDD artifact approvals continue to use the distinct reviewer path and author/reviewer separation.

## Worker-dispatch enforcement (2026-12-07)

`create_dispatch_attempt` now rejects caller-asserted `worker.execute` approvals. Inside the same `BEGIN IMMEDIATE` transaction and before consuming the approval, it requires:

- A decision-principal binding for the exact current approval version and `Approved` status.
- The `owner` role, non-empty trusted principal metadata, and `high` assurance.
- A matching append-only `principal_assertion_consumptions` row for operation kind `approval.operation.decide`, exact operation ID `<approval-id>:<version>`, and exact Approved audience for that version.
- Matching issuer, subject, claims digest, and session-binding evidence.

A caller-asserted approval can still be recorded for a local experiment, but it cannot create a Worker dispatch. A binding-shaped database row without the matching one-time assertion-consumption record is also rejected.

The tests use ephemeral Ed25519 keys and a fake identity gate. CI run #2036 on commit `79f8276234fbaae132e2a7f48d28edc85fe29729` passed **1,229 tests**.

**Remaining readiness limits:** no production host identity provider is wired into the CLI; no real Worker is enabled; the local sandbox remains unqualified; and the SQLite file is not protected against direct writes by a host administrator. This change closes the dispatch approval-trust gap, not the wider execution-readiness gate.
