# Trusted host identity integration boundary

## Scope

The `TrustedHostIdentity` adapter is a provider-neutral application boundary.
It derives author and reviewer subjects from a signed principal assertion
obtained from a request-scoped host adapter, then delegates to the existing
revision and approval services. Callers of this boundary do not supply
`actor_id` or `reviewer_id` strings.

## Trust requirements

A production host must:
- obtain the assertion from its already-authenticated, request-scoped session;
- ensure the source cannot return an assertion for a different browser/user
  session or a stale cached principal;
- configure `TrustedPrincipalAttestationGate` with independently pinned
  Ed25519 signer keys, allowlisted issuers and authentication contexts;
- keep trust-store access and gate construction in trusted host composition,
  never in project code, CLI flags, or untrusted task payloads;
- request `product_owner` (or the configured author role) for revision
  registration and `reviewer` for SDD approval decisions;
- fail closed when no source, assertion, trust store, or valid signature exists.

The signed subject is initially read only to select the expected subject for
signature verification. It becomes authoritative only after the gate verifies
the signature, signer pin, issuer, role, assurance, freshness, and context.

## Deliberate limitations

This change does not integrate an identity vendor, implement login/session
management, or configure production keys. The test source is a test double,
not evidence of a production identity provider. No default host adapter is
installed or enabled. Existing lower-level service functions remain available
for internal migrations and legacy caller-asserted workflows; those records
remain untrusted.

No CLI identity flags, approval execution, dispatch, model egress, or sandbox
activation are added. A trusted review remains a review decision only.
