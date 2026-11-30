# Factory Operating Workflow

## State progression

`INBOX → TRIAGED → SPECIFY → CLARIFY → PLAN → TASKS → ANALYZE → APPROVED → IMPLEMENT → VERIFY → REVIEW → READY_FOR_OWNER`

A request may move to `BLOCKED`, `REJECTED`, or `CANCELLED` from any applicable stage. Do not skip a stage silently. For a small change, document why a stage is lightweight or not applicable.

## Required artifacts

| Stage | Artifact | Exit condition |
|---|---|---|
| Intake | Issue or intake record | Target project and desired outcome identified |
| Triage | Risk/scope notes | Priority, dependencies, and unknowns visible |
| Specify | Product specification | Requirements and acceptance criteria reviewable |
| Clarify | Decision log | Material questions resolved or explicitly accepted as open |
| Plan | Technical plan | Design, security, data, rollout, and rollback considered |
| Tasks | Task list | Small tasks have dependencies and verification steps |
| Analyze | Readiness report | Contradictions and major risks addressed |
| Implement | Branch and code changes | Only approved tasks changed |
| Verify | Test/evidence report | Results and limitations recorded truthfully |
| Review | Review report | No unresolved critical findings |
| Handoff | PR and summary | Owner can approve, request changes, or reject |

## Approval checkpoints

Obtain explicit approval:
- Before implementing when the task changes sensitive business rules or security boundaries.
- Before destructive/irreversible data operations.
- Before adding recurring paid services or sharing private data with an external service.
- Before merge, release, or production deployment.

Approval for one checkpoint does not imply approval for later checkpoints.

## Execution rules

- Work in the target project's repository, not in the Factory repository, unless changing reusable Factory process/template code.
- Use a dedicated branch and keep changes scoped.
- Inspect the existing repository and conventions before planning edits.
- Never claim tests passed unless they were run.
- Report exact commands and observed outcomes.
- Do not commit, push, merge, or deploy unless the user explicitly authorizes the relevant action.
