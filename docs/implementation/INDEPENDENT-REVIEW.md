# Independent review evidence (T-015)

Schema v6 adds append-only review runs and structured findings.

## Review prerequisites

A review fixture can be recorded only when:
- The dispatch attempt is Succeeded.
- The WorkItem is InReview.
- A trusted Passed verification exists for the same WorkItem and dispatch contract.
- The WorkItem entered InReview directly from Verifying at the version captured by that verification.
- The reviewer ID differs from the Worker ID in the dispatch contract.

This preserves the verification result across the single Verifying → InReview lifecycle transition without allowing unrelated WorkItem changes to reuse stale evidence.

## Read-only review record

The review record binds:
- WorkItem and dispatch attempt IDs.
- Trusted verification ID.
- Dispatch contract digest and patch digest.
- Worker ID and distinct reviewer ID.
- Reviewer kind and trust status.
- Derived outcome and structured findings.

Finding paths must be repository-relative POSIX paths; absolute paths and traversal are rejected. Findings include severity, category, optional line range, title, and description. A blocker derives `Blocked`; a warning derives `ChangesRequested`; otherwise the review derives `Accepted`.

Fixture reviews are always `reviewer_kind=fixture` and `trusted=0`. They do not open the delivery gate. Review runs and findings are append-only.

## CLI

```bash
sf review fixture --attempt-id <attempt-uuid> --reviewer-id <reviewer-id> --patch-digest <sha256> --file <review.json>
sf review list --work-item <work-item-uuid>
sf review gate --work-item <work-item-uuid>
sf review status
```

The fixture file has exactly two top-level fields:

```json
{
  "summary": "Fixture-only review summary",
  "findings": []
}
```

## Trust boundary

`TrustedReadOnlyReviewAdapter` is disabled until a reviewer runtime with read-only project access and a protected evidence channel is qualified. This PR does not inspect a real patch, invoke a model, modify project files, or establish a real independent review. A supplied patch digest is metadata only; the future artifact layer must verify it against an immutable patch artifact.

Final delivery authorization remains unimplemented and must combine trusted verification, trusted review, artifact integrity, and owner policy.
