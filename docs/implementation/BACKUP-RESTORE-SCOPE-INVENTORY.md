# Backup and Restore — Repository Scope Inventory

**Status:** Analysis only; O-007 remains open  
**Baseline:** `93a97878f24ef5a4efdafcfad58e8cf12396deef`  
**Purpose:** Record the persistence surfaces that a future backup/restore design must account for. This document does not select cryptography, key custody, storage, retention, or an implementation.

## Confirmed persistence surfaces

### 1. Factory SQLite database

The current database schema is version 17 and uses sequential migrations. Its persistent tables include:

- Project and workflow state: `projects`, `work_items`, `events`.
- Authorization and execution control: `approvals`, `dispatch_attempts`, `capability_tokens`.
- Verification and review evidence: `verification_runs`, `verification_checks`, `review_runs`, `review_findings`.
- Delivery metadata: `delivery_packages`.
- Workforce state: `workforce_plans`, `workforce_delegations`, `workforce_delegation_events`.
- Spec revision and approval provenance: `sdd_artifact_revisions`, `sdd_revision_approval_bindings`, `sdd_revision_principal_bindings`, `sdd_revision_approval_reviewer_bindings`, `sdd_revision_evidence_bindings`.
- Identity replay protection: `principal_assertion_consumptions`.
- Migration tracking: `schema_migrations`.

The schema also contains append-only event records protected by update/delete triggers. A backup/restore design must preserve this integrity property and must not silently discard audit history.

### 2. Content-addressed artifact store

`ArtifactStore` stores non-empty byte artifacts outside SQLite under a SHA-256 content-addressed directory layout (`sha256/<digest-prefix>/<digest>`). It verifies the digest on reads, rejects symlink targets and paths escaping the configured root, and has a default per-artifact size limit.

This is a separate persistence surface from SQLite. A consistent recovery point must account for the relationship between database references and artifact bytes. Restoring only the database can leave missing artifacts; restoring only the artifact directory can leave orphaned bytes. The design must define how a snapshot manifest detects both cases before activation.

### 3. Workspace snapshots and archives

The repository includes workspace snapshot, archive, and safe extraction modules. These support packaging and reconstructing workspace content, but the current inventory does not establish that every workspace snapshot is durable Factory state or that it is included in any backup. Their retention and recovery role must be explicitly classified before implementation.

## Design questions that remain open

1. What exact database and artifact-store roots are included in a backup, and how is a consistent snapshot obtained while writes may occur?
2. Are workspace archives durable records, transient delivery inputs, or reproducible artifacts? Which classes, if any, are retained?
3. Which metadata is authenticated alongside ciphertext (schema version, artifact digests, project identifiers, creation time, key version), and how are metadata substitutions rejected?
4. How are database and artifact-store generations bound into one recovery point?
5. What is the supported restore compatibility policy across schema versions and migrations?
6. How are event append-only guarantees preserved after restore, and how is restored state audited?
7. What happens when a database references an absent artifact, or when an archive contains unreferenced/corrupted artifacts?
8. What are the recovery-time and recovery-point objectives, retention classes, and secure-deletion requirements?

## Explicit non-decisions

This inventory does not choose an encryption algorithm or library, a key-encryption hierarchy, a cloud KMS, an HSM, a password-derived key, an object-storage provider, or a retention duration. It does not authorize writing plaintext backups, generating/storing private keys, uploading backups, or running a restore against a live Factory database.

## Required next evidence

Before implementation, complete the O-007 threat analysis and approve key custody. Then specify a deterministic backup manifest and snapshot consistency protocol. Only after those decisions should implementation begin, with negative tests for wrong keys, tampering, truncation, missing artifacts, cross-project substitution, interrupted restore, and restore into a fresh destination. A disposable-data restore drill must pass before readiness can describe recovery as operationally proven.
