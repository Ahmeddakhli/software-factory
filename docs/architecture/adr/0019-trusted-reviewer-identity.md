# ADR-0019: Externally Attested Reviewer Identity

**Status:** Accepted (identity contract only; lifecycle integration pending)  
**Date:** 2026-12-02

## Context

SDD revision approvals are digest-bound, but the approval CLI does not
authenticate its caller. SDD revision author IDs and roles are also
caller-asserted. Comparing those strings would provide only a spoofable
self-review check, not trusted separation of duties.

## Decision

Define a separate principal-attestation contract based on short-lived,
externally signed Ed25519 assertions. The Factory pins public keys out of band,
allowlists issuers and authentication contexts, rejects owner signers as
independent reviewers, and requires explicit role and assurance claims.

The signed assertion binds issuer, stable subject ID, roles, authentication
context, assurance level, issue time and expiry. Verification returns minimal
claims and a canonical claims digest; bearer credentials and private keys are
never persisted.

## Consequences

- This is a verification primitive only; it does not authenticate users itself.
- No current approval is upgraded to trusted by this ADR.
- The next integration must attest both artifact author and reviewer, enforce
  role authorization and subject inequality, and persist the resulting identity
  provenance with the exact revision-bound approval.
- Until that integration and a real identity authority exist, SDD approval
  identity remains unverified and cannot authorize execution or delivery.
