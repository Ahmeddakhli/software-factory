# ADR-0019: Read-only Spec Kit scaffold inventory

**Status:** Accepted for scaffold inventory v1  
**Date:** 2026-12-02

## Context

The disposable Spec Kit v1.4.5 spike demonstrated pinned CLI installation and headless
scaffold generation. It did not review or qualify every generated skill, script, template,
or workflow. Bulk-importing those files would expand the Factory's executable and policy
surface without review.

## Decision

1. Pin Spec Kit to version 1.4.5 and upstream commit
   `6ba8beefff8d6408cadd62038e92d459093e33a8`.
2. Add a read-only inventory API that hashes a bounded scaffold tree.
3. Classify only known Constitution/templates as Factory-review candidates and known
   integration/workflow metadata as metadata-review candidates.
4. Exclude generated skills, scripts, and all unknown files from adoption.
5. Mark every inventory entry `adopted=false`; no import or execution is performed.
6. Reject symlink roots, files, and directories; enforce file-count and byte limits.
7. Treat source version/commit as caller-supplied provenance claims, not verified proof.
8. Keep any future adoption/import flow separate and explicitly reviewed.

## Consequences

- The Factory can preserve a reproducible digest inventory of Spec Kit output.
- Generated instructions and scripts remain untrusted data and are not executed.
- The adapter has no runtime, network, subprocess, or project-write authority.
- This work is independent of the deferred G-A/G-B runtime qualification.

## Alternatives considered

- Copy all generated files into projects: rejected due to unreviewed executable instructions.
- Run generated scripts during inventory: rejected because inventory must be read-only.
- Trust a caller-provided version string as provenance proof: rejected; it is recorded as an
  unverified claim only.
