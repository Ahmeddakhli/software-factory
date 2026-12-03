# Safe first run — current Software Factory foundation

**As of:** 2026-12-03  
**Python:** 3.12+  
**Database schema:** v17  
**Execution posture:** local control-plane and fixture workflows only; real project-code Worker execution remains disabled.

This guide supersedes the original v0.1 walkthrough for a current installation. It uses a synthetic sample project and a disposable SQLite database. It does not clone a project, inspect project source, invoke a model, or access cloud resources.

## 1. Install the Factory

From a trusted checkout of `Ahmeddakhli/software-factory`:

```bash
FACTORY_DEMO_DIR="$(mktemp -d)"
python3.12 -m venv "$FACTORY_DEMO_DIR/.venv"
. "$FACTORY_DEMO_DIR/.venv/bin/activate"
python -m pip install -e ".[dev]"
```

Confirm the installed CLI and Python version:

```bash
python --version
sf --help
```

The package has no mandatory runtime dependencies. The `dev` extra installs the test and security-verification dependencies used by this repository.

## 2. Create an isolated sample database

Keep the sample database separate from the default user database (`~/.software-factory/factory.sqlite3`):

```bash
sf --db "$FACTORY_DEMO_DIR/factory.sqlite3" init
```

Register a synthetic project. The repository value below is only a metadata label; the Factory does not contact or clone it:

```bash
sf --db "$FACTORY_DEMO_DIR/factory.sqlite3" project add \
  --id sample-app \
  --name "Disposable Sample App" \
  --repository example/sample-app
```

Create a WorkItem with explicit acceptance criteria:

```bash
sf --db "$FACTORY_DEMO_DIR/factory.sqlite3" work create \
  --project sample-app \
  --title "Document a sample feature" \
  --description "A disposable intake exercise; do not modify external repositories." \
  --acceptance-criteria "The feature goal is recorded." \
  --acceptance-criteria "At least one measurable acceptance condition is recorded."
```

Inspect the records:

```bash
sf --db "$FACTORY_DEMO_DIR/factory.sqlite3" project list
sf --db "$FACTORY_DEMO_DIR/factory.sqlite3" work list --project sample-app
```

## 3. Inspect the safety and readiness boundaries

These commands report status; they do not enable a gate:

```bash
sf readiness
sf runtime status
sf sandbox status
sf workforce status
sf model status
```

Expected posture on an unqualified host:

- The control-plane foundations and deterministic planning/persistence features are available.
- Fixture execution may be used only for its documented test purpose.
- `LocalSandboxRuntime` remains disabled until G-A isolation evidence is qualified and integrated.
- G-B Tool Gateway execution remains disabled.
- Trusted verification, trusted review, generic Agent invocation, remote model invocation, Git delivery, merge, and deployment remain unavailable or approval-gated.
- `sf readiness` is a read-only configuration summary. It does not inspect CI, probe the host, verify external attestations, or establish production readiness.

Do not interpret a passing test suite or Experimental Worker Smoke as qualification to run arbitrary project code.

## 4. Run the Factory's own tests

```bash
python -m pytest
```

For a focused safe acceptance scenario that exercises sample intake, SDD bundle validation, Workforce planning/persistence, revision approval, and the expected fail-closed stop:

```bash
python -m pytest \
  tests/test_sdd_workforce_binding.py::test_safe_factory_acceptance_flow_stops_before_unqualified_execution -q
```

The acceptance scenario uses a temporary SQLite database and asserts that it creates no dispatch attempts, verification runs, review runs, or delivery packages. It does not execute sample-project code.

## 5. What this first run does not prove

This workflow demonstrates a local control-plane intake path and the safe stop before unqualified execution. It is not a complete autonomous software delivery run.

It does not prove:

- G-A filesystem, process, resource, network-egress, policy/verifier integrity, or cleanup isolation on the current host.
- G-B lease-bound Tool Gateway execution in a qualified runtime.
- Trusted non-fixture verification or separately authenticated production review.
- Live model invocation, provider-enforced spend limits, or external network controls.
- GitHub project-repository push, Draft PR creation, merge, deployment, backup/restore, or production operations.

The remaining acceptance gates and evidence vocabulary are maintained in [Factory readiness and end-to-end acceptance](FACTORY-READINESS-AND-ACCEPTANCE.md).

## 6. Clean up the disposable sample

After you finish, confirm the temporary directory before deleting it:

```bash
printf '%s\n' "$FACTORY_DEMO_DIR"
deactivate
rm -rf -- "$FACTORY_DEMO_DIR"
```

Only run the removal command when the printed path is the temporary directory created by this guide and contains no files you want to keep.
