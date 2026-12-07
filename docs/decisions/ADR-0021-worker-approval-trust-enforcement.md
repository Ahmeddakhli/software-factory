# ADR-0021: Require trusted owner identity for Worker execution approvals

- **Status:** Implemented in dispatch creation; production host identity integration remains a separate prerequisite
- **Date:** 2026-12-07

## Context

The approval service can verify a host-signed, session-bound owner assertion and persist its claims in `approval_decision_principal_bindings`. Until this change, dispatch creation accepted an Approved `worker.execute` record based only on status, digest, expiry, and scope. A caller-asserted local approval could therefore authorize a Worker dispatch.

## Decision

Before a `worker.execute` approval can be consumed by dispatch creation, the store must, inside the same `BEGIN IMMEDIATE` transaction:

1. Require the decision-principal binding for the exact current approval version and `Approved` status.
2. Require the `owner` role and high authentication assurance; do not accept a client-supplied identity label or event payload as proof.
3. Join the binding to the append-only `principal_assertion_consumptions` replay ledger. Require the exact `approval.operation.decide` operation kind, operation ID `<approval-id>:<version>`, and audience `software-factory:approval:<approval-id>:Approved:<version>`.
4. Require the consumed assertion's issuer, subject, and claims digest to match the stored decision binding; require its audience and operation ID to be exact, and its session-binding digest to be present and valid.
5. Reject missing, stale, replayed, caller-asserted, wrong-role, wrong-version, Denied, Revoked, or otherwise mismatched decisions before consuming the approval or creating a dispatch.
6. Keep caller-asserted approvals available for non-authorizing local experiments only. They must not authorize Worker execution.

## Implementation and verification

Implemented in `src/software_factory/dispatch_store.py`. The decision binding and one-time assertion consumption are checked before the approval is marked Consumed or a dispatch attempt is inserted. The decision binding is created only after `TrustedPrincipalAttestationGate` verifies the host-signed assertion, including its allowlisted issuer, independently pinned signer, session audience, authentication context, and configured assurance threshold. Dispatch additionally requires `assurance_level=high`.

Adversarial coverage includes:
- Caller-asserted Approved decisions are rejected without consuming the approval.
- A binding-shaped owner row without its matching assertion-consumption record is rejected.
- Positive dispatch fixtures use ephemeral Ed25519 test identities and a fake host identity gate; no production keys or provider requests are used.

The latest CI run (#2036, commit `79f8276234fbaae132e2a7f48d28edc85fe29729`) passed **1,229 tests** in 129.02 seconds.

## Consequences and remaining boundaries

- The local CLI still produces caller-asserted decisions unless a host identity adapter is explicitly integrated. Such approvals can no longer create Worker dispatches.
- The persisted SQLite ledger is not protection against an attacker with direct write access to the database file or host administrator privileges.
- This ADR closes the dispatch approval-trust gap only. It does not qualify the local sandbox, enable a real Worker, close external-call TOCTOU, or authorize model egress, Git operations, or deployment.
- Do not silently fall back to caller assertion when the identity provider is absent or unavailable.

## Alternatives rejected

- Trusting the interactive CLI prompt or complete approval ID as proof of identity.
- Trusting a caller-provided principal ID without verifying the signed host assertion.
- Checking only that an approval row is Approved, since that does not distinguish caller-asserted from externally attested decisions.
