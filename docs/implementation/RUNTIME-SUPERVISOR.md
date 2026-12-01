# Runtime supervisor (fixture-only MVP)

The runtime layer now has a small adapter contract and a supervisor that coordinates persisted dispatch attempts.

## Available modes

- `FixtureRuntime`: returns deterministic, pre-registered `ExecutionResult` values. It never starts a subprocess, reads project files, or invokes a model.
- `LocalSandboxRuntime`: adapter placeholder that always raises `RuntimeNotQualified` until the Local Sandbox Proof Suite (G-A) is passed and integrated.
- `RuntimeSupervisor`: claims a dispatch attempt, calls the selected adapter, and records success/failure using the current lease and fencing token.

## Inspect status

```bash
sf runtime status
```

The expected current result is fixture mode available and local sandbox disabled/not qualified.

## Fixture supervisor API

Tests and internal development code may instantiate `FixtureRuntime` with pre-registered results and pass it to `RuntimeSupervisor.run_attempt(..., fixture_id=...)`. This exercises attempt claiming, lease ownership, result recording, and completion without executing project code.

## Real execution gate

The LocalSandboxRuntime deliberately has no bypass flag. It remains disabled until G-A demonstrates filesystem/process/resource/network isolation, cleanup, and protection of the verifier/policy from the Worker. A successful Codespaces namespace probe alone is insufficient.

No project code is executed by this runtime implementation. Do not mark a dispatch attempt as a real Worker result when using fixture mode.
