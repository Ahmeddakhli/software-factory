# SDD revision reviewer identity binding

Schema v14 records one append-only reviewer identity outcome for each actual SDD
approval decision version. The record is bound to the approval, exact revision,
artifact digest, and resulting decision status.

A trusted reviewer binding is accepted only when:
- the revision already has an externally attested author binding;
- a host-provided TrustedPrincipalAttestationGate verifies an independent
  signer-pinned assertion for the reviewer;
- the assertion contains the `reviewer` role and satisfies issuer,
  authentication-context, freshness, and assurance policy;
- the reviewer subject differs from the attested author subject.

The author and reviewer signatures are never persisted. Only minimal signed
claims and their digest are stored. Database triggers enforce the exact
approval/revision/digest/status relationship, separation from the attested
author, the reviewer role, and append-only history. For
`verification_evidence` revisions, the database also requires the immutable
evidence-to-specification revision binding before accepting an externally
attested reviewer record; this cannot be bypassed by writing directly to SQLite.

Legacy SDD decisions remain supported for compatibility, but are explicitly
recorded as `caller_asserted` and `trusted_review=false`. A trusted review is
reported only when both the revision author and the decision reviewer have
external attestations and the subjects differ. Old decisions are not upgraded.

The CLI does not accept identity assertions or reviewer IDs. A trusted host
integration must inject the verified gate and the authenticated reviewer
principal into the service call. No approval becomes an executable operation
capability; SDD approval remains a review decision. No dispatch, execution,
WorkItem transition, model egress, or sandbox activation is performed.
