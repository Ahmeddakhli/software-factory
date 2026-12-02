# SDD Artifact Revision Registry v1

## Purpose

The registry records explicit, validated revisions of Factory-owned SDD artifacts
against a registered WorkItem. It complements the existing append-only
`events` stream; it does not introduce a second event store.

## Storage and identity

- SQLite schema v11 adds `sdd_artifact_revisions`.
- Each row stores the canonical JSON artifact, SHA-256 digest, artifact identity,
  project and WorkItem identity, WorkItem version at registration, schema version,
  revision number, previous revision digest, bounded source provenance, and
  caller-asserted actor metadata.
- The database enforces unique revision numbers and content digests within an
  artifact chain and rejects UPDATE and DELETE through triggers.
- Artifact content is stored in the revision table. The shared `events` stream
  receives metadata and digests only, never the document body.
- Revision chains are scoped by WorkItem + artifact type + artifact ID.

## Registration rules

Registration is an explicit API or CLI operation. It validates the artifact
using the existing Factory SDD contracts and any required linked context,
checks that the WorkItem exists and belongs to the artifact's project, and
snapshots the current WorkItem version. The same digest is idempotent even if a
later revision has already been registered.

Actor identity is caller-asserted metadata, not authenticated identity. Source
provenance is restricted to source kind, source reference, and optional SHA-256
digest. No arbitrary notes or source document contents are copied into events.

## Read and verification

- `sf sdd list-revisions` returns metadata only.
- `sf sdd verify-revisions` checks canonical content digests, sequential
  revision numbering, and previous-digest links.
- The Python API can retrieve one stored revision with `get_sdd_revision`.

## Explicit non-goals and safety

Registering a revision does not approve it, update WorkItem status, create an
approval, dispatch a task, issue a capability, invoke a model, or execute project
code. A digest chain provides tamper evidence within the database; it is not a
cryptographic signature, remote transparency log, backup, or protection against
a privileged actor replacing the entire database and its schema. Independent
backup and trusted signing are separate future capabilities.
