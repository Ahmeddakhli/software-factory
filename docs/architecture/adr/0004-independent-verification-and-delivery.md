# ADR-0004: Independent Verification and Evidence-Based Delivery

**Status:** Accepted  
**Date:** 2026-12-01

## Context

A Worker can produce plausible code and inaccurate test claims. A successful coding-agent exit status is not proof of correctness.

## Decision

Separate execution, verification, review, and delivery. Verifier uses a clean independent workspace and runs checks against a patch bound to its base commit, digest, test definition, and environment fingerprint. Review assesses design and risk separately from deterministic checks.

MVP allows at most three automatic repair cycles. Delivery requires integrity checks, acceptance, required verification, review, evidence, and no pending mandatory approval. The normal MVP handoff is a Draft PR, never an automatic merge.

## Alternatives considered

- **Trust Worker test report:** rejected as self-certification.
- **Use a different model as the only independence control:** rejected; model diversity alone does not establish process or evidence independence.
- **Auto-merge on tests passing:** rejected for MVP.

## Consequences

Positive:
- Evidence is reproducible and tied to exact code.
- Clear distinction between correctness checks and quality review.

Negative:
- Verification requires additional runtime resources and orchestration.
- Some tasks may be blocked when reliable tests do not exist.

## Follow-up

Implement patch integrity checks, independent workspace, verification profiles, test-result fingerprinting, review schema, and repair-cycle limits.
