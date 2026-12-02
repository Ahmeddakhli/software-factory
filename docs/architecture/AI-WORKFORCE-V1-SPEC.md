# AI Workforce Layer v1 — Architecture Review and Specification

**Status:** Implementation baseline for `implementation/ai-workforce-v1`  
**Date:** 2026-12-02  
**Architecture baseline:** Software Factory Blueprint v1.0.0  
**Decisions:** Hybrid team pattern; graduated autonomy

## 1. Executive decision

Add an AI Workforce planning layer inside the existing modular monolith. It composes role-based teams and a deterministic task dependency graph, then hands approved work to the existing Factory Coordinator through future adapter integration.

The Workforce is not a second control plane. It does not own WorkItem state, policy, approvals, dispatch leases, credentials, runtime isolation, verification verdicts, or delivery authority.

The v1 implementation is deliberately planning-only. It may identify qualified executor candidates through an injected trusted qualification verifier, but it does not invoke agents or dispatch work. Execution remains disabled until runtime, capability, approval, and Coordinator integration gates are independently proven.

## 2. Evidence review of the Gemini experiment

### 2.1 Demonstrated

The Gemini experiment and merged PR #65 demonstrated, within one tightly bounded toy task:

- A real Gemini provider request after explicit model-egress approval.
- Role-filtered context preparation and a bounded source-code context.
- A returned patch restricted by an AST allowlist to the demo `greet` function.
- Separate approvals for model egress, demo execution, and Worker dispatch.
- Handoff to the existing Coordinator/dispatch path.
- A fixed test command completing successfully and a WorkItem reaching `InReview`.
- Targeted unit tests passing (16 tests reported by the owner) and the end-to-end demo's two fixed tests passing.

### 2.2 Not demonstrated

The experiment did not demonstrate:

- A multi-agent team, delegation, collaboration, or conflict resolution.
- General-purpose multi-file changes or arbitrary repository execution.
- A qualified OS-level sandbox; the observed `experimental_unisolated` runtime was not isolation.
- A trusted production qualification registry for Workers or models.
- Provider-enforced spend ceilings; the local estimate/cap preflight is not a provider hard cap.
- Autonomous retries, recovery, long-running coordination, or parallel execution.
- A production authorization system backed by authenticated human identity and independently enforced capability tokens.
- Autonomous Git writes, merge, or deployment.

### 2.3 Known technical debt

- Experimental subprocess output handling used `capture_output=True`, which buffers output before truncation; the output limit therefore did not bound peak memory use.
- The demo's AST allowlist is intentionally example-specific, not a general patch-safety mechanism.
- The experiment's success must not be generalized into runtime or model qualification.

## 3. Goals

1. Model the Workforce as a hybrid team of replaceable Agents, Workers, and Tools.
2. Separate role responsibilities from executor/provider identity.
3. Select a minimal role set based on task type and risk.
4. Produce a deterministic, auditable task plan with explicit dependencies and acceptance criteria.
5. Enforce graduated autonomy as a policy ceiling; an Agent cannot raise its own level.
6. Require independent QA/review assignments for implementation work.
7. Fail closed when executor qualification evidence is absent or untrusted.
8. Preserve project isolation and the Factory as the sole authority for lifecycle and permissions.

## 4. Non-goals for v1

- Invoking Gemini, Aider, OpenCode, Claude Code, or any other Agent/CLI.
- Creating a second queue, Coordinator, approval ledger, policy engine, or database.
- Automatically dispatching or parallelizing tasks.
- Creating an autonomous agent swarm or open-ended delegation.
- Granting filesystem, shell, network, model, Git, or deployment capabilities.
- Treating a candidate's self-reported `qualified` flag as proof.
- Enabling merge, release, or deployment.
- Adding paid dependencies or provisioning cloud resources.

## 5. Hybrid team model

### 5.1 Concepts

- **Role:** a stable responsibility contract (e.g. Developer, QA Engineer).
- **Agent:** a reasoning executor that can plan or produce proposed work.
- **Worker:** an execution adapter, such as a coding CLI or bounded process.
- **Tool:** a narrowly scoped deterministic capability.
- **Coordinator:** the existing Factory-owned component that claims and supervises dispatch attempts.

A role must not be coupled to one model vendor or CLI. An executor may support multiple roles, but independence constraints prohibit the same executor from implementing and reviewing/verifying its own work.

### 5.2 Initial role catalogue

| Role | Responsibility | Required capability |
|---|---|---|
| Product Analyst | Clarify scope, constraints, and acceptance criteria | analysis |
| Architect | Define technical approach and boundaries | design |
| Developer | Implement approved changes only | code_change |
| QA Engineer | Verify behavior against acceptance criteria | verification |
| Security Reviewer | Review security boundaries independently | security_review |
| Code Reviewer | Perform independent read-only review | review |
| Docs Writer | Produce scoped documentation | documentation |

The Orchestrator role is the existing Factory Coordinator/control-plane responsibility, not an Agent identity.

### 5.3 Team composition

| Task type | Default roles |
|---|---|
| Bug fix | Product Analyst → Developer → QA → Code Reviewer |
| Feature | Product Analyst → Architect → Developer → QA → Code Reviewer |
| Architecture | Product Analyst → Architect → Security Reviewer → Code Reviewer |
| Security | Product Analyst → Security Reviewer → Architect → Developer → QA → Code Reviewer |
| Documentation | Product Analyst → Docs Writer → Code Reviewer |
| Test-only | QA Engineer |

High/critical-risk work additionally requires Security Reviewer when not already present. The v1 planner uses a conservative sequential dependency graph; parallel execution is explicitly deferred.

## 6. Graduated autonomy

The Workforce autonomy level describes the maximum class of planning/execution behavior requested from the team. It never creates a permission.

| Level | Meaning | v1 status |
|---|---|---|
| L0 — Assist | Analyze and recommend; no implementation | Enabled |
| L1 — Plan | Prepare specifications, plans, and task breakdown | Enabled |
| L2 — Execute | Execute explicitly scoped, pre-authorized tasks through qualified runtimes | Planning contract only; execution disabled |
| L3 — Coordinate | Bounded delegation, monitoring, and replanning | Designed only |
| L4 — Autonomous | Complete lifecycle within qualified policy boundaries | Future target |

Risk ceilings in v1 planning:
- Low: at most L2.
- Medium: at most L1.
- High: L0.
- Critical: L0.

A requested level above the ceiling is clamped and recorded. High/critical risk or any clamp marks human approval as required. These ceilings are Workforce defaults; the existing layered Policy Resolver and action-specific Approval system remain authoritative and may deny more.

## 7. Planning contract

Input:
- Registered project and WorkItem identity.
- WorkItem title, description, and non-empty acceptance criteria.
- Task type and risk classification.
- Requested autonomy level.
- Optional executor candidates with role/capability declarations and qualification digest.
- An injected trusted qualification verifier.

Output:
- Schema and policy version.
- Team pattern, risk, requested/effective autonomy, and clamp reason.
- Required roles and role-to-executor assignments.
- Qualification-check outcomes.
- Deterministic task DAG with stable task IDs, dependencies, and inherited acceptance criteria.
- Staffing completeness and plan digest.
- Explicit `execution_enabled=false` and `dispatch_performed=false`.

Executor qualification:
- Candidates are not trusted by construction.
- A candidate is assignable only if its role and required capabilities match and the injected verifier returns literal `True` for the role-specific claim.
- Missing verifier, false, truthy non-boolean, or failed verification leaves the role unassigned.
- Candidate ordering is deterministic.
- Developer, QA, Code Reviewer, Architect, and Security Reviewer independence constraints prevent conflicting assignments to one executor.

Plan identity:
- Canonical JSON serialization with sorted keys and compact separators.
- SHA-256 digest over the complete plan before adding the digest field.
- No credentials or secret values appear in the plan.

## 8. Authority and integration boundaries

- Workforce may propose a plan; it cannot transition WorkItems.
- Workforce may not mint approvals or capability tokens.
- Workforce may not change project/factory policy.
- Workforce cannot directly call a model provider or tool.
- Future execution must create ordinary WorkItems/DispatchRequests through existing application services and Coordinator contracts.
- Context must be built for each role using the existing project-isolated Context Builder.
- Model selection must use Resource-Aware Inference; remote egress must pass Model Egress Broker.
- Runtime execution must use a qualified sandbox; the experimental unisolated path is not eligible.
- Verification and Review remain independent gates.
- Delivery/merge/deploy remain separate owner-approved operations.

## 9. Security, privacy, and reliability

- Default deny; no role, Agent, Skill, or retrieved content can grant capabilities.
- Project and WorkItem IDs are bound into every executor qualification claim and plan task.
- No cross-project context or credentials.
- No untrusted self-asserted qualification.
- No self-approval or same-executor implementation/review.
- No autonomous dispatch, shell, network, Git, or deployment in v1.
- Bounded task count and deterministic DAG; reject unknown task types, risks, autonomy levels, malformed criteria, and duplicate executor identities.
- Persisted execution state remains owned by existing Factory stores, not by the Workforce planner.

## 10. Acceptance criteria

1. Built-in role catalogue is deterministic and provider-neutral.
2. Each supported task type composes the expected minimal team.
3. High/critical risk adds Security Reviewer and clamps autonomy to L0.
4. Medium risk cannot exceed L1; low risk cannot exceed L2.
5. Candidate assignment requires exact role/capability match and trusted qualification verifier returning literal `True`.
6. Missing or failed qualification never assigns an executor.
7. Implementation and QA/review independence rules are enforced.
8. Task DAG has stable IDs, inherited acceptance criteria, and valid dependencies.
9. Plan digest is deterministic and tamper-evident.
10. Workforce planning performs no model request, process execution, dispatch, Git operation, or deployment.
11. Full test suite passes in CI.
12. Documentation clearly states the gap between planning readiness and runtime execution qualification.

## 11. Delivery sequence

1. Add the pure Workforce planning core and role catalogue.
2. Add unit tests for team composition, risk ceilings, qualification, independence, determinism, and no-execution boundary.
3. Add architecture decision record and implementation documentation.
4. Run the full GitHub Actions test suite on a PR.
5. Review the resulting diff and CI evidence.
6. Keep the PR unmerged until the owner explicitly authorizes merge.

## 12. Deferred follow-up gates

- Workforce persistence/events and CLI UX.
- Worker/Agent adapter qualification and same-task benchmark.
- Bounded delegation protocol and Coordinator integration.
- Real authenticated approval and capability-token enforcement.
- G-A/G-B sandbox proof and output streaming/resource limits.
- Independent verification/review integration.
- Any increase in concurrency, retries, network, Git, or deployment permissions requires separate evidence and approval.


## 13. Persistent delegation increment

The follow-on implementation introduces schema v9 tables for immutable Workforce plans and per-role delegation envelopes. Each persisted plan is bound to a registered WorkItem, project, and exact WorkItem version. Persistence is atomic with append-only audit events and deterministic UUIDv5 identities.

A plan digest is checked before persistence, and every assigned executor is independently re-qualified at the persistence boundary. A missing verifier or any result other than literal True aborts persistence. Unassigned roles remain BlockedUnassigned; dependent tasks remain BlockedDependency until their prerequisites are prepared.

This increment deliberately stops before dispatch. A Prepared delegation is not a dispatch contract, approval, lease, capability token, or runtime invocation. Mapping Workforce roles to the existing worker dispatch schema and Coordinator is a separate gated increment.
