# Executable Foundation v0.1

**Status:** Initial implementation slice; not the complete Software Factory  
**Runtime:** Python 3.12+  
**Persistence:** SQLite (WAL, foreign keys, busy timeout, versioned migrations)  
**Execution:** Intake, registry, and lifecycle control; no coding Worker is enabled

## Included behavior

- `sf init` initializes the local Factory database.
- `sf project add` registers a project identity and repository reference.
- `sf project list` lists registered projects.
- `sf work create` creates a WorkItem only for a registered project and requires at least one acceptance criterion.
- `sf work list` lists WorkItems, optionally filtered by project.
- Project and WorkItem creation append domain events in the same database transaction.
- Event records are protected from update and deletion by SQLite triggers.
- SQLite schema changes are applied through ordered, versioned migrations; a database newer than the running Factory version is rejected.
- SQLite connections are scoped to a transaction and always closed.

## Install

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
pytest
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

## Verification

The latest code-test commit `89302cacabe2eb070fd22c0a5a53f150fbe87096` passed the GitHub Actions Python 3.12 workflow, including dependency installation and pytest. The 15 tests cover CLI intake, validation, transactional rollback, append-only event enforcement, project-scoped listing, duplicate project rejection, schema migration version handling, concurrent project/work writes, committed-state survival after process termination, and intake recovery after a short-lived competing writer lock. See [Persistence Qualification](PERSISTENCE-QUALIFICATION.md) for the evidence boundaries and remaining gaps. GitHub Actions success does not replace the owner's interactive Codespaces verification.

## Safety and limitations

This slice does **not** execute code, clone repositories, invoke models, install project dependencies, access credentials, create branches in project repositories, or deploy anything. The CLI is an intake/persistence foundation only.

The following are still required before real Worker execution:
- A qualified OS-level local sandbox and adversarial isolation proof suite.
- Task-scoped filesystem and process capabilities.
- Dispatch leases, cancellation, fencing, and resource limits.
- Independent patch verification and review.
- Model egress broker and explicit per-attempt authorization before remote inference.

No claim is made that a coding runtime or model provider is qualified. TransitX is not onboarded or modified by this implementation.
