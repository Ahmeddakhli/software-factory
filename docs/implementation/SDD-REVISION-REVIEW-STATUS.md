# SDD revision review status

`sf sdd review-status --revision-id REVISION_ID` is a read-only report over the
existing SDD revision registry, revision-bound approvals, author attestations,
reviewer decision history, and verification-evidence binding.

The report distinguishes:
- `unreviewed`: no approval exists for this revision;
- `pending`: the latest approval is awaiting a decision;
- `approved_untrusted`: the latest approval is approved, but its reviewer
  identity is caller-asserted or otherwise not a trusted independent review;
- `trusted_reviewed`: the latest approval is approved with an externally
  attested reviewer distinct from the externally attested author; for
  verification evidence, the exact specification revision binding must also
  exist;
- `denied`, `revoked`, or `expired`: the latest approval has that status.

The report includes exact revision and artifact digests, author identity kind,
evidence-binding status, reviewer identity kind and subject where attested,
and the approval history. It does not expose signatures or bearer credentials.

This is an inspection aid, not an approval or execution gate. It does not
authenticate a caller, create or change approvals, dispatch work, execute
project code, or establish runtime isolation. Fixture evidence remains fixture
evidence even when linked and reviewed.
