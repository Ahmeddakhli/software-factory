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


## Lease-bound execution handoff contract

`software_factory.tool_execution` now provides a typed handoff from the one-time capability broker to an injected `QualifiedToolRuntime`.

- The runtime qualification gate is checked before consuming a one-time capability. If G-A/G-B is not qualified, the token remains unconsumed.
- The existing Tool Gateway then atomically validates and consumes the exact capability against the active Worker lease and fencing token.
- Only after successful authorization does the handoff delegate the operation to the isolated runtime. The Factory host never opens project files or starts the requested process.
- The runtime receives the attempt, Worker, lease token, fencing token, exact operation/resource, and bounded payload. Its contract requires rechecking the lease, enforcing contract limits inside the sandbox, using no-follow descriptor-relative filesystem access, and terminating child process groups on lease loss.
- Write payloads are capped at 1 MiB and bound to a SHA-256 digest. Tool output is capped at 1 MiB. Audit events store digests and metadata, never payload bytes, lease tokens, or output contents.
- A consumed capability is never restored after a runtime failure or malformed result. Replays are denied.

This is an integration contract with fake-runtime tests only. No concrete runtime implements the operation protocol yet, no filesystem/process operation was performed by CI, and the live execution gate remains closed until independent G-A/G-B evidence qualifies a concrete backend.
