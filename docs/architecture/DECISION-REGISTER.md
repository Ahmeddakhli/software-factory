# Software Factory — Architecture Decision Register

**Baseline:** Blueprint v1.0.0  
**Status:** Owner-approved direction unless marked as an implementation choice  
**Date:** 2026-12-01

This register consolidates decisions accepted by the Factory owner during architecture design. It is not a substitute for the detailed Blueprint or the ADRs.

## A. Product and lifecycle

| ID | Decision | Status |
|---|---|---|
| D-001 | Factory is project-agnostic; TransitX is the first pilot only | Accepted |
| D-002 | MVP success is one real task, independently verified, with Draft PR handoff | Accepted |
| D-003 | Full autonomy including deployment is the long-term goal, not MVP scope | Accepted |
| D-004 | Local-first; cloud execution disabled in MVP | Accepted |
| D-005 | Personal tool first, architected for possible SaaS evolution | Accepted |
| D-006 | Adaptive SDD chooses documentation depth by task size and risk | Accepted |
| D-007 | Balanced mode is default in MVP; autonomy never bypasses policy | Accepted |

## B. Architecture and data

| ID | Decision | Status |
|---|---|---|
| D-010 | Three logical planes: Process & Artifact, Factory Control, Execution | Accepted |
| D-011 | Single-binary modular monolith for MVP | Accepted |
| D-012 | Twelve domain modules with explicit ownership | Accepted |
| D-013 | In-process Commands, Queries, Events, Application Services, Repositories, DTOs | Accepted |
| D-014 | One SQLite database with WAL, foreign keys, transactions, migrations | Accepted |
| D-015 | Large artifacts outside SQLite; content-addressed storage and hash verification | Accepted |
| D-016 | Transactional Outbox; no full Event Sourcing in MVP | Accepted |
| D-017 | Repository interfaces preserve a possible future PostgreSQL migration | Accepted |
| D-018 | No Redis, Kafka, Temporal, DBOS, vector database, or microservices in MVP | Accepted |

## C. Security and execution

| ID | Decision | Status |
|---|---|---|
| D-020 | Network deny-by-default for Workers; controlled egress profiles | Accepted |
| D-021 | Isolated disposable workspace per attempt; no direct Host execution | Accepted |
| D-022 | Factory-owned secrets and separate Model/Project Credential Brokers | Accepted |
| D-023 | Least privilege and task-scoped capabilities | Accepted |
| D-024 | Protected Project Files and independent patch/path validation | Accepted |
| D-025 | Dependencies may be installed inside sandbox; never on host OS | Accepted |
| D-026 | Resource/time/process limits, cancellation, bounded retries | Accepted |
| D-027 | Compact audit metadata, bounded compressed logs, selective artifact retention | Accepted |
| D-028 | External/project content is untrusted and cannot change policy | Accepted |
| D-029 | Risk-based autonomy and action-specific authorization | Accepted |

## D. Orchestration and quality

| ID | Decision | Status |
|---|---|---|
| D-030 | One logical Coordinator | Accepted |
| D-031 | Maximum two concurrent Workers in MVP | Accepted |
| D-032 | DispatchRequest separate from DispatchAttempt | Accepted |
| D-033 | Persistent queue, leases, fencing, idempotency, bounded retry | Accepted |
| D-034 | Lightweight custom SQLite execution engine in MVP | Accepted |
| D-035 | LocalSandboxRuntime first; future runtime adapters possible | Accepted direction; mechanism unqualified |
| D-036 | OpenCode and Aider are candidate Worker adapters; benchmark before default | Accepted |
| D-037 | Ollama local provider candidate; OpenRouter optional | Accepted |
| D-038 | Qualification for Worker/Model before production use | Accepted |
| D-039 | Verification and Review are independent gates | Accepted |
| D-040 | Three automatic repair cycles maximum in MVP | Accepted |
| D-041 | Strict verification cache fingerprint; security checks remain fresh | Accepted |
| D-042 | Three-layer Skills model; Skills cannot grant permissions | Accepted |

## E. Product experience and integrations

| ID | Decision | Status |
|---|---|---|
| D-050 | CLI-first, Arabic/English, JSON output; no MVP dashboard | Accepted |
| D-051 | Supervised, Balanced, Autonomous operating modes | Accepted |
| D-052 | Approval Center with scope, expiry, digest, and revocation | Accepted |
| D-053 | GitHub is first official external integration; App preferred | Accepted |
| D-054 | MCP optional; read-only first; all requests pass through policy | Accepted |
| D-055 | Deployment profiles: Static, SPA, Serverless, Fullstack, Containerized | Accepted |
| D-056 | Progressive deployment: Preview, Staging, then Production | Accepted |
| D-057 | Deployment includes health checks, stop-on-failure, conditional rollback, audit | Accepted |
| D-058 | No automatic merge or deployment in MVP | Accepted |

## F. Implementation choices intentionally open

| ID | Open choice | Required evidence |
|---|---|---|
| O-001 | SQLAlchemy vs direct SQL | Small persistence spike; migrations, typing, transaction and concurrency tests |
| O-002 | Linux sandbox mechanism | Host-specific adversarial security proof suite |
| O-003 | OpenCode vs Aider default | Same-task benchmark, identical base and limits |
| O-004 | Local model baseline | Quality, hardware, latency, privacy, and resource qualification |
| O-005 | UUIDv7 implementation vs UUIDv4 | Supported Python compatibility and library maintenance |
| O-006 | Exact WorkItem/Attempt/Approval transition guards | State transition table and tests |
| O-007 | Backup encryption and key management | Restore drill and threat analysis |
| O-008 | Hosting provider | Cloudflare Pages selected for prebuilt Static/SPA Direct Upload; other profiles still require provider and price/limits review |
| O-009 | GitHub App permissions and webhook allowlist | Least-privilege manifest and integration tests |
| O-010 | Default resource limits | Measurement on target host and safe stress tests |

## O-007 evidence checklist — backup, restore, and rollback

ADR-0009 selects AES-256-GCM for authenticated local full-instance backups, a separate owner-managed 256-bit random key file, SQLite online snapshots, and fresh-directory-only restore. The implementation and automated negative/round-trip tests are present. O-007 remains open until the host-specific recovery drill, offline key-copy verification, RPO/RTO measurement, and retention/deletion policy are evidenced.

The local owner-approval signing key is a separate passphrase-encrypted Ed25519 key file with a pinned public trust-store entry. It is not included in Factory backups; the operator must retain an offline copy and the passphrase separately. This identity is used for deployment approval decisions and does not replace the independent reviewer identity required for SDD.

The following operational and lifecycle questions remain:

1. **Confidentiality and integrity:** authenticated encryption for backup payloads; unique nonce requirements; authenticated metadata; tamper detection; manifest and per-artifact hashes; safe handling of partial or corrupted archives.
2. **Key custody:** owner-only key-file permissions, a separately stored offline recovery copy, rotation/replacement procedure, break-glass ownership, and audit. The current local MVP does not use a KMS/HSM or a separate KEK hierarchy; do not imply one exists.
3. **Rotation and recovery:** key version identifiers in manifests; rewrapping strategy; rotation without rewriting every archive where supported; recovery procedure if a key is unavailable or revoked; tested break-glass ownership and audit.
4. **Scope and isolation:** the current format is full-instance only, not project-scoped. The authenticated manifest binds all included database/artifact paths and digests; project-scoped backup selection and restore remain out of scope.
5. **Restore safety:** restore into a fresh isolated destination first; verify authenticity, schema compatibility, hashes, and required dependencies before activation; never overwrite the active database or workspace as the first restore step.
6. **Rollback boundaries:** application/workspace rollback and database recovery are separate operations. Define consistency points and compatibility checks; do not imply that reverting code automatically reverses external side effects or database migrations.
7. **Retention and deletion:** approved retention classes, expiration, secure deletion expectations, and audit records that do not expose secrets or sensitive payloads.
8. **Operational proof:** disposable-data backup/restore drill, corrupted-ciphertext rejection, wrong-key rejection, missing-key recovery behavior, interrupted-restore behavior, cross-project isolation tests, and documented recovery-time/recovery-point measurements.

Required remaining acceptance evidence: successful host-specific restore drill into a fresh destination, offline recovery-key verification, measured RPO/RTO, and approved retention/deletion policy. Automated tests do not substitute for the operator drill. Until all evidence exists, readiness must continue to report backup/restore and production recovery as unproven.

## Change control

A decision marked Accepted must not be silently changed during implementation. A materially different choice requires a superseding ADR or an explicit Blueprint amendment. Open implementation choices remain open until evidence is collected.
