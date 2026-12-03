# Trusted reviewer principal attestation (foundation)

## Purpose

This module defines a fail-closed contract for externally attested reviewer identity.
It is a prerequisite for trusted SDD review decisions, not an authentication
provider and not an approval-lifecycle integration.

## Trust model

- A separate identity authority authenticates a human and signs a short-lived
  Ed25519 principal assertion.
- The Factory accepts only public keys pinned out of band in its trust store.
- Independent signer IDs and SHA-256 public-key fingerprints are configured
  separately from the trust store; owner keys cannot be accepted as independent
  reviewer signers.
- Issuer and authentication-context allowlists are explicit.
- Assertions bind subject ID, roles, authentication context, assurance level,
  issuer, issue time and expiry.
- Assertions are valid for at most one hour; the verifier also enforces a
  configurable maximum age and clock-skew bound.
- The verifier returns only minimal claims and a digest. It never returns or
  stores bearer tokens or private key material.

The identity authority and its signing key are external responsibilities. The
Factory must not generate an identity authority key or silently trust a
caller-supplied reviewer ID.

## Current boundary

TrustedPrincipalAttestationGate is not yet wired into sf approval or
service.decide_approval. Existing approval decisions and SDD revision authors
remain caller-asserted. This foundation therefore does not establish
authenticated identity, separation of duties, trusted approval, or delivery
eligibility. The next integration must attest both the revision author and
reviewer, compare their stable issuer/subject identities, persist only minimal
claims plus the claims digest, and require an independent reviewer role.

No schema migration, approval status change, CLI identity claim, execution,
dispatch, model egress, Git operation, deployment, or WorkItem transition is
introduced by this foundation.


## Signing-key lifecycle (trust store schema v2)

Principal identity verification requires trust-store schema v2. Each signer entry
contains an Ed25519 public key, an explicit `active` or `revoked` status, and
timezone-aware `not_before` / `not_after` timestamps. Revoked keys are rejected
immediately; active keys outside their validity window are not eligible. If no
currently active key remains, verification fails closed.

Rotation is an operator-controlled trust update: add the replacement signer ID
and public key plus its independent SHA-256 pin to the verifier configuration,
then mark the old signer revoked in the same reviewed trust-store update. Keep
the old private key out of the Factory repository and never automate private-key
generation or distribution in the application. The trust store is local,
operator-managed configuration; this change does not provide remote revocation
distribution, quorum approval, or cross-host consistency. Existing schema-v1
principal trust stores must be explicitly migrated to v2 before trusted principal
operations can succeed.
