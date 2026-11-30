# ADR-0001: Modular Monolith and Module Ownership

**Status:** Accepted  
**Date:** 2026-12-01

## Context

The Factory needs clear ownership of domain behavior and data, but the MVP must remain lightweight, local-first, inexpensive, and easy to test. Microservices would add deployment, network, and operational complexity before there is evidence that process separation is needed.

## Decision

Use a single-binary modular monolith with twelve domain modules: factory_core, projects, work_items, orchestration, workers, execution, models, verification, approvals, artifacts, knowledge, and integrations.

Each module owns its data and invariants and exposes a small application Interface. Modules communicate through in-process Commands, Queries, and Events. CLI is a transport/presentation layer only. No internal HTTP APIs in MVP.

## Alternatives considered

- **Microservices:** rejected for MVP due to distributed state, deployment, and operational overhead.
- **One undifferentiated application package:** rejected because ownership and policy enforcement would become unclear.
- **CRUD-only packages:** rejected because they create shallow interfaces without hiding meaningful behavior.

## Consequences

Positive:
- Clear domain ownership and test seams.
- Low operational complexity.
- Future process extraction remains possible where a real need emerges.

Negative:
- Module dependency discipline must be enforced by architecture tests.
- Shared database requires explicit transaction and ownership rules.

## Follow-up

Define module interfaces, owned tables, dependency graph, and architecture tests before implementation.
