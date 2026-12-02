# SDD Contract Validation v1

**Status:** Initial implementation  
**Related:** ADR-0020, `SDD-ARTIFACT-CONTRACTS.md`

## Scope

The first implementation slice provides strict, bounded validation for four declarative artifacts:

- `specification`: versioned project/WorkItem scope, goals and non-goals, typed requirements, acceptance criteria, measurable success criteria, assumptions, dependencies, and unresolved questions.
- `task_dag`: versioned task records bound to one specification and WorkItem, with requirement/acceptance traceability, executor role, risk, verification method, explicit dependencies, and a cycle-free dependency graph.
- `technical_plan`: a specification-bound design with affected components, data changes, security controls, runtime/isolation requirements, model-egress and cost declarations, verification strategy, rollout/recovery, alternatives, and a non-approval policy-check state.
- `decision_log`: a specification-bound clarification record that accounts for every unresolved question, distinguishes agent recommendations from owner input, and keeps recommendations or approval-required decisions open.
- `analysis_report`: a cross-artifact readiness assessment bound to the exact specification, technical plan, task DAG, and optional decision log; verifies traceability and requires explicit blockers for unresolved gates.
- `verification_evidence`: a bounded run record bound to the analysis report and task DAG, with source revision, changed-file digests, command/environment, timezone-aware timestamps, exit status, output reference/digest, and explicit fixture-vs-real classification.
- `workforce_binding`: a digest-bound one-to-one mapping from SDD task IDs to immutable Workforce delegations, checked against the persisted plan, role mapping, WorkItem version, and dependency ordering.

The validator uses only the Python standard library. Unknown fields are rejected so an artifact cannot smuggle in undeclared control fields such as `status`, `dispatch`, `approval`, or arbitrary agent instructions.

## CLI

Validate a specification:

```bash
sf sdd validate --artifact-file ./specification.json
```

Validate a task DAG, technical plan, or decision log against its specification:

```bash
sf sdd validate \
  --artifact-file ./task-dag.json \
  --specification-file ./specification.json
```

The same `--specification-file` option is required for `technical_plan` and `decision_log` artifacts. An `analysis_report` additionally requires `--technical-plan-file` and `--task-dag-file`; supply `--decision-log-file` when the report references a clarification log. The report's artifact IDs and coverage are checked against those exact inputs. A `verification_evidence` artifact additionally requires `--analysis-report-file` and the same specification, technical-plan, and task-DAG inputs.

CLI JSON inputs are confined to the current working directory, must be regular non-symlink files, reject duplicate JSON object keys, and are bounded to 64 KiB each. Validation reports whether the artifact is valid; it does not persist or mutate it.




Preview a complete linked SDD bundle against an existing WorkItem without changing Factory state:

```bash
sf --db ~/.software-factory/factory.sqlite3 sdd preview \
  --specification-file ./specification.json \
  --technical-plan-file ./technical-plan.json \
  --task-dag-file ./task-dag.json \
  --analysis-report-file ./analysis-report.json
```

Optional `--decision-log-file`, `--verification-evidence-file`, and `--workforce-binding-file` inputs are accepted. The Workforce binding file is checked against its persisted immutable plan and delegation rows; every SDD task and every delegation must be mapped exactly once, executor roles must align, and Workforce dependencies must preserve SDD dependency order. Preview opens the existing Factory database in read-only mode, requires the current schema version, and confirms that the bundle's project and WorkItem IDs match a registered WorkItem. It does not create a database, apply migrations, persist artifacts, change WorkItem state, create Workforce plans, or dispatch delegations. Databases with a WAL sidecar are refused rather than risking sidecar writes; checkpoint them separately before preview.

## Validation invariants in v1

1. Exact field sets and schema version are required.
2. Stable IDs use typed prefixes: `REQ`, `AC`, `SC`, `ASM`, `DEP`, `Q`, `TASK`, `COMP`, `DATA`, `ALT`, and `DEC`.
3. Requirement IDs and criterion IDs are unique.
4. Every specification requirement has at least one acceptance criterion.
5. Every task requirement reference and acceptance criterion reference resolves to the supplied specification.
6. A task's acceptance criteria must cover its linked requirements.
7. A task without requirement links must provide a technical-enabler rationale and cannot claim acceptance-criterion links.
8. Task dependencies must resolve, cannot self-reference, cannot repeat, and must be acyclic.
9. Executor role, risk level, booleans, text lengths, and collection sizes are bounded and validated.
10. Task state is intentionally absent; lifecycle status remains derived from Factory-owned events.

## Explicit non-authorities

Validation does not:
- create or update a WorkItem;
- approve a specification, plan, task, or gate;
- assign a real Agent or Worker;
- create a Workforce delegation or dispatch attempt;
- schedule parallel tasks;
- issue leases or capabilities;
- invoke a model, tool, shell, or project code;
- execute verification or claim acceptance.

The `parallelizable` field is descriptive planning metadata only. The existing Coordinator remains the sole dispatch authority. A valid artifact is not an authorization to execute it. An analysis report is only a consistency/readiness assertion over supplied artifacts: it does not verify external runtime attestations, owner identity, approval events, provider terms, or actual test execution. Reports cannot claim a qualified runtime; required isolation remains an external qualification blocker. Verification evidence is structural and untrusted until a separate trusted verifier checks its provenance and external attestations. Verifier identity is a declared reference, not an authenticated identity. Do not place credentials or secret values in command strings. Fixture results are never real project execution. A project-code execution record must identify a real execution and an external qualification reference, but the reference itself is not verified by this schema. A plan's `policy_check.status` cannot be `approved`; approval remains an authoritative Factory/owner workflow outside this artifact. Decision-log `owner_decision_ref` values are untrusted references only: they do not prove owner identity, approval, or gate completion. Agent recommendations and decisions marked `approval_required` must remain in `open_questions`.

## Deferred contracts

The v1 role mapping is explicit and fail-closed:

| SDD executor role | Workforce role |
|---|---|
| `analyst`, `planner` | `product_analyst` |
| `architect` | `architect` |
| `implementer` | `developer` |
| `verifier` | `qa_engineer` |
| `reviewer` | `code_reviewer` |
| `security_reviewer` | `security_reviewer` |

Roles without a declared mapping (including `human_owner`) cannot be bound to an executor delegation. The binding is declarative only; it cannot create or authorize a dispatch attempt.

No additional artifact contracts are implemented beyond the seven listed above.
