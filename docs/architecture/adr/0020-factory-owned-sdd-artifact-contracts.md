# ADR-0020: Factory-Owned SDD Artifact Contracts and Spec Kit Adapter Boundary

**Status:** Proposed  
**Date:** 2026-12-02

## Context

The Factory Constitution already defines a complete lifecycle from intake through specify, clarify, plan, tasks, analyze, implement, verify, review, and delivery. ADR-0005 further requires adaptive SDD depth based on task size and risk. The Factory also owns the authoritative WorkItem lifecycle, approvals, Coordinator, Workforce delegation, verification, and delivery boundaries.

A disposable Spec Kit v1.4.5 scaffold was generated from the pinned upstream commit `6ba8beefff8d6408cadd62038e92d459093e33a8`. Its 30 files were inventoried and the inventory verified without executing generated content. The review found useful requirements and planning structures, but also generic placeholders, agent-specific skills, shell scripts, integration manifests, and a workflow that invokes coding-agent commands directly.

Bulk adoption would duplicate Factory policy and risk creating a second workflow/execution authority.

## Decision (proposed)

1. Keep the Factory Constitution and `docs/WORKFLOW.md` authoritative. Spec Kit is an optional upstream reference/adapter, not the Factory's policy engine or mandatory runtime dependency.
2. Keep SDD adaptive as defined by ADR-0005:
   - Direct Task for small, clear work.
   - Investigation → Task → Verification for bounded bugs.
   - Concise Specify → Plan → Tasks for medium features.
   - Full SDD for large features.
   - Full SDD plus additional independent review and explicit approval for architecture/security work.
3. Define Factory-owned artifact contracts for Specification, Clarification/Decision Log, Technical Plan, Task DAG, Analysis/Readiness Report, and Verification Evidence. Templates may be informed by Spec Kit but must be rewritten to fit Factory requirements.
4. Treat the following upstream concepts as candidates for adaptation:
   - Specification: prioritized independently testable user journeys, Given/When/Then acceptance scenarios, functional requirements, edge cases, measurable success criteria, assumptions, and explicit non-goals.
   - Plan: technical context, constitution/policy check, project structure decision, constraints, and justified complexity.
   - Tasks: exact paths, explicit dependencies, story traceability, bounded tasks, and independently verifiable outcomes.
   - Checklist: reviewer-owned requirements-quality findings, distinct from implementation completion.
5. Do not adopt the generated Constitution template as policy. It is placeholder content and the Factory already has an owner-ratified source of principles.
6. Do not adopt Spec Kit's generated Skills, scripts, integration manifests, workflow registry, or direct command execution in this integration. They remain excluded unless a separate reviewed decision authorizes a narrowly scoped artifact.
7. All task scheduling and delegation remain owned by the existing Factory Coordinator and Workforce. Task DAG parallelism is declarative only; it does not authorize peer dispatch, automatic agent spawning, or concurrency beyond existing policy.
8. Implementation remains behind the Factory's approval, executor qualification, runtime isolation, capability, and verification gates. A Spec Kit `implement` command or successful generation is never execution authorization.
9. Preserve provenance for any adapted upstream concept: repository, exact version/commit, source path, source digest where available, review decision, and Factory-owned revision. Never trust a caller-supplied version string as proof of provenance.
10. Keep the integration local-first and free-first. No new service, provider, recurring cost, or external data sharing is introduced by the artifact contract.

## Alternatives considered

- **Bulk import the generated scaffold:** rejected because it brings agent-specific Skills/scripts and duplicates Factory workflow and policy.
- **Make Spec Kit the required SDD runtime:** rejected because the Factory must remain provider/agent-neutral and support adaptive SDD.
- **Copy upstream templates unchanged:** rejected because several assumptions conflict with Factory controls, especially optional tests, direct implementation invocation, and task parallelism.
- **Replace the Factory lifecycle with Spec Kit's shorter workflow:** rejected because it omits Factory-owned triage, clarification, analysis, approval, verification, review, and delivery controls.

## Consequences

Positive:
- The Factory remains the single authority for lifecycle, policy, approvals, scheduling, and execution.
- Useful SDD patterns can be reused without adopting an external control plane.
- Artifact contracts can evolve independently of any coding-agent integration.
- Risk-based SDD avoids imposing heavyweight documentation on trivial changes.

Negative:
- Factory-owned templates and validation rules must be designed and maintained.
- A future adapter needs explicit mapping and compatibility tests.
- Upstream changes require deliberate review rather than automatic synchronization.

## Follow-up

- Define versioned schemas and validation rules for the Factory-owned SDD artifacts.
- Map existing WorkItem and Workforce delegation data to the artifact contracts without introducing a second queue.
- Add deterministic validation for requirement IDs, acceptance criteria, task dependencies, and verification references.
- Add contract tests before enabling any agent-facing SDD adapter.
- Revisit adoption only after the artifact contracts and policy gates are implemented.
