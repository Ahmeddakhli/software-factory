# SDD verification evidence revision binding

Schema v15 adds one append-only relation from a registered
`verification_evidence` revision to the exact registered specification
revision it is associated with.

Registration uses the existing verification-evidence contract and adds the
explicit `evidence_for_revision_id` argument (CLI:
`sf sdd register-revision --evidence-for-revision REVISION_ID`). The target
must be a specification revision from the same project and WorkItem, with the
same specification artifact ID named by the evidence contract. The binding
stores the evidence digest, specification digest, source Git commit SHA, and
timestamp.

The database trigger rechecks the artifact types, project/WorkItem boundary,
specification ID, both digests, and the source commit before accepting the
binding. The relation is append-only. An evidence revision cannot be rebound
during an idempotent replay; a changed evidence artifact must be registered as
a new revision.

Evidence may still be registered without this relation for compatibility, but
it is reported as `unbound`. Such evidence can be reviewed through the legacy
caller-asserted path, but a trusted reviewer attestation cannot approve it.
Trusted review of verification evidence requires both an externally attested
author, an independent reviewer, and the exact specification-revision binding.

This relation is an explicit provenance association, not proof that the
recorded command actually ran, that project code was executed, or that a
runtime was isolated. The existing evidence contract's fixture/real
classification, output digest, runtime qualification status, and limitations
remain authoritative; a fixture record is never promoted to real evidence by
being linked or reviewed. No execution, approval consumption, dispatch, model
egress, WorkItem transition, or sandbox activation is performed.
