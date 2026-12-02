# SDD revision author identity binding

Schema v13 adds an append-only identity binding alongside the immutable SDD revision.
When a caller supplies both a principal assertion and a configured
TrustedPrincipalAttestationGate, registration verifies the signed assertion,
requires the attested subject to equal the revision's recorded actor ID, and
requires the asserted role to match the requested author role.

Only minimal claims are persisted: issuer, subject, roles, authentication
context, assurance, signer ID, and canonical claims digest. The signature and
bearer credentials are not persisted. The event stream contains the identity
kind and claims digest only.

Legacy registrations remain explicitly `caller_asserted`; they are not
upgraded retroactively. A principal assertion without a gate, or a gate without
an assertion, is rejected. The gate and out-of-band trust configuration must
come from a trusted host integration; CLI-supplied actor strings are not
authentication.

This step establishes authenticated author provenance only. Reviewer identity,
separation-of-duties enforcement, approval binding to reviewer claims, and
verification-evidence review remain subsequent work. No approval, dispatch,
execution, model egress, or WorkItem transition occurs.
