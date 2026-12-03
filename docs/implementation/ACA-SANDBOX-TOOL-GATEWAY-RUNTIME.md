# ACA Sandbox Tool Gateway runtime

## What this adds

`AcaSandboxToolRuntime` implements the existing `QualifiedToolRuntime` protocol. It connects the one-time capability system in `tool_gateway.py` to a single disposable ACA Sandbox per dispatch attempt. It is separate from the simpler one-command `AcaSandboxRuntime` adapter.

The runtime accepts only the dispatch v1 operations:

- `filesystem.read`
- `filesystem.write`
- `process.exec`

Direct `network.request`, model, Git, and deployment operations remain denied by dispatch v1. No sandbox network egress is enabled.

## Per-attempt lifecycle

1. Verify the independent G-A/G-B attestation before any provider call.
2. Re-read the exact dispatch contract from SQLite and validate its attempt, worker, workspace provenance, network/model/Git/deployment denials, one-process limit, wall-time, CPU-time, memory, and output limits.
3. Verify the current lease and fencing token.
4. Verify the exact pinned disk image digest, create one blank sandbox, verify Running state and all three deny-by-default egress sections, then transfer the digest-verified workspace.
5. For every tool operation, re-check the independent qualification and the current dispatch lease/fencing token.
6. Consume the one-time capability through `execute_tool_call`, then execute only its exact operation/resource inside the sandbox.
7. Delete the sandbox on normal completion, lease revocation/expiry, qualification withdrawal, or error; failure to confirm deletion is a hard cleanup error.

The runtime computes a session deadline as the earlier of the dispatch contract expiry, the wall-time limit, and a conservative CPU-budget wall bound derived from the sandbox's maximum CPU quota. Each process also receives a `prlimit` CPU-time ceiling. Process execution is monitored against the live lease; if the lease is revoked or expires while a process is running, the sandbox is deleted to terminate the entire process tree. The dispatch output budget is cumulative across read and process operations, not reset per tool call.

## Filesystem operations

- Read/write paths are already checked against the dispatch contract and then independently validated inside the sandbox.
- The fixed non-root supervisor helper uses descriptor-relative `openat`-style operations with `O_NOFOLLOW`, rejects symlinks, hard links, special files, path traversal, and secret-like paths.
- Reads are bounded to 512 KiB; writes are bounded to 1 MiB.
- Writes are staged in a unique temporary file, digest-checked, written through a no-follow directory descriptor, fsynced, and assigned to UID/GID 65534.
- Project processes run as UID 65534/GID 10002. The supervisor owns workspace paths; setgid directories and the shared project group provide bounded read/write access without running the supervisor as root.

## Process operations

- `process.exec` requires an exact argv array authorized by the dispatch contract; argv is shell-quoted before execution.
- The command runs as UID 65534/GID 10002; a supervisor-private file-capability `setpriv` helper performs the identity drop, clears supplementary groups, and sets `no_new_privs` before project code starts. An outer wall-clock timeout and `prlimit` enforce execution limits.
- The adapter requires private `setpriv`, `pkill`, and `chown` helpers plus `prlimit` and `timeout` in the pinned worker image.
- After each command, the capability-scoped `pkill` helper terminates leftover UID 65534 processes. If the lease is lost during execution, the whole sandbox is deleted.
- Command output is bounded to 64 KiB total per call and then checked against the remaining cumulative dispatch output budget.

## Example wiring

```python
with AcaSandboxToolRuntime(
    database_path,
    client=aca_sdk_client,
    qualification_gate=independent_gate,
    artifact_store=artifact_store,
    spec=sandbox_spec,
    attempt_id=attempt_id,
    worker_id=worker_id,
    lease_token=lease_token,
    fencing_token=fencing_token,
) as tool_runtime:
    capability = issue_capability(...)
    result = execute_tool_call(
        database_path,
        runtime=tool_runtime,
        capability_token=capability["capability_token"],
        attempt_id=attempt_id,
        worker_id=worker_id,
        lease_token=lease_token,
        fencing_token=fencing_token,
        operation="process.exec",
        resource=resource_for_argv(["php", "vendor/bin/phpunit"]),
    )
```

This is a wiring example; the caller must obtain the lease and issue capabilities from the Factory dispatch workflow. It must not fabricate or reuse tokens.

## Explicit remaining boundary

This adapter provides a concrete G-B execution path in code, but it does not qualify itself. G-A/G-B remain fail-closed until a real ACA sandbox image, region, tier, egress behavior, filesystem/process isolation, hostile-workload cleanup, and resource limits have been independently tested and attested by a separately pinned reviewer.

Network tools are intentionally not tunneled through the sandbox. A future host-side network proxy must have its own destination allowlist, DNS/SSRF controls, request limits, approval binding, and audit trail before any network operation can be enabled. No Azure resources or credentials were provisioned by this change.
