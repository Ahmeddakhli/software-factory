# ADR-0013: Workforce Role Mapping to the Existing Context Builder

**Status:** Accepted for Workforce context integration v1  
**Date:** 2026-12-02

## Context

The Workforce role catalogue is more specific than the Context Builder's existing role filters. Creating a parallel context system would duplicate project isolation, trust filtering, classification, and byte-budget logic.

## Decision

1. Map Product Analyst and Architect to the existing planner context role.
2. Map Developer and Docs Writer to implementer.
3. Map QA Engineer to verifier.
4. Map Security Reviewer and Code Reviewer to reviewer.
5. Delegate project isolation, source validation, trust handling, classification, and byte budgeting to the existing Context Builder.
6. Add the exact Workforce role to the resulting context and recompute the context digest so the digest binds both the mapped Factory role and Workforce role.
7. Fail closed on unknown roles and context-budget violations.

## Alternatives considered

- Extend the Context Builder with a second independent role system: rejected because it would duplicate role filtering and risk changing established source-access rules.
- Pass only the mapped role without binding the Workforce role: rejected because Product Analyst and Architect (for example) would share an identical context digest even though their task contracts differ.
- Let adapters assemble context themselves: rejected because it would bypass the single project-isolation and source-trust authority.

## Consequences

Positive:
- Workforce tasks reuse existing project isolation and context controls.
- Context digests are role-specific at both Factory and Workforce levels.
- No additional persistence, network, or filesystem access is introduced.

Negative:
- Several Workforce roles intentionally share a coarser Context Builder role filter.
- Fine-grained source permissions per Workforce role require a separate policy review and test suite before being introduced.

## Follow-up

- Revisit role-specific source permissions only with evidence that the existing four-role filter is insufficient.
- Ensure every Agent adapter receives only the context envelope created by this wrapper or an equally strict Factory-owned builder.
