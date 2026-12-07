# ADR-0022: Lease-bound execution authorization and external-call TOCTOU

- **Status:** Accepted; implementation pending, no runtime implementation is claimed
- **Date:** 2026-12-07
- **Context:** `RuntimeSupervisor` verifies the current lease before calling a runtime, but its current `execute(contract, ...)` call omits the lease token and fencing generation. The experimental runtime re-reads the attempt and Workforce binding before and after the provider call. This leaves a stale-lease window, and a post-call rejection cannot undo a request already sent to an external provider.

## Decision

### Runtime execution context

The supervisor must pass a typed, immutable execution context containing at least:
- attempt ID, dispatch ID, worker ID, contract digest;
- opaque lease token and integer fencing generation;
- lease expiry and context issue time.

The runtime must not trust this object merely because the supervisor constructed it. Before any side effect, it must re-read the authoritative store and validate the exact current token, fencing generation, worker, attempt, contract digest, status, contract expiry, and lease expiry. Direct runtime invocation without a valid context must fail closed for any runtime declaring lease/binding requirements.

### External side-effect boundary

A repeated read alone cannot eliminate TOCTOU across an HTTP request. Do not hold a SQLite write transaction open during provider I/O. Before remote invocation, atomically create a one-shot invocation reservation bound to the attempt, dispatch, worker, fencing generation, contract/task digest, provider/model, exact approval ID, and request digest. The reservation must be consumed exactly once and must prevent a reclaimed lease from creating a second invocation.

An attempt with an invocation reservation must not be automatically reclaimed for another provider call merely because the ordinary worker lease expires while the external result is uncertain. If the process crashes after reservation or while the provider call is in flight, retain an explicit indeterminate/reconciliation state; fail closed rather than retrying or assuming the provider did not receive the request. Use a provider idempotency key only where the provider documents and supports it; do not assume Gemini offers one.

### Sandbox boundary

After the model response is received and validated, revalidate the current execution context and reservation before starting generated-code execution. If the lease/reservation is no longer valid, discard the response and do not run generated code. The reservation protocol must not be treated as proof that a sandbox host is qualified; G-A remains independent.

## Required tests

- Direct runtime calls without context are rejected.
- Wrong worker, attempt, dispatch, contract digest, lease token, fencing generation, expired lease, and reclaimed lease are rejected.
- A stale supervisor cannot create an invocation reservation after a newer fencing generation exists.
- Exactly one invocation reservation can be consumed; concurrent attempts and replay fail.
- Lease expiry during an in-flight provider call cannot cause an automatic duplicate provider call.
- Crash/timeout after reservation yields an explicit indeterminate state, never automatic retry.
- A changed Workforce binding or approval before reservation is rejected.
- A changed binding/authorization after response prevents sandbox execution.
- No SQLite write transaction is held across network I/O.

## Consequences

This design favors at-most-once external invocation and safety over automatic recovery. A crash can require operator reconciliation. This is preferable to duplicate billable requests or stale-worker side effects. Until implemented and tested, experimental live execution remains disabled.
