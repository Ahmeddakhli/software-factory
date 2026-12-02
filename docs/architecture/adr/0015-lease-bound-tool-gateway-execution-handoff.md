# ADR-0015: Lease-Bound Tool Gateway Execution Handoff

**Status:** Accepted for adapter contract v1  
**Date:** 2026-12-02

## Context

The existing Tool Gateway issues and consumes one-time capabilities bound to a dispatch attempt, Worker lease, and fencing token, but it intentionally performs authorization only. A direct host-side implementation would bypass the isolation boundary and could turn Factory control-plane code into an untrusted-code executor.

## Decision

1. Introduce a typed `QualifiedToolRuntime` protocol as the only execution backend accepted by the Tool Gateway handoff.
2. Require the runtime's independent qualification check before consuming the one-time capability.
3. Consume the capability through the existing Tool Gateway; do not create a second token store or authorization path.
4. Pass the exact attempt, Worker, lease token, fencing token, operation, resource, and bounded payload to the sandbox runtime.
5. Require the runtime to revalidate the lease immediately before operation, enforce contract resource limits inside the sandbox, use descriptor-relative no-follow filesystem access, and terminate child process groups on lease loss.
6. Bound request and response payloads to 1 MiB. Bind filesystem writes to the supplied payload digest.
7. Append execution outcome events containing metadata and digests only; never persist lease tokens, capability token values, payload bytes, or output contents.
8. Keep execution disabled until a concrete runtime passes independently signed G-A/G-B qualification.

## Consequences

- G-B gains a single, typed integration seam without adding a second authorization service.
- An unqualified runtime cannot consume a capability.
- A capability is consumed once and remains consumed even if execution fails.
- The Factory host does not perform filesystem or process operations for a Worker.
- Fake-runtime tests prove handoff ordering and audit behavior only; they do not qualify a runtime or prove sandbox isolation.

## Alternatives considered

- Execute filesystem/process operations directly on the Factory host: rejected because it would bypass G-A.
- Consume capabilities before checking runtime qualification: rejected because unavailable backends would burn one-time approvals without execution.
- Reuse fixture runtime as a tool backend: rejected because fixtures do not execute or prove tool behavior.
- Restore consumed capabilities after runtime failure: rejected because it permits replay and ambiguous side effects.
