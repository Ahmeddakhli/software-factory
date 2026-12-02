# SDD Revision-Bound Review Approval

## Decision

Reuse the Factory's existing approval lifecycle for review decisions on immutable
SDD revisions. Do not create a parallel review/approval state machine.

The new approval action is `sdd.artifact.approve`. It is distinct from operation
permissions such as `worker.execute`, `git.merge`, and deployment approvals.

## Exact binding

An SDD approval request must identify all of the following:

- the immutable `revision_id`;
- the revision's exact SHA-256 `artifact_digest`;
- project and WorkItem IDs;
- artifact type and artifact ID;
- revision number.

The service verifies these values against the stored revision in one transaction.
Schema v12 adds an immutable binding row and database trigger that rejects a
binding whose approval action, WorkItem, digest, or scope does not match the
revision. Existing approval rows are copied forward by the migration.

The normal approval lifecycle remains authoritative: request → approve/deny →
revoke/expire. Events remain append-only. Approval decisions include the bound
revision ID and digest in their audit payload.

## No inherited approval

A decision applies only to the revision ID and digest recorded in that approval.
A later revision has a different ID/digest and does not inherit prior decisions.
Earlier approvals remain historical decisions about the earlier revision.

## Separation from execution

`sdd.artifact.approve` is a review decision, not an operation capability.
It cannot be consumed through the one-time operation-approval API and does not
authorize execution, dispatch, model egress, Git operations, deployment, or
WorkItem lifecycle transitions. It does not mark an SDD bundle as ready or
approved automatically.

## Identity limitation

The existing approval subsystem records approval state and append-only events,
but does not authenticate the human behind a CLI invocation or persist a
reviewer identity. The revision's author identity is also caller-asserted.
Therefore an `Approved` status is a recorded Factory decision state, not proof
of a cryptographically authenticated person or independent review. Trusted
reviewer identity and policy-based separation of duties remain future work.

## CLI

Request an approval for one exact revision using
`sf approval request --action sdd.artifact.approve --sdd-revision REVISION_ID`
plus the revision digest and its exact scope fields. Then use the existing
`sf approval approve|deny|revoke` commands with optimistic version checks.
