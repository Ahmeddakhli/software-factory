# Worker dispatch contract (schema v1)

The dispatch contract is a strict, declarative handoff description. The validator checks shape and constraints; it does not launch a Worker or execute any command.

## Required binding

A contract binds:
- Dispatch, attempt, project, WorkItem, worker, and role identifiers.
- The current WorkItem version.
- A task SHA-256 digest and normalized policy SHA-256 digest.
- One or more approval record IDs.
- Creation and expiry timestamps with explicit timezone offsets.
- Explicit filesystem, process, network, model, Git, and deployment capabilities.
- Positive resource-limit values.

## MVP capability constraints

- Filesystem read/write paths must be safe relative paths; absolute paths and traversal are rejected.
- Process commands must be argv arrays, not shell strings. Common shell interpreters and inline-code interpreter flags are rejected.
- Network is fixed to `deny`.
- Model, Git, and deployment capabilities are fixed to `none`.
- Process count is zero when no argv entries are allowed.
- Unknown fields are rejected to prevent accidental credential or environment-variable injection.

The validator computes a deterministic SHA-256 digest of the normalized contract. Path list order and approval ID order do not affect the digest; command argv order does.

## Validate

```bash
sf dispatch validate --file templates/dispatch/contract.example.json
```

## Enforcement boundary

This contract is not a sandbox, a lease, a capability token, or proof that an approval exists. The future Dispatch Service must:
1. Load the current WorkItem and verify its version and project binding.
2. Recompute the task and policy digests from authoritative immutable sources.
3. Verify and consume each required approval for the exact operation.
4. Enforce filesystem/process/resource/network constraints in a qualified runtime.
5. Reject expired, replayed, cancelled, or stale attempts.

No execution is performed by contract validation. The current Codespaces environment has not passed sandbox qualification.
