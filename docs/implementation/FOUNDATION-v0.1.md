> **Historical milestone document (2026-12-03 clarification):** This page records the original v0.1 foundation and its then-current schema-v3 scope. It is not a current feature inventory or installation guide. The repository has since advanced to SQLite schema v17 and added SDD revision tracking, Workforce planning/persistence/lifecycle, source/workspace controls, Resource-Aware Inference, model egress approvals, verification/review boundaries, delivery handoff preparation, and a unified read-only readiness report. For current installation and safe sample-project instructions, use [Safe first run](SAFE-FIRST-RUN.md). For the authoritative evidence-based status, use [Factory readiness and end-to-end acceptance](FACTORY-READINESS-AND-ACCEPTANCE.md).

# Executable Foundation v0.1

**Status:** Experimental implementation foundation; not the complete Software Factory  
**Runtime:** Python 3.12+  
**Persistence:** SQLite WAL, foreign keys, busy timeout, versioned schema migrations (v3)  
**Execution:** Intake, project metadata, WorkItem lifecycle, and approval ledger; no coding Worker is enabled

## Included behavior

- `sf init` initializes the local Factory database.
- `sf project add` and `sf project list` manage basic project records.
- `sf project validate-manifest` validates strict declarative JSON project manifests.
- `sf project diagnose` reports onboarding blockers, warnings, and informational findings from a manifest only.
- `sf work create` creates a WorkItem for a registered project and requires acceptance criteria.
- `sf work list` lists WorkItems and their lifecycle versions.
- `sf work transition` applies only allowed lifecycle transitions and requires an expected version.
- WorkItem state changes and their append-only domain events are committed atomically.
- Existing schema-v1 WorkItems are preserved by later migrations.
- `sf approval request/approve/deny/revoke/consume/list` manages experimental one-operation approvals bound to a WorkItem, action, SHA-256 digest, exact scope, and expiry.
- Approval state changes and append-only events are committed atomically; consumption is one-time.
- SQLite event records reject update and deletion.

## WorkItem lifecycle

`Created → Clarifying → Specified → Planned → Ready → InProgress → Verifying → InReview → Completed`

- `Blocked` may be entered from active states and resumed at an explicitly selected workflow state.
- `Verifying` and `InReview` may return to `InProgress` for revision.
- `Completed` and `Cancelled` are terminal.
- Every transition uses an expected version to reject stale writers.

## Project manifests

See [Project manifests](PROJECT-MANIFESTS.md). TransitX currently has a verified empty-repository snapshot; its stack, workspace root, and commands remain unknown. Diagnostics are based only on manifest data and do not inspect or execute project source.

## Approval ledger

See [Digest-bound approvals](APPROVALS.md). This ledger is experimental and is not yet a complete authorization system. It does not authenticate the approving person, calculate the digest from source artifacts, or grant runtime capabilities. A future Tool Gateway must independently resolve and recompute the exact artifact digest and scope before acting.

## Install and test

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
python -m pytest
```

## Example

```bash
sf --db ~/.software-factory/factory.sqlite3 init
sf --db ~/.software-factory/factory.sqlite3 project add \
  --id transitx --name TransitX --repository Ahmeddakhli/TransitX
sf --db ~/.software-factory/factory.sqlite3 work create \
  --project transitx \
  --title "Document the current booking flow" \
  --description "Read-only discovery task" \
  --acceptance-criteria "The flow is documented with source references"
sf --db ~/.software-factory/factory.sqlite3 work list --project transitx
```

## Verification and boundaries

Pull-request GitHub Actions run the Python 3.12 test suite. The tests cover CLI behavior, schema migrations, preservation of existing records, transactional rollback, append-only events, lifecycle rules, stale and concurrent updates, approval expiry, exact digest/action/scope matching, single-use consumption, and revocation. Always check the latest run for the exact commit before treating a change as verified.

GitHub CI success does not replace interactive Codespaces verification.

This foundation does **not**:
- Clone, inspect, or execute project source code.
- Start a coding Worker or grant process/filesystem capabilities.
- Invoke local or remote models.
- Install project dependencies.
- Access credentials or secrets.
- Push branches, create Draft PRs in project repositories, merge project code, or deploy.

Worker execution remains disabled until a qualified runtime, isolation proof suite, dispatch controls, Tool Gateway enforcement, and independent verification are implemented. The Codespaces namespace preflight currently reports permission denied; this is an environment limitation, not a successful sandbox qualification.
