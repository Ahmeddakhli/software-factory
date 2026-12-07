# ADR-0021: Require trusted owner identity for Worker execution approvals

- **Status:** Proposed; enforcement is not implemented
- **Date:** 2026-12-07
- **Context:** The approval service can verify a host-signed, session-bound owner assertion and persist its claims in `approval_decision_principal_bindings`. However, dispatch creation currently accepts an Approved `worker.execute` record based on status, digest, expiry, and scope without requiring the corresponding trusted decision binding. The caller-asserted local CLI path can therefore still satisfy the dispatch approval lookup in experimental workflows.

## Decision

Before a `worker.execute` approval can be consumed by dispatch creation:

1. In the same `BEGIN IMMEDIATE` transaction, require exactly one decision-principal binding for the approval's current version and Approved status.
2. Require the binding to originate from the configured trusted host identity gate and to carry the required owner role and acceptable authentication assurance. Do not accept a client-supplied identity label or an event payload as proof.
3. Require the trusted assertion audience to bind the exact approval ID, decision, next version, and session; preserve the existing one-time assertion/replay ledger.
4. Reject missing, stale, replayed, wrong-role, wrong-issuer, wrong-version, Denied, Revoked, or otherwise mismatched bindings before consuming the approval or creating the dispatch.
5. Keep caller-asserted approvals usable only for explicitly non-authorizing local experiments; they must not authorize Worker execution or remote egress.
6. Add adversarial tests for all rejection cases and positive tests using ephemeral test keys and a fake host identity provider. No production keys or real provider requests belong in CI.

## Consequences

- Existing tests and local workflows that use `service.decide_approval(...)` without a trusted identity will need to be classified as non-authorizing unit fixtures or upgraded to use the test identity gate.
- Do not silently fall back to caller assertion when the identity provider is absent or unavailable.
- Until this ADR is implemented and its tests pass, the Worker approval gate remains NOT READY.

## Alternatives rejected

- Trusting the interactive CLI prompt or complete approval ID as proof of identity.
- Trusting a caller-provided principal ID without verifying the signed host assertion.
- Checking only that an approval row is Approved, since that does not distinguish caller-asserted from externally attested decisions.
