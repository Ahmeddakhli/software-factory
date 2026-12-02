# ADR-0016: Qualified Resource-Aware Model Invocation

**Status:** Accepted for invocation gateway v1  
**Date:** 2026-12-02

## Context

The Factory already selects model candidates using host resources, task requirements, privacy classification, model qualification, and exact remote egress approval. However, it stops at route authorization and does not invoke a provider. A direct provider call from Workforce code would bypass the resource-aware router and Model Egress Broker.

## Decision

1. Add one generic invocation gateway downstream of Resource-Aware Inference.
2. Require every candidate provider to have a matching adapter descriptor and a separately verified adapter digest before routing.
3. Reuse the existing model qualification verifier for model identity and capability.
4. Reuse the existing Model Egress Broker for exact, one-time remote approval; never invoke a remote adapter before authorization.
5. Invoke only the single selected adapter. No retries, fallback, tools, or implicit provider switching.
6. Normalize responses to bounded text, finish reason, and usage; reject tool calls and malformed output.
7. Persist append-only invocation audit metadata and digests, never prompt/response contents or credentials.
8. Keep Agent invocation disabled until a concrete provider adapter and its independent qualification evidence are registered.

## Consequences

- Workforce Agents can later use a provider-neutral model invocation API without owning model selection or egress policy.
- Adapter qualification is independent from model qualification.
- Remote approval is consumed before network invocation; a failed provider call is not automatically retried.
- The 256 KiB response cap and timeout argument bound the generic adapter contract; concrete adapters must enforce the timeout.
- Fake-adapter CI proves gateway ordering and policy integration only. It does not qualify a real provider adapter or make a live provider request.

## Alternatives considered

- Let Workforce Agents call provider SDKs directly: rejected because it bypasses resource-aware selection and egress approval.
- Treat route authorization as invocation: rejected because it does not perform a model call.
- Allow adapters to perform tools or dispatch: rejected because model output remains untrusted data and must not grant capabilities.
- Automatically retry or switch providers: rejected because it could duplicate spend or change data-egress destinations without a new decision.
