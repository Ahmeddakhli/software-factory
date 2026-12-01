# Research Integration — Decisions and Open Questions

**Date:** 2026-12-01  
**Status:** Review required

## Decisions carried into the architecture

1. **Local-first / Free-first:** prefer qualified local execution and avoid mandatory recurring paid services.
2. **Provider-neutral inference:** model providers are accessed through adapters; orchestration is not coupled to a vendor.
3. **Resource-Aware Inference Layer:** a distinct layer evaluates task needs, host resources, model qualification, privacy, and cost before routing.
4. **Adaptive Model Fleet:** multiple qualified model candidates may be selected by task class; no unqualified candidate is eligible for automatic dispatch.
5. **Factory-owned delegation:** the Factory Coordinator controls task decomposition, state, policy, and final acceptance.
6. **Orchestrator–Workers:** one logical Coordinator; bounded specialized Workers; one Worker in the MVP.
7. **Context Engineering:** role/project scoped, budgeted, provenance-linked context; no RAG/vector DB requirement for MVP.
8. **Deny Always Wins:** project/task/role/environment constraints may narrow authority but never broaden a higher-level policy.
9. **Remote inference is opt-in:** no source-code egress by default; explicit approval per attempt, provider eligibility, content digest, and auditable broker decision.
10. **Engineering quality workflow:** spec-first, test seams, TDD where practical, focused verification, full relevant suite, separate review.

## Open questions — do not silently decide

- Which small local models qualify on the actual development machine under measured RAM/CPU/VRAM limits?
- What task classes justify a small model versus a stronger local model?
- What benchmark dataset and acceptance thresholds are appropriate for code planning, code editing, review, and Arabic/English tasks?
- Which ARM/edge targets are in scope beyond research?
- Which exact smolmaxxing repository, version, license, and hardware claims were reviewed?
- Which Matt Pocock skill versions/digests are approved as trusted Factory skills?
- What is the minimal model capability manifest and how are stale qualifications invalidated?
- What is the exact Work Item transition table and guard policy (Q-009 remains unresolved until owner confirms the intended mapping)?
- What host resource limits (O-010) define safe one-Worker and later two-Worker operation?

## Implementation gates

- Do not run a coding Worker against a real project until the local sandbox proof suite passes.
- Do not make remote inference calls until the Model Egress Broker and explicit per-attempt approval are implemented.
- Do not enable parallel Workers until write-scope isolation, lease fencing, cancellation, and combined resource limits pass.
- Do not merge or deploy based on this research note; delivery and deployment gates remain independent.
