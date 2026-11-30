# Software Factory — Foundation Specification

**Status:** Draft for owner review  
**Version:** 0.1.0

## 1. Problem

Software work across multiple projects needs a consistent path from an informal request to a reviewed, testable, human-approved change. Without a shared process, requirements can be lost, assumptions become hidden, project boundaries blur, and generated code may be treated as complete without adequate verification.

## 2. Product vision

A lightweight, multi-project Software Factory that coordinates specification-driven work using repository-native artifacts, local and cloud execution where suitable, and explicit human approval at consequential decision points.

## 3. Users and roles

- **Factory Owner:** Owns the Factory, approves policy and high-impact actions.
- **Project Owner:** Owns project goals, requirements, priorities, and acceptance.
- **Product Analyst:** Converts requests and evidence into problem statements and requirements.
- **Specification Agent:** Drafts specifications and identifies ambiguities.
- **Planner:** Proposes architecture, dependencies, risks, and implementation tasks.
- **Developer/Executor:** Implements approved tasks in the designated project repository.
- **Reviewer:** Independently examines changes for correctness, security, scope, and maintainability.
- **Verifier:** Runs checks and assembles evidence.

One person or agent may perform more than one role, but implementation should be reviewed independently where practical.

## 4. Goals

- Establish a reusable, version-controlled operating process.
- Keep project context, configuration, credentials, and code isolated.
- Standardize intake, specification, clarification, planning, task breakdown, analysis, implementation, verification, and review.
- Make approvals and decisions visible and auditable.
- Support a hybrid local/cloud execution model.
- Keep the initial system simple, low-cost, and repository-native.

## 5. Non-goals for v0.1

- Fully autonomous product decisions or prioritization.
- Autonomous merge or production deployment.
- Autonomous execution of sensitive business-rule changes.
- A custom visual workflow builder or a new orchestration engine.
- Mandatory paid services or a broad integration catalogue.
- Replacing the source repositories of individual projects.
- Automatically granting agents unrestricted access to project systems.

## 6. Core workflow requirements

### FR-01 — Project registration
The Factory must describe each onboarded project with a stable identifier, repository, owner, status, and project-specific guidance.

### FR-02 — Request intake
A request must be capturable from a manual issue or documented intake record. It must identify the target project and expected outcome. Missing information must be marked unknown rather than guessed.

### FR-03 — Triage
Each request must be classified by scope, urgency, risk, dependencies, and whether clarification is required.

### FR-04 — Specification
The workflow must produce a specification containing problem, users, goals, requirements, non-goals, constraints, assumptions, open questions, and acceptance criteria.

### FR-05 — Clarification and decisions
Open questions and decisions must be recorded with their status and the human decision-maker. Unresolved material questions block implementation planning or execution as appropriate.

### FR-06 — Planning and tasks
An approved specification must lead to a technical plan and small tasks with dependencies, expected files/systems, verification steps, and risk notes.

### FR-07 — Execution boundary
An executor must work only in the designated project's repository and authorized branch. It must not merge or deploy unless separately authorized.

### FR-08 — Verification
The workflow must record checks actually run, results, failures, and any verification not performed.

### FR-09 — Independent review
Changes must receive review findings before delivery. Critical findings block handoff as ready.

### FR-10 — Human approval
Explicit approval must be obtained before merge, deployment, destructive data operations, or sensitive business/security changes.

### FR-11 — Auditability
The Factory must retain links to source requests, specifications, decisions, plans, tasks, branches/PRs, verification evidence, and approvals.

### FR-12 — Project isolation
The workflow must not mix credentials, data, or instructions across projects.

## 7. MVP v0.1 scope

- Private Factory repository.
- Constitution and foundation specification.
- Reusable project onboarding template.
- Simple project configuration format (YAML proposed; confirm before treating as final).
- GitHub Issues/manual intake.
- Spec Kit-compatible workflow and artifact structure.
- Human approval before implementation of scoped work.
- Local executor as the initial execution path; Claude Code is the proposed first adapter, pending owner confirmation.
- GitHub Actions for repeatable checks/validation only in the initial release.
- Independent review and evidence-based handoff.
- Pull request creation as a proposal; no automatic merge or deployment.

## 8. Operational constraints

- Keep the Factory lightweight and maintainable.
- Do not require paid services for the basic workflow.
- Never store credentials in repository files.
- Do not assume every project uses the same stack, testing tools, or release process.
- Project-specific configuration must declare its own commands and constraints.
- External agents and services must be evaluated for data handling before receiving private project material.

## 9. Success criteria

- A new project can be registered using the onboarding template without modifying another project's code.
- A request can be traced from intake through specification, plan, tasks, PR, verification, and approval.
- No merge or deployment occurs without explicit approval.
- Every delivered implementation includes truthful verification evidence and known limitations.
- Project credentials and sensitive data remain isolated.

## 10. Open decisions

These remain proposals until explicitly confirmed:
1. First local executor: Claude Code or another local agent.
2. Whether GitHub Actions remain checks-only or later execute narrowly scoped low-risk automation.
3. Project configuration format: YAML or another simple format.
4. Notification channels and escalation behavior.
5. Exact approval mechanism (issue labels, PR approvals, or a documented combination).

## 11. Acceptance criteria for this foundation

- Constitution is version-controlled and defines lifecycle, risk gates, and definition of done.
- This specification documents goals, roles, requirements, non-goals, MVP, constraints, and open decisions.
- A reusable onboarding template exists.
- A sample project configuration is clearly marked as illustrative.
- No project application repository or production environment is modified.
- All foundation changes are isolated on a setup branch pending review.
