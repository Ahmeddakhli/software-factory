# Final delivery and Draft PR handoff (T-016)

## Immutable artifacts

The ArtifactStore stores non-empty byte artifacts under a SHA-256 content-addressed path:

\`<root>/sha256/<digest-prefix>/<digest>\`

Writes use a temporary file and atomic rename. Existing artifacts are verified before reuse; reads verify the digest and configured size limit. The default maximum is 25 MiB. Artifacts are stored outside SQLite.

## Delivery prerequisites

\`sf delivery prepare\` fails closed unless all of the following are true:
- The WorkItem is in \`InReview\`.
- The dispatch attempt is Succeeded for that WorkItem.
- A trusted Passed verification is tied to the same dispatch contract and the exact Verifying → InReview transition.
- A trusted Accepted review is tied to that verification, dispatch, current WorkItem version, and the exact patch artifact digest.
- The patch artifact exists in the configured ArtifactStore and passes SHA-256 integrity verification.
- The project repository is a validated \`owner/name\` value.

Preparation is idempotent for the same review, artifact digest, and base branch. It creates a delivery package and a Pending \`git.push\` approval in one SQLite transaction. The approval is scoped to one delivery ID, artifact digest, repository, base branch, and proposed branch; it cannot authorize arbitrary pushes.

## Owner approval

The owner must approve the exact approval ID using the existing approval command:

\`\`\`bash
sf approval approve --id <approval-id> --expected-version 0
sf delivery authorize --id <delivery-id> --approval-id <approval-id> --artifact-root ~/.software-factory/artifacts
\`\`\`

Authorization re-verifies the artifact bytes, WorkItem version/state, successful dispatch, trusted verification, trusted review, action, package digest, exact scope, status, and expiry. It then consumes the approval and marks the package Authorized in one transaction. If the WorkItem or evidence became stale, the package is cancelled and any pending/approved permission is revoked. Repeated authorization of the same package and approval is idempotent.

## Draft PR payload

\`\`\`bash
sf delivery payload --id <delivery-id>
\`\`\`

This emits the proposed repository, base/head branches, title, and evidence-linked body only after owner authorization.

## External handoff boundary

The GitHub Draft PR creation adapter is deliberately disabled. No branch is pushed and no external PR is created by this feature. A Factory-owned least-privilege GitHub App credential broker, protected push boundary, and artifact re-verification at handoff are still required. Merge and deployment remain disabled.

## CLI

\`\`\`bash
sf artifact put --file <patch.diff>
sf artifact verify --digest <sha256>
sf delivery prepare --work-item <id> --attempt-id <id> --verification-id <id> --review-id <id> --artifact-digest <sha256> --base-branch main
sf delivery show --id <delivery-id>
sf delivery status
\`\`\`

The default artifact root is \`~/.software-factory/artifacts\`; pass \`--root\` to artifact commands or \`--artifact-root\` to delivery preparation to select another location.
