# ADR-0012: Explicit Hybrid Executor Adapter Registry

**Status:** Accepted for Workforce adapter registry v1  
**Date:** 2026-12-02

## Context

The Workforce plan can assign work to Agent, Worker, or Tool executor kinds, but those kinds have different invocation and security boundaries. The Worker dispatch bridge must not be reused for Agent model calls or Tool Gateway operations. A replaceable adapter registry is needed without creating a dynamic plugin loader or allowing adapters to self-authorize.

## Decision

1. Define separate AgentAdapter, WorkerAdapter, and ToolAdapter structural contracts.
2. Require each registered adapter to expose an immutable ExecutorCandidate and its kind-specific request-preparation method.
3. Use explicit in-process registration only; no dynamic imports, auto-discovery, remote plugin loading, or adapter execution during registration.
4. Enforce unique executor IDs and optional expected-kind checks on resolution.
5. Return candidate metadata in deterministic executor-ID order for the existing Workforce planner.
6. Keep registry descriptions non-secret and mark invocation disabled.
7. Route actual invocation only through existing authorities:
   - Agent → Resource-Aware Inference and Model Egress Broker.
   - Worker → Dispatch Contract, Approval/Dispatch Store, Coordinator, and qualified Runtime.
   - Tool → lease-bound Tool Gateway capability.
8. Do not let adapter metadata or method implementations grant capabilities, approvals, or policy exceptions.

## Alternatives considered

- One generic adapter method for all executor kinds: rejected because Agent, Worker, and Tool invocation have different authorization and isolation requirements.
- Dynamic plugin discovery: rejected because importing arbitrary modules is executable behavior and complicates the trust boundary.
- Let adapters self-report qualification: rejected; the existing Workforce qualification verifier remains authoritative.
- Invoke adapters during registration: rejected because registration must be metadata-only and side-effect-free.

## Consequences

Positive:
- Hybrid executor kinds are explicit and replaceable.
- The planner can consume a stable candidate snapshot.
- No adapter is invoked merely because it was registered.
- Existing model, dispatch, runtime, and tool security gates remain authoritative.

Negative:
- This milestone provides contracts and registry mechanics, not concrete live adapters.
- A trusted qualification registry and concrete adapter implementations remain required.
- Agent and Tool invocation are still not enabled by this registry.

## Follow-up

- Add authenticated, signed qualification attestations.
- Implement a generic Agent adapter against the approved model request contract.
- Implement concrete Worker adapters only for a G-A/G-B-qualified runtime.
- Implement Tool adapters as scoped Tool Gateway request builders.
- Add lifecycle handling for delegation state and verified dependency completion.
