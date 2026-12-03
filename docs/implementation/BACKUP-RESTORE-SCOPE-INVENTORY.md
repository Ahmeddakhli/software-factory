# Backup and Restore — Repository Scope Inventory

**Status:** Encrypted local full-instance backup and fresh-directory restore implemented; operational proof pending  
**Baseline:** schema v19 deployment-ledger and owner-identity branch  
**Purpose:** Record the complete persistence surface and the implemented recovery boundary.

## Confirmed persistence surfaces

### 1. Factory SQLite database

The current database schema is version 19 and contains 24 persistent tables:

- Project and workflow state: projects, work_items, events.
- Authorization and execution control: approvals, dispatch_attempts, capability_tokens.
- Verification and review evidence: verification_runs, verification_checks, review_runs, review_findings.
- Delivery metadata: delivery_packages.
- Workforce state: workforce_plans, workforce_delegations, workforce_delegation_events.
- Spec revision and approval provenance: sdd_artifact_revisions, sdd_revision_approval_bindings, sdd_revision_principal_bindings, sdd_revision_approval_reviewer_bindings, sdd_revision_evidence_bindings, approval_principal_bindings.
- Identity replay protection: principal_assertion_consumptions.
- Deployment lifecycle and promotion audit: deployment_runs.
- Migration tracking: schema_migrations.

The passphrase-encrypted local owner signing key and its public trust store are intentionally outside the SQLite database and ArtifactStore. They are not included in the Factory backup. The operator must keep a separate offline recovery copy of the owner key file and retain the passphrase independently; losing both prevents new trusted deployment approvals.

The schema contains append-only event records and immutable evidence tables protected by update/delete triggers. Backup/restore preserves the database image and schema; restore runs SQLite integrity and foreign-key checks before activating a fresh destination.

### 2. Content-addressed artifact store

ArtifactStore stores non-empty byte artifacts outside SQLite under a SHA-256 content-addressed directory layout (sha256/<digest-prefix>/<digest>). The backup includes the complete verified artifact store. Each artifact is rehashed before backup and each restored path, size, and digest is checked against the authenticated manifest.

A missing, malformed, symlinked, or digest-mismatched artifact aborts backup or restore. Orphan artifacts are preserved rather than silently deleted; garbage collection remains a separately audited operation.

### 3. Workspace snapshots and archives

Workspace snapshot/archive files are not included in the full-instance backup unless they are stored in the ArtifactStore. They are treated as transient build/delivery inputs or reproducible artifacts, not as an additional durable database root. If future code introduces durable workspace state outside the ArtifactStore, the backup scope must be updated before enabling it.

## Implemented recovery protocol

1. Use SQLite's online backup API to create a consistent snapshot including committed WAL state.
2. Verify the database integrity, foreign keys, and schema version.
3. Include every ArtifactStore object and verify its SHA-256 content-addressed path.
4. Create a versioned manifest binding schema version, payload paths, sizes, and SHA-256 digests.
5. Encrypt the complete archive with AES-256-GCM using a fresh 96-bit nonce and a versioned authenticated header.
6. Create a 256-bit random key in a separate owner-only file (POSIX 0600); never place it in the database, archive, workspace, or artifact store.
7. Restore only to a new destination directory. Authenticate ciphertext before parsing, validate archive paths and sizes, verify all manifest entries, check SQLite integrity/foreign keys/schema, and atomically rename the staging directory into place.
8. Never overwrite the active Factory database or run schema migrations automatically during restore.

New backups use uncompressed v2 payloads to make the archive-size limit apply to actual bytes and prevent gzip expansion bombs. Restore remains compatible with authenticated v1 gzip backups.

## Resolved design choices

- Backup scope: full Factory SQLite database plus the complete content-addressed ArtifactStore.
- Consistency: SQLite online backup snapshot; immutable artifacts verified by digest.
- Encryption: AES-256-GCM.
- Key custody: operator-managed 32-byte random key file, separate from the backup and data roots; owner must keep an offline recovery copy.
- Restore: new destination only, integrity checked, atomic activation, no active-state overwrite.
- Size limits: 256 MiB archive payload, 64 MiB database, 25 MiB per artifact, 20,000 artifacts, bounded manifest.
- Legacy compatibility: v1 gzip backups remain restorable; new backups are v2 uncompressed.
- No cloud upload, scheduled backup, automatic retention/deletion, KMS/HSM integration, or project-scoped restore is enabled.

## Operational proof still required

1. On the intended host, create a disposable backup and restore it to a fresh directory.
2. Verify application-level reads and ArtifactStore access from the restored copy.
3. Verify that the offline recovery-key copy is readable and separately stored.
4. Measure backup/restore duration and record RPO/RTO.
5. Approve retention, secure-deletion, and recovery-key rotation procedures.
6. Keep the readiness gate blocked until this evidence is recorded.

Unit and CI tests do not substitute for the host-specific recovery drill.
