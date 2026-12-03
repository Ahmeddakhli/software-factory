# ADR-0009: Authenticated Local Full-Instance Backups

**Status:** Accepted for the local-first implementation; operational qualification remains pending  
**Date:** 2026-12-03  
**Supersedes:** The open implementation choices under O-007 only for the local backup format and local key custody model

## Context

Factory state is split between a SQLite control-plane database and an immutable SHA-256 content-addressed artifact store. A database-only copy can lose referenced artifacts; an artifact-only copy cannot recover workflow, approval, or audit state. The database uses WAL and append-only evidence tables. Backups may later be copied to untrusted/offline storage, so confidentiality and authenticity are both required.

## Decision

1. **Format and cryptography:** Use an authenticated encrypted container with AES-256-GCM through the existing optional `cryptography` security extra. Use a fresh cryptographically random 96-bit nonce per backup and authenticate a fixed versioned format header as associated data. Reject unknown format versions, wrong keys, and all authentication failures before parsing archive content.
2. **Key custody:** A local operator explicitly creates a 32-byte random backup key. Store it in a separate owner-only file (POSIX mode 0600), outside the backup file and artifact store. Never include it in the archive, SQLite, logs, project workspaces, or worker credentials. Never overwrite an existing key file. Keep an offline recovery copy under the owner's physical control. Loss of all key copies means the backup is unrecoverable; there is no password reset or hidden recovery key.
3. **Scope:** Back up the complete local Factory instance, not a single project. Include a consistent SQLite online-backup snapshot and every verified content-addressed artifact. Project-scoped export/restore is explicitly out of scope until isolation and reference-closure semantics are designed.
4. **Consistency:** SQLite's online backup API captures a transactionally consistent database image, including committed WAL state. Artifact objects are immutable and written before their database references are committed. Include and verify all artifacts after the DB snapshot. Any missing, malformed, symlinked, or digest-mismatched artifact aborts the backup. Orphan artifacts are preserved; they are safe and can be garbage-collected only by a separately designed audited process.
5. **Manifest:** Include a versioned manifest inside the encrypted payload, binding the database schema version and every payload path, size, and SHA-256 digest. AES-GCM authenticates the manifest and all payload bytes as one container. Reject duplicate, missing, extra, unsafe, oversized, or digest-mismatched entries.
6. **Restore:** Restore only to a new, empty destination directory. Authenticate the complete ciphertext before archive parsing; validate all entries; restore into a private staging directory; run SQLite integrity and foreign-key checks and verify the declared schema version; then atomically rename staging into place. Never overwrite or migrate the active database as part of restore. Application schema migrations remain a separate, explicit operation after compatibility review.
7. **Limits:** Bound total backup size, database size, artifact count, per-artifact size, and manifest size. The backup implementation is offline and does not upload, schedule, or delete anything.

## Threat model and exclusions

The design protects backup confidentiality and integrity against theft or modification of the backup file when the key remains separate. It detects wrong keys, ciphertext tampering, archive path attacks, artifact substitution, and database corruption before activation.

It does not protect against a compromised host account that can read both the backup and its key, a malicious owner-authorized process, physical compromise of both key copies, ransomware that deletes both backup and key, or availability failure of the storage device. OS credential-store/HSM integration and remote key wrapping may be added later, but are not required for the local MVP.

## Operational qualification still required

- Run the automated negative and round-trip tests on disposable data.
- Perform an operator-led recovery drill to a fresh directory and verify restored database/artifact usability.
- Measure actual backup duration, restore duration, RPO, and RTO on the intended host.
- Verify owner-only key permissions and separately stored recovery copy.
- Confirm backup retention and secure deletion policy before enabling scheduled backups.
- Keep readiness status unproven until the drill and host-specific evidence are recorded.

## Consequences

The format is local-first, vendor-neutral, and requires no cloud KMS or recurring spend. The owner is responsible for safe key custody and offline recovery copies. Backups are full-instance archives; they are not project-level exports and do not automatically roll back external side effects.
