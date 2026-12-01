# Tool Gateway capability tokens (T-023 / G-B foundation)

The Tool Gateway issues short-lived, single-use capabilities for exact operation/resource pairs. It authorizes metadata only; it does not perform the operation.

## Token binding

Each token is bound to:
- Dispatch attempt, project, WorkItem, and Worker.
- Current lease fencing generation.
- One operation, one normalized resource, and the local route.
- Expiry no later than the active lease or dispatch contract.

Only SHA-256 token hashes are stored. The bearer token is returned once and is never included in domain events or capability listings. Authorization consumes the token once; replay is denied.

A database trigger revokes all outstanding tokens when the dispatch attempt finishes, is cancelled, expires, or its fencing generation changes (including lease reclaim).

## Dispatch schema v1 allowlist

- filesystem.read: only within contract read_paths.
- filesystem.write: only within contract write_paths and never within the built-in protected paths.
- process.exec: exact argv match from contract allowed_argv; no shell or inline interpreter code.

Network, model invocation, Git push, and deployment are denied by dispatch schema v1. Remote model routing remains separately governed by the Model Egress Broker and a per-attempt approval.

## CLI

    sf tool status

Capability issue/authorize APIs are reserved for the Factory runtime/Tool Gateway. No Worker-facing CLI prints bearer tokens.

## Critical boundary

This is an authorization layer, not an OS sandbox. It does not open files, start processes, or enforce symlink-safe filesystem access. A qualified runtime must enforce the same paths and process limits inside an isolated workspace. LocalSandboxRuntime remains disabled until G-A and the trusted attestation gate pass.
