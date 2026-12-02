# Factory-Owned SDD Artifact Contracts

**Status:** Design proposal  
**Upstream reference:** GitHub Spec Kit v1.4.5, commit `6ba8beefff8d6408cadd62038e92d459093e33a8`  
**Related decisions:** `CONSTITUTION.md`, `docs/WORKFLOW.md`, ADR-0005, ADR-0009, ADR-0010, ADR-0014, ADR-0020

## 1. Purpose

Define the Factory-owned artifact boundary for Spec-Driven Development. The goal is to reuse proven SDD structure without importing Spec Kit's agent-specific execution mechanism or creating a parallel control plane.

This document is a design proposal. It does not add runtime behavior, execute generated content, or authorize adoption of upstream files.

## 2. Authority and ownership

| Concern | Authority |
|---|---|
| Product direction, scope, trade-offs, release decisions | Human project owner |
| SDD lifecycle and policy | Factory Constitution and Factory workflow |
| Intake classification and SDD depth | Factory intake / ADR-0005 |
| WorkItem state, approvals, events | Factory Core |
| Task scheduling and dispatch | Existing Coordinator |
| Role assignment and delegation metadata | Workforce |
| Model selection and remote model egress | Resource-Aware Inference and Model Egress Broker |
| Process execution and capabilities | Qualified Runtime and Tool Gateway |
| Verification and acceptance evidence | Independent Factory verification |
| Review and delivery | Factory review/delivery workflow |

No Spec Kit adapter may own or bypass these responsibilities.

## 3. Adaptive artifact sets

The artifact set is selected by the Factory's risk/complexity classifier. Missing artifacts must be explicitly marked not-applicable with a reason; they must not be silently skipped.

| SDD depth | Required artifacts |
|---|---|
| Direct Task | WorkItem, bounded scope, acceptance/verification notes |
| Bounded Bug | Investigation findings, task, verification evidence |
| Medium Feature | Concise specification, technical plan, task DAG, analysis |
| Large Feature | Full specification, clarification log, plan, task DAG, analysis, verification plan |
| Architecture / Security | Full set plus threat/risk analysis, independent review, explicit approval checkpoints |

The classifier's output and rationale must be persisted against the WorkItem so later reviewers can understand why a particular depth was selected.

## 4. Artifact contracts

### 4.1 Specification

Required content:
- Problem statement and intended outcome.
- Target users/actors and relevant operating context.
- Goals and explicit non-goals.
- Prioritized user journeys or system capabilities.
- Independently testable acceptance scenarios.
- Functional and non-functional requirements with stable IDs.
- Edge cases and failure behavior.
- Measurable success criteria.
- Assumptions, dependencies, constraints, and unresolved questions.

Requirements must be testable and traceable. Given/When/Then is a useful expression format, not a requirement to force every requirement into a user-story format (e.g. internal platform/security work may need system-level scenarios).

### 4.2 Clarification and decision log

Each material ambiguity records:
- Stable question/decision ID.
- Source requirement or artifact reference.
- Alternatives considered.
- Decision and rationale.
- Decision owner and timestamp.
- Whether owner approval is required and its recorded evidence.
- Downstream artifacts affected.

Open material questions block progression to implementation. Safe, reversible assumptions may be recorded only within the limits already defined by Factory policy.

### 4.3 Technical plan

Required content:
- Proposed architecture and affected modules/interfaces.
- Data model, migrations, retention, and compatibility.
- Security boundaries, threat considerations, privacy, and secrets handling.
- Runtime/resource requirements and environment qualification.
- Model/provider requirements, privacy terms, and estimated cost where applicable.
- Test and verification strategy.
- Performance and reliability constraints.
- Rollout, health checks, rollback, and recovery plan when relevant.
- Project structure and exact ownership boundaries.
- Constitution/policy compliance check.
- Alternatives and complexity justification.

A plan must identify assumptions and evidence sources. It must not claim runtime or provider capabilities that have not been qualified.

### 4.4 Task DAG

Each task contains:
- Stable task ID and parent WorkItem/specification reference.
- Outcome-oriented description and exact repository paths or bounded target.
- Requirement/acceptance-criterion traceability.
- Dependencies and explicit prerequisite IDs.
- Risk classification and required executor capabilities.
- Expected verification method and evidence artifact.
- Parallelizable flag as planning metadata only.
- Status derived from authoritative Factory lifecycle events, not edited by an Agent.

A task is not dispatchable merely because it is marked parallelizable or has been assigned. Workforce delegation remains immutable metadata; the Coordinator remains the only dispatch authority. Dependency release requires trusted completion/verification evidence as defined by ADR-0014.

### 4.5 Analysis / readiness report

The analysis stage checks:
- Specification ↔ plan ↔ task traceability.
- Contradictions, missing requirements, and unowned assumptions.
- Dependency cycles and invalid task references.
- Security, privacy, cost, and runtime qualification blockers.
- Testability and evidence coverage.
- Required approvals and independent reviewer assignment.

The report returns Ready, Ready with Warnings, or Blocked with machine-readable findings and supporting references. It cannot approve a human-owned decision.

### 4.6 Verification evidence

Evidence records:
- Exact command/check and execution environment.
- Source revision and changed-file digests.
- Start/end time, exit status, bounded output references.
- Acceptance criteria covered and criteria not covered.
- Fixture vs real execution classification.
- Tool/runtime qualification status.
- Known limitations and reviewer identity.

Fixture results must never be represented as real project execution. Successful code generation is not verification.

## 5. Workflow mapping

The Factory lifecycle remains:

`INBOX → TRIAGED → SPECIFY → CLARIFY → PLAN → TASKS → ANALYZE → APPROVED → IMPLEMENT → VERIFY → REVIEW → READY_FOR_OWNER`

Spec Kit's useful stage concepts map as follows:

| Spec Kit concept | Factory-owned stage | Boundary |
|---|---|---|
| specify | SPECIFY | Produces a draft artifact only |
| clarify | CLARIFY | Records decisions; owner authority retained |
| plan | PLAN | Produces a technical proposal |
| tasks | TASKS | Produces a declarative DAG; no dispatch |
| analyze / checklist | ANALYZE | Reports findings; cannot approve itself |
| implement | IMPLEMENT | Factory-controlled execution only; never a direct upstream command |
| tests / verification | VERIFY | Independent evidence producer |
| review / handoff | REVIEW / READY_FOR_OWNER | Human-visible findings and owner decision |

Every gate is persisted through Factory-owned state/events. Rejecting a gate returns the WorkItem to the appropriate prior stage or Blocked state with a reason; no silent stage skipping.

## 6. Validation invariants

Initial schema/contract tests should enforce:
1. Unique, stable IDs within an artifact set.
2. Every acceptance criterion has at least one verification reference or an explicit justified exception.
3. Every task references an existing requirement or approved technical-enabler rationale.
4. Task dependency graph is acyclic.
5. Every task has bounded scope, owner/executor role requirements, and a verification method.
6. No task can self-approve its own implementation or verification.
7. No agent-generated artifact can create approval, dispatch, lease, capability, or release authority.
8. Readiness cannot be Ready while material ambiguity, critical risk, or required approval is unresolved.
9. Source provenance and artifact digests are recorded for upstream-derived material.
10. Schema changes are versioned and backward-compatibility behavior is explicit.

## 7. Spec Kit adoption decisions

| Observed upstream element | Decision | Reason |
|---|---|---|
| Constitution template | Do not adopt | Placeholder; Factory Constitution already exists |
| Spec template | Adapt concepts | Strong user journey, requirements, edge case, and measurable outcome structure |
| Plan template | Adapt concepts | Useful technical context, constitution check, structure and complexity sections; add Factory security/runtime/cost gates |
| Tasks template | Adapt concepts | Useful task IDs, paths, story mapping and dependencies; remove optional-by-default verification and direct execution assumptions |
| Checklist template | Adapt concepts | Preserve reviewer-owned requirements-quality semantics; keep separate from implementation completion |
| Agent Skills | Exclude | Agent-specific instruction bundles, not Factory-owned contracts |
| Shell scripts | Exclude | Executable upstream helpers are unnecessary for a contract-first adapter |
| Integration manifests | Exclude | Copilot/Spec Kit installation state is not Factory policy |
| Spec Kit workflow YAML | Reference only | Direct agent command invocation does not own Factory gates or Coordinator scheduling |

## 8. Implementation sequence

1. Ratify the artifact contract and stable IDs.
2. Define versioned, bounded schemas and deterministic validators.
3. Map artifact references to existing WorkItems and immutable Workforce delegations.
4. Add contract tests for traceability, DAG validation, gate semantics, and evidence classification.
5. Implement a read-only import/preview adapter that cannot execute or mutate projects.
6. Add draft generation only behind the existing model/privacy/cost policy.
7. Add human review and approval integration.
8. Consider execution adapter integration only after runtime, capability, and independent verification gates are qualified.

## 9. Explicit non-goals

- No new queue, scheduler, agent swarm, or parallel control plane.
- No bulk copying or execution of Spec Kit Skills/scripts.
- No mandatory Spec Kit CLI runtime dependency.
- No automatic implementation, commit, push, merge, deployment, or paid infrastructure.
- No relaxation of sandbox, model egress, approval, or independent verification gates.
