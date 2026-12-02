# ADR-0018: Independent Provider Adapter Attestation

**Status:** Accepted for adapter qualification v1  
**Date:** 2026-12-02

## Context

The model invocation gateway requires an injected adapter-qualification verifier. A caller-supplied boolean or a provider descriptor alone is not proof that the adapter code is the reviewed implementation. Provider adapter identity must be bound to a trusted code digest and independently reviewed capability manifest.

## Decision

1. Add a signed provider adapter manifest binding provider ID, adapter SHA-256 digest, model allowlist, locality, terms version, eligible classifications, source-code permission, and validity window.
2. Verify Ed25519 signatures using the existing Factory pinned trust-store format.
3. Require an out-of-band independent signer ID and public-key fingerprint pin.
4. Explicitly reject owner approval keys as independent adapter reviewers.
5. Require exact manifest/claim matching, canonical manifest digest, signature digest, and a bounded timezone-aware expiry.
6. Load manifests without following symlinks; reject duplicate JSON keys, oversized files, unsafe permissions, and untrusted ownership.
7. Expose the gate as a callable qualification verifier for the generic model invocation gateway.
8. Do not generate trust keys or approve manifests automatically.

## Consequences

- Model adapter qualification is cryptographically verifiable and separate from model candidate qualification.
- A manifest cannot authorize another model, provider, terms version, data classification, or source-code capability.
- A compromised owner approval key cannot independently qualify provider adapter code.
- The gate remains unavailable until an independent reviewer public key and signed manifest are provisioned out of band.
- Fake-key CI proves signature and binding checks only; it does not establish a production trust root.

## Alternatives considered

- Trust adapter self-reported metadata: rejected because it is not evidence.
- Let the owner approval key qualify adapter code: rejected because approval and independent review must remain separate.
- Automatically trust repository code hashes: rejected because code presence is not independent review.
- Generate reviewer keys inside the Factory: rejected because trust must be provisioned out of band.
