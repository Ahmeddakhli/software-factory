# Software Factory Architecture Blueprint v1.0

**Status:** Approved architecture baseline; initial intake/persistence foundation implemented; remaining architecture is staged behind verification and security gates  
**Version:** 1.0.0  
**Date:** 2026-12-01  
**Repository:** Ahmeddakhli/software-factory  
**Scope:** Factory platform only. TransitX is the first onboarded pilot project, not a special architectural subsystem.

## 1. Executive summary

Software Factory is a local-first, free-first, project-agnostic system that turns software requests into scoped work, executes them through replaceable workers, verifies results independently, and prepares evidence-backed delivery proposals.

The Factory is a **modular monolith** with three logical planes:

1. **Process & Artifact Plane** — Spec-Driven Development (SDD) artifacts, project specifications, plans, task breakdowns, decision records, and delivery artifacts.
2. **Factory Control Plane** — project registry, WorkItem lifecycle, policy, approvals, scheduling, dispatch, budgets, audit, evidence references, and integrations.
3. **Execution Plane** — isolated runtimes, coding agents, model providers, verifiers, and other replaceable adapters.

The planes are logical responsibility groupings, not separate deployable services in the MVP.

The MVP proves one real task end-to-end in the TransitX pilot: intake, understand, plan, isolated local execution, independent verification, review, and Draft PR preparation. It does not require cloud execution, automatic merge, or deployment.

Full autonomy, including deployment, remains the long-term product goal. Autonomy is always constrained by explicit project/environment policy, risk gates, resource limits, and scoped authorization.

## 2. Goals and non-goals

### 2.1 Goals

- Support multiple independent projects without mixing code, context, data, credentials, or release processes.
- Accept requests from CLI and, later, GitHub and other approved integrations.
- Adapt the depth of SDD to task size and risk.
- Execute work through replaceable local-first Worker and Model adapters.
- Keep Factory state and policy authoritative outside Workers.
- Verify patches in a clean, independent environment.
- Produce traceable evidence, review findings, and Draft PR handoffs.
- Provide bounded retries, cancellation, recovery, and auditability.
- Keep the core usable without mandatory paid inference or hosting dependencies.
- Preserve a future path to Preview, Staging, and Production deployment.

### 2.2 Non-goals for MVP

- Microservices or distributed orchestration infrastructure.
- Multi-tenant SaaS identity, billing, or administration.
- Cloud execution.
- Autonomous merge or production deployment.
- Kubernetes, Kafka, Redis, Temporal, or DBOS as required dependencies.
- A general-purpose agent swarm or unbounded delegation.
- A web dashboard or visual workflow builder.
- Vector database or mandatory embeddings.
- AI exploratory testing as an authoritative pass/fail gate.
- Automatic execution of every incoming GitHub Issue or webhook.

## 3. Product principles and constraints

1. **Local-first, free-first:** no paid provider is a hard dependency of Factory Core. Free software does not imply free model inference, hosting, or external API usage.
2. **Policy is authority:** agents, Skills, MCP servers, project files, and external content cannot grant permissions or alter Factory policy.
3. **Project isolation:** every project has its own repository, profile, context, policies, credentials, and environments.
4. **Evidence over claims:** Worker reports are untrusted claims until independently checked.
5. **Human ownership:** users retain control over product direction, high-impact decisions, and authorization. Pre-authorized policies may enable bounded autonomous actions.
6. **Least privilege:** every execution receives only the task-specific capabilities it needs.
7. **Small safe changes:** avoid unrelated refactors and broad changes outside approved scope.
8. **Replaceable adapters:** providers, coding agents, runtimes, verifiers, and integrations are replaceable behind stable interfaces.
9. **No premature distribution:** module separation does not imply process or network separation.
10. **No false rollback claims:** cancellation or deployment rollback must report actual effects, not imply reversal of external side effects.

## 4. Architecture at a glance

### 4.1 Logical planes

| Plane | Responsibilities | Authoritative state |
|---|---|---|
| Process & Artifact | SDD lifecycle, specifications, plans, tasks, ADRs, project docs | Version-controlled artifacts and approved decisions |
| Factory Control | Projects, WorkItems, policies, approvals, dispatch, queue, event log, audit | Factory database and policy-controlled artifact references |
| Execution | Workers, runtimes, model calls, verification tools | Attempt-scoped outputs; never authoritative Factory state |

### 4.2 Runtime flow

```mermaid
flowchart TD
  U[User / CLI / GitHub Intake] --> I[Intake & Project Onboarding]
  I --> P[Policy and Risk Evaluation]
  P --> W[WorkItem and Adaptive SDD]
  W --> C[Coordinator and Scheduler]
  C --> D[Dispatch Request]
  D --> R[Isolated Runtime]
  R --> A[Coding Agent + Model Adapter]
  A --> X[Patch and Attempt Evidence]
  X --> V[Independent Verifier]
  V --> Q[Independent Review]
  Q --> G[Delivery Gate]
  G --> PR[Draft PR / Evidence Handoff]
  P -. decisions .-> DB[(SQLite Factory State)]
  C -. state/events .-> DB
  V -. results .-> DB
  G -. approvals/audit .-> DB
  X --> S[(Content-Addressed Artifact Store)]
```

The diagram is a logical view. The MVP runs these responsibilities within one application process except for isolated worker/runtime processes.

## 5. Domain model

### 5.1 Core entities

| Entity | Responsibility | Key invariants |
|---|---|---|
| Factory | Factory identity, global configuration, global policy defaults | One logical Factory authority |
| Project | Registered project, repository identity, project configuration and policy | Project data and credentials never bleed into another project |
| WorkItem | User-visible unit of requested work and its lifecycle | Only Factory application services change lifecycle state |
| DispatchRequest | One logical request to execute a WorkItem or task slice | Stable idempotency identity; may have multiple attempts |
| DispatchAttempt | One concrete worker execution | Isolated workspace, immutable base reference, bounded resources |
| VerificationRun | Independent verification of a patch/delivery candidate | Bound to patch digest, base commit, test definition, and environment fingerprint |
| Review | Quality, design, maintainability, and risk assessment | Findings cite evidence; review is not equivalent to test success |
| Approval | Scoped authorization for a specific action | Bound to actor, action, project, environment, digest/scope, and expiry |
| Event | Durable record of an important domain/application occurrence | Unique identity, ordered per aggregate, versioned payload |
| Artifact | Stored file or generated output | Content hash and immutable content identity |
| Evidence | Structured support for a claim, check, decision, or delivery | Source, timestamp, subject, result, and artifact reference where applicable |

### 5.2 Relationships

- Factory owns Projects and global policy.
- Project owns WorkItems and project-scoped policy/configuration.
- WorkItem may have one or more DispatchRequests over its lifecycle.
- DispatchRequest owns one or more DispatchAttempts.
- VerificationRuns and Reviews refer to a specific candidate patch/delivery and do not mutate Worker output.
- Approvals authorize specific actions; they do not become general-purpose permissions.
- Events refer to an aggregate and its version.
- Evidence may reference one or more Artifacts; Artifact is stored content, Evidence is the contextual assertion/proof record.

### 5.3 Identity and time

- Use stable opaque identifiers. UUIDv7 is preferred only if the selected Python implementation supports it reliably; UUIDv4 is an acceptable MVP fallback.
- Store timestamps in UTC; render in the user's local timezone at presentation boundaries.
- Use explicit aggregate versions for optimistic concurrency.
- Use foreign keys, unique constraints, and check constraints where appropriate.
- Avoid destructive deletion of audit, approval, and evidence history. Retention and redaction policies must be explicit.

## 6. WorkItem lifecycle and task intake

### 6.1 WorkItem state

Proposed lifecycle:

```mermaid
stateDiagram-v2
  [*] --> Created
  Created --> Triaged
  Triaged --> Ready
  Ready --> Dispatched
  Dispatched --> Running
  Running --> Verifying
  Verifying --> Reviewing
  Reviewing --> Delivered
  Reviewing --> Running: bounded repair
  Created --> Blocked
  Triaged --> Blocked
  Ready --> Blocked
  Dispatched --> Failed
  Running --> Failed
  Verifying --> Failed
  Reviewing --> Failed
  Running --> Cancelled
  Verifying --> Cancelled
  Reviewing --> NeedsHumanInput
  Blocked --> Ready
  NeedsHumanInput --> Ready
  Failed --> Ready: explicit retry/new attempt
```

This is a conceptual lifecycle; the implementation must define the complete allowed transition table, guards, and terminal/reopen semantics. Execution, VerificationRun, Review, and Approval states are separate from WorkItem state.

Definitions:
- **Delivered** means the required delivery package is prepared and handed off; for the MVP this normally means a Draft PR proposal and evidence. It does not mean merged or deployed.
- **Failed** records that the attempt or work path failed; it does not prove that no external side effect occurred.
- **Cancelled** records that cancellation was requested and execution stopped; it does not imply rollback.
- **Blocked** records a policy, dependency, environment, or missing-information blocker.
- **NeedsHumanInput** records a specific unresolved decision or authorization requirement.

### 6.2 Intake sources

- CLI is the MVP intake path.
- Manual specification/artifact intake is supported.
- GitHub Issues and webhooks are the first planned external intake integration.
- MCP and Telegram/email are optional future integrations.

Every source is normalized into a WorkItem candidate. Receiving an external event never implies authorization to execute.

### 6.3 Project onboarding and discovery

Onboarding supports:
- Existing local repository.
- Existing Git repository, including GitHub.
- New project registration.

Discovery inventories project structure, languages/frameworks, entry points, tests, build commands, dependencies, protected files, repository revision, and project instructions. Each discovered fact records source, revision/commit, timestamp, and confidence. Discovery output is advisory until validated; untrusted project content cannot modify Factory policy.

Project readiness is one of:
- Ready.
- Ready with Warnings.
- Blocked.

A project can be registered even if tests or build commands are unknown, but those gaps must be visible.

### 6.4 Adaptive SDD

| Task class | Required process |
|---|---|
| Small, clear change | Direct Task with acceptance criteria and verification |
| Bounded bug | Investigation, Task, Verification |
| Medium feature | Concise Specify, Plan, Tasks |
| Large feature | Full Spec Kit-compatible SDD |
| Architecture/security change | Full SDD plus threat/risk analysis and additional review/approval |

The chosen depth and rationale are recorded. Material ambiguity blocks execution; minor reversible ambiguity may use a recorded safe assumption.

### 6.5 Classification and deduplication

- Priority: P0 Critical, P1 High, P2 Normal, P3 Low.
- Risk: Low, Medium, High. Priority and risk are independent.
- Detect duplicates and related tasks without merging distinct requests based only on title similarity.
- Deduplicate webhooks and repeated intake using stable source identifiers and idempotency keys.
- Maintain dependency graphs, reject cycles, and block only downstream tasks whose dependencies failed.

## 7. Module architecture

The MVP is a single-binary modular monolith with these 12 domain modules:

| Module | Owns | External interface intent |
|---|---|---|
| factory_core | Factory identity, global settings, lifecycle | Initialize and inspect Factory |
| projects | Project registration, profile, project policy | Onboard, inspect, update project |
| work_items | WorkItem state, task relationships, dependencies | Create, classify, transition, query WorkItems |
| orchestration | Coordinator, scheduling, dispatch requests, retries, leases | Schedule and control execution |
| workers | Worker registry, capability contracts, qualification | Discover and invoke qualified Workers |
| execution | Runtime adapters, sandbox, resource manager | Prepare, execute, cancel, clean workspace |
| models | Model registry, provider adapters, routing policy | Resolve and invoke allowed model capability |
| verification | Verification profiles, independent test execution, results | Verify candidate patch and report evidence |
| approvals | Policy evaluation, approval lifecycle, scoped authorization | Request, grant, revoke, validate authorization |
| artifacts | Artifact and Evidence metadata, content-addressed storage | Store, retrieve, verify, retain artifacts |
| knowledge | Project Knowledge, decision memory, Skills lifecycle | Retrieve approved context and manage Skills |
| integrations | GitHub, MCP, hosting and external adapters | Normalize external events and execute authorized external operations |

Shared infrastructure capabilities:
- Database and migrations.
- Transaction manager.
- Event/outbox dispatcher.
- Audit.
- Security primitives and credential brokers.
- Observability.

These capabilities are not a license for arbitrary cross-module table access. Each domain module owns its schema/tables and invariants. Cross-module interaction uses declared application interfaces and events. Shared infrastructure should remain small and must not become a dumping ground for business logic.

### 7.1 Deep-module discipline

Each module exposes one small, cohesive Interface that hides meaningful behavior. Do not create pass-through CRUD modules or speculative abstractions. Internal seams are allowed for testing and implementation composition. Introduce a public Adapter seam when variation is real or required by an accepted replacement strategy.

### 7.2 Dependency rules

- No circular module dependencies.
- CLI contains presentation and argument parsing only.
- Domain/application logic lives behind module interfaces.
- Modules do not query or mutate another module's tables directly.
- Cross-module orchestration is explicit and does not bypass policy.
- Events notify that something happened; Commands request that something happen; Queries read state.
- No HTTP/REST calls between modules in MVP.
- External interfaces may be added later without moving business logic into the transport layer.

## 8. Internal contracts and application flow

Use in-process application interfaces:
- **Command:** request to perform a state-changing use case.
- **Query:** request to read state.
- **Domain Event:** fact that has already occurred.
- **Application Service:** coordinates a use case and enforces application-level validation/authorization.
- **Repository Interface:** persistence seam owned by the domain module.
- **DTO:** stable data transfer contract between modules/adapters.

Example flow:

```
CLI
  -> CreateWorkItem Command
  -> WorkItems Application Service
  -> Policy/validation checks
  -> WorkItems Repository
  -> SQLite transaction + Outbox Event
  -> Event dispatcher
  -> Orchestration reacts to WorkItemCreated
```

Commands and Queries are not interchangeable with Events. An event handler must be idempotent. Application interfaces define invariants, ordering, error modes, authorization requirements, and performance expectations—not only method signatures.

## 9. Persistence and event architecture

### 9.1 Database

- One SQLite database is the MVP source of durable Factory state.
- Enable WAL, foreign keys, and a bounded busy timeout.
- Use versioned migrations.
- Keep transactions short; never hold a database transaction while an Agent or long-running test executes.
- Use a single logical writer coordinator for sensitive state transitions and outbox writes.
- Use optimistic concurrency through aggregate versions.
- Keep repository interfaces so a future PostgreSQL adapter remains possible, but do not build multi-database support now.
- Select SQLAlchemy versus direct SQL through a small implementation spike; this is not yet a locked library choice.

### 9.2 Transactional Outbox

State change and corresponding outbox record are committed atomically. A dispatcher publishes pending events and marks delivery with retry metadata. Handlers use idempotency keys and deduplicate by event identity. The event log is an audit/recovery aid; MVP is not full Event Sourcing.

Event envelope:
- event_id
- event_type
- aggregate_type
- aggregate_id
- aggregate_version
- occurred_at
- correlation_id
- causation_id
- payload_version
- payload

Payload schemas are versioned. Unknown event versions are quarantined or handled by explicit compatibility logic, not silently misread.

### 9.3 Concurrency and recovery

- SQLite coordinates durable state, not long-running worker ownership.
- Leases and fencing tokens prevent an expired attempt from continuing to publish results after a replacement starts.
- Worker heartbeat and lease expiry are tracked.
- On restart, reconcile expired leases, pending outbox entries, incomplete attempts, and approvals requiring human action.
- Do not automatically resume an operation that may have caused unsafe or irreversible side effects.
- Bounded retry with exponential backoff applies only to classified transient failures.

## 10. Artifact and Evidence architecture

- Store large patches, reports, logs, and generated files outside SQLite.
- Use SHA-256 content-addressed storage and deduplication.
- Write to temporary files then atomically finalize.
- Verify hash on read and before delivery.
- SQLite stores metadata, references, ownership, retention, and relationships.
- Keep compact long-term audit metadata; compress and bound execution logs; retain large artifacts only when needed.
- Do not retain full project copies per attempt.
- Clean temporary workspaces after required evidence is extracted.
- Protect local storage with restrictive filesystem permissions; backup encryption is recommended.
- Backups must cover both database and referenced artifact content, with restore tests.

Evidence records identify what is being supported, who/what produced it, when, under which commit/patch/environment, the result, and any artifact references. Worker statements alone are not verification evidence.

## 11. Security and trust architecture

### 11.1 Trust boundaries

Trusted:
- Factory Core and Policy Engine.
- Owner-approved project policy.
- Factory-controlled credential brokers.
- Independently operated verifier and evidence collection path, subject to qualification.

Untrusted:
- Worker output and claims.
- Project source files, README, comments, tests, Skills, MCP responses, webhooks, issues, external pages, package scripts, and tool output.
- Model-generated plans and recommendations until policy-checked.

Untrusted content is data, never authority. Enforce this in code through Policy Engine, Tool Gateway, path controls, and capability checks—not prompt text alone.

### 11.2 Network

- Network access is denied by default for Workers.
- Controlled profiles may include none, documentation, dependencies, GitHub, and custom allowlists.
- No unrestricted network-sharing switch.
- Egress policy is enforced by the runtime/host network layer and audited.
- Package installation may occur inside the isolated project sandbox without individual approval, but never on the host OS. Record package/version/lockfile changes; scan dependency risk; do not expose secrets.

### 11.3 Workspace isolation

A Git worktree or separate directory alone is not a security sandbox. LocalSandboxRuntime must use OS-level isolation and prove:
- No unauthorized host file access.
- No access to Factory Core or other projects.
- No access to .git internals beyond explicitly mediated operations.
- No secret or credential extraction.
- No network-policy bypass.
- Resource/process limits and cleanup.
- Protected path and symlink traversal checks.
- No ability to modify verifier harness or policy.

Evaluate Linux isolation mechanisms (for example, Bubblewrap, Podman, or rootless containers) against the actual host and threat model. No runtime is qualified until the security proof suite passes.

### 11.4 Secrets and credentials

- Factory owns raw secrets.
- Separate Model Provider Credential Broker from Project Credential Broker.
- Workers receive no broad tokens, GitHub PAT, production credentials, or raw Factory secrets.
- External operations run through Factory-controlled brokers with narrowly scoped, short-lived credentials.
- .env files, production databases, and secret stores are excluded from Worker and Verifier access unless a specifically approved test fixture requires a safe substitute.
- Never place secrets in logs, artifacts, prompts, or project memory.

### 11.5 Least privilege and protected files

- Every attempt receives task-scoped read/write paths and capabilities.
- Workers cannot push, merge, approve, deploy, or change Factory policy.
- Protected Project Files require special authorization and independent verification.
- Validate base commit, patch digest, path scope, symlinks, and Git metadata integrity.
- Verifier runs in a clean workspace.
- Production DB access is denied by default.

### 11.6 Risk-based autonomy

- Low-risk actions may execute automatically under policy.
- Medium-risk actions may execute within explicit limits and approved profiles.
- High-risk actions are denied by default or require action-specific authorization.
- Authorization binds to action, project, environment, scope/digest, actor, and expiry.
- A change to the approved action, patch digest, environment, or policy invalidates the authorization.
- Autonomous mode never expands capabilities beyond policy.

## 12. Execution architecture

### 12.1 Coordinator and scheduling

One logical Coordinator owns decomposition, Worker/Model selection, dispatch, monitoring, verification/review loops, resource limits, and escalation. It may later be restartable or redundant as a process, but there is one logical authority.

- Persistent queue in SQLite.
- Dependency graph with cycle detection.
- P0/P1/P2/P3 priority plus aging to avoid starvation.
- Maximum two concurrent Workers in MVP.
- Independent tasks may run in parallel; dependent/conflicting tasks are serialized.
- Pause/resume preserves durable state and evidence.
- Factory alone changes WorkItem state.

### 12.2 Dispatch and Worker contract

DispatchRequest is the logical request; DispatchAttempt is each concrete run. Retries create new Attempts, not duplicate WorkItems or logical Requests.

Worker input:
- Task brief and acceptance criteria.
- Base commit.
- Isolated workspace reference.
- Allowed paths/capabilities.
- Resource/time limits.
- Required output contract.

Worker output:
- Success, Failed, or Needs Input.
- Patch or explicit no-change result.
- Test claims and raw outputs.
- Evidence references.
- Resource usage.
- Stop reason and warnings.

Factory validates all output and does not trust status claims.

### 12.3 Runtime adapters

- LocalSandboxRuntime is first.
- Future Docker/Podman and Remote Runtime adapters remain possible.
- Host execution is prohibited.
- Cloud execution is disabled in MVP and remains disabled until security proof and explicit owner enablement.
- Runtime resource manager reserves and monitors CPU, memory, disk, process count, and wall-clock time.

### 12.4 Agent and Model ecosystem

Separate:
- Model Provider: inference capability.
- Coding Agent: repository editing/execution capability.
- Factory Orchestrator: authority, policy, scheduling, and lifecycle.

Candidate adapters:
- OpenCode and Aider are interchangeable coding-agent candidates; benchmark before selecting a default.
- Ollama is a local model-provider candidate.
- OpenRouter is optional and never a hard dependency.
- Other permitted subscriptions/providers may be supported only within their terms of use.

Qualification covers functional correctness, instruction following, security, reliability, reproducibility, resource efficiency, privacy, and cost. A free software license does not make inference or hosting free.

Logical roles may include Planner, Coding Worker, Debugger, Verifier, Reviewer, and Security Reviewer. Different role labels or different sessions using the same model do not prove independent verification.

### 12.5 Skills and context

Three Skills layers:
- Factory Skills.
- Project Skills.
- Learning Skills.

Skills have version, provenance, tests, review, approval, and rollback. Skills never grant permissions. Skill Creator drafts only.

Project Knowledge includes project facts, approved decisions, execution history, and relevant Agent Context. Approved artifacts and decisions are the source of truth; model memory is not. Knowledge records carry source, revision, timestamp, confidence, and freshness. SQLite plus text search is sufficient for MVP; vector search is optional later.

## 13. Verification, review, and delivery

### 13.1 Pipeline

1. Patch integrity and path-scope validation.
2. Static analysis and format/lint checks as applicable.
3. Unit tests.
4. Integration tests.
5. Security checks.
6. Regression checks.
7. Acceptance checks.
8. Evidence assembly.
9. Independent review.
10. Delivery gate.

Risk-based profiles select required stages. Security-critical checks cannot be skipped merely because a cached result exists.

### 13.2 Independent verification

Verifier uses a clean, separately prepared workspace and independently runs required checks. Results bind to:
- Base commit.
- Patch digest.
- Test definitions/version.
- Runtime and dependency fingerprint.
- Environment/configuration/fixtures.

AI may propose tests, but an independent process validates them. Do not delete failing tests or weaken acceptance criteria to make a run pass.

### 13.3 Review and repair

Review assesses design, correctness, maintainability, security, performance, scope, and project conventions. Findings include severity, evidence, and remediation.

Repair loop:
```
Verify -> Diagnose -> Repair -> Verify Again
```
Maximum three automatic repair cycles in MVP. Every cycle is a separate attempt with evidence. Escalate on persistent failure, policy block, critical ambiguity, or unsafe retry. The agent cannot redefine acceptance criteria.

### 13.4 Delivery gate

Delivery requires:
- Patch integrity and scope checks pass.
- Acceptance criteria satisfied or explicitly reported as blocked.
- Required verification stages pass.
- Required review completed with no unresolved critical findings.
- No pending required approval.
- Evidence and limitations recorded.

Factory creates a Draft PR through its GitHub integration when configured. Worker never receives Git push/merge credentials. No automatic merge in MVP.

### 13.5 Failure and cancellation

Classify Worker, infrastructure, verification, review, policy, dependency, and human-input failures separately. Cancellation requests cooperative stop, then forced termination after grace period; clean child processes and workspace, preserve required evidence, and record external effects. No blind restart after cancellation.

## 14. Human interaction and autonomy

Operating modes:
- **Supervised:** user is asked at defined checkpoints.
- **Balanced:** low- and policy-bounded medium-risk actions may run automatically; default MVP mode.
- **Autonomous:** long-term mode that acts independently only within explicitly delegated policies and limits.

Approval Center presents action, project, environment, reason, affected resources, risk, expected effects, rollback plan, expiry, and digest/scope. Approval is action-specific, revocable before execution, and invalidated by relevant scope/policy changes.

User controls include inspect, cancel, pause/resume, reprioritize, reject, request retry, review audit, and update policy. The UI reports actual state and does not claim rollback unless confirmed.

CLI-first experience:
- Arabic and English messages.
- Human-readable output and JSON mode.
- Business logic remains outside CLI.
- No dashboard in MVP.

Notifications are event-focused; Telegram/email are optional future channels, not control-plane authorities.

## 15. Integrations

### 15.1 GitHub

GitHub is the first official external integration:
- Prefer GitHub App with least-privilege permissions.
- Verify webhook signatures.
- Deduplicate event delivery.
- Normalize Issues, PRs, comments, and repository events into intake records.
- External events do not auto-execute.
- Factory creates Draft PR only after delivery gates.
- No Worker credentials, direct merge, or repository permission changes.

### 15.2 MCP

MCP is optional and not an MVP dependency. Start with allowlisted read-only tools. Controlled request tools may submit task/approval requests, but requests are not approvals or dispatch authority. All calls pass through Policy Engine and Tool Gateway. No generic approve-anything or deploy-production tool.

### 15.3 Integration registry

Each integration records version, capabilities, permissions, data scope, authentication method, qualification state, use, and errors. Adapters isolate vendor-specific behavior. Integrations can be disabled without destabilizing Factory Core.

## 16. Deployment architecture (post-MVP target)

Profiles:
- Static.
- Static SPA.
- Serverless.
- Fullstack.
- Containerized.

Provider adapters abstract hosting vendors. Cloudflare Pages and Render are candidates, not guaranteed free or universally suitable providers. Current price, limits, persistence, cold starts, and service terms must be checked at selection time.

Environments:
- Local/Development.
- Preview.
- Staging.
- Production.

Progressive enablement:
1. Preview after deployment safety proof.
2. Staging after repeatable verification and recovery proof.
3. Production only after explicit policy enablement, security proof, cost guard, and health/rollback validation.

Deployment policy is per project and environment. It defines providers, allowed actions, cost limits, approval rules, health checks, rollback conditions, and credential scope.

Deployment sequence includes build/config validation, secret validation, deployment, health checks, smoke tests, stop-on-failure, and conditional automatic rollback. Application rollback and database recovery are separate. Use backward-compatible migrations and Expand/Contract where appropriate; do not assume a database rollback is safe or automatic.

Production autonomy is a long-term goal, not MVP functionality. A pre-authorized policy may permit bounded autonomous deployment without a per-release prompt, but it cannot override high-risk prohibitions or expand its own scope.

## 17. Technology baseline

| Area | MVP baseline | Status |
|---|---|---|
| Language | Python 3.12+ | Baseline recommendation |
| Persistence | SQLite with WAL and foreign keys | Approved architecture |
| Data access | SQLAlchemy or organized direct SQL | Open implementation choice |
| Validation/contracts | Pydantic | Candidate baseline |
| Tests | pytest | Candidate baseline |
| CLI | Typer | Candidate baseline |
| Runtime | LocalSandboxRuntime | Approved adapter direction; isolation mechanism unqualified |
| Coding agent | OpenCode or Aider | Candidates; benchmark required |
| Local inference | Ollama | Candidate provider |
| Optional routing | OpenRouter | Optional only |
| Workflow engine | Lightweight custom SQLite/event/lease engine | Approved MVP direction |
| Artifacts | Local SHA-256 content-addressed store | Approved architecture |

No Redis, Kafka, Temporal, DBOS, vector database, Kubernetes, or microservices in MVP.

UUIDv7 is preferred only with a compatible, maintained implementation; UUIDv4 is the safe fallback if Python 3.12 compatibility is required.

## 18. Observability, audit, and retention

Separate Factory Operations telemetry from Agent Execution telemetry.

Factory Operations:
- WorkItem and queue states.
- Dispatch/lease state.
- Policy and approval decisions.
- Integration status.
- Recovery and event processing.

Execution telemetry:
- Worker/Model/Adapter versions.
- Attempt duration and resource use.
- Tokens/cost when available.
- Tool calls and failure classifications.
- Verification and review outcomes.

Store compact audit metadata long-term, compressed bounded logs, and necessary artifacts only. Never log secrets. CLI and reports are sufficient for MVP; no external observability stack is required.

## 19. Backup, migration, and recovery

- Versioned, forward-oriented migrations.
- Avoid assuming destructive down-migrations are safe.
- Consistent backup of SQLite plus referenced artifact store.
- Backup integrity checks and periodic restore drills.
- Encryption recommended for backups containing private source or sensitive metadata.
- Recovery procedure reconciles database, artifacts, outbox, leases, and active attempts.
- A backup is not proven until restore is tested.

## 20. Quality attributes and acceptance gates

| Attribute | Required evidence |
|---|---|
| Security | Isolation, secret non-disclosure, network egress, protected path, policy-bypass tests |
| Reliability | Crash recovery, lease fencing, idempotency, outbox replay |
| Correctness | Independent verification bound to exact patch/environment |
| Maintainability | Module ownership, no cycles, deep interfaces, architecture tests |
| Portability | Local-first operation without mandatory paid services |
| Cost control | Resource limits, retry limits, provider/cost visibility |
| Auditability | Traceable approvals, events, artifacts, verification, and delivery |
| Usability | CLI workflows, understandable blockers, JSON output |

### 20.1 MVP acceptance criteria

A real low-risk task in the TransitX pilot must:
1. Be registered against the correct project and repository.
2. Produce a normalized WorkItem with acceptance criteria and risk classification.
3. Select an appropriate SDD depth with rationale.
4. Run in a qualified isolated local runtime.
5. Use a qualified Worker adapter under task-scoped permissions.
6. Produce a patch tied to a known base commit and digest.
7. Pass independent patch integrity and verification checks.
8. Receive independent review findings.
9. Complete bounded repair if needed, without exceeding three automatic cycles.
10. Produce an evidence-backed Draft PR handoff.
11. Recover safely from cancellation or simulated process interruption.
12. Leave Factory policy, other projects, secrets, and production systems untouched.

The first vertical slice must not proceed to real project execution until the runtime security proof suite passes.

## 21. Tracer-bullet implementation sequence

Preserve the established task order:
- T-001 first.
- Then T-002 through T-005.
- Then T-006 through T-009.
- Then T-010 through T-013.
- Then T-014 through T-016.
- T-017 and T-018 through T-020 may proceed as separate tracks after their blockers.
- T-021 and T-022 remain explicitly gated and must not touch any project repository without separate explicit owner authorization.

The first slice should prove one end-to-end task before broadening integrations, parallelism, autonomy, or deployment.

## 22. Open implementation decisions

These are intentionally not silently decided by this Blueprint:
1. SQLAlchemy versus direct SQL after a persistence spike.
2. Concrete Linux sandbox mechanism after host-specific security tests.
3. OpenCode versus Aider default after identical-task benchmark.
4. Exact qualified local model(s) and hardware profile.
5. UUID library choice compatible with the supported Python baseline.
6. Exact schema and full transition guard table for every state machine.
7. Exact backup encryption/key-management implementation.
8. Hosting provider selection based on current requirements, limits, and price.
9. Exact GitHub App permission manifest and webhook event allowlist.
10. Exact resource/time limits after measuring the target machine.

Each choice must be recorded with evidence and, where materially hard to reverse, an ADR amendment.

## 23. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Workspace mistaken for security sandbox | OS-level isolation and adversarial proof suite |
| SQLite write contention | Single logical writer, short transactions, busy handling, concurrency tests |
| Worker self-certifies | Clean independent verifier and immutable patch binding |
| Stale project knowledge | Commit/revision-bound facts and freshness checks |
| Retry repeats side effects | Failure classification, idempotency, bounded retries, no blind retry |
| Approval reused after change | Digest/scope/environment/policy binding and expiry |
| Cost creep | Free-first adapters, budgets, explicit paid-service gates |
| Scope explosion | MVP non-goals and tracer-bullet sequence |
| Deployment rollback damages data | Separate app rollback from DB recovery; backward-compatible migrations |
| External prompt injection | Treat external content as data; enforce Policy Engine and Tool Gateway |

## 24. Authority and change control

- The Factory Constitution governs non-negotiable principles and owner authority.
- This Blueprint defines the approved architecture baseline.
- Product specifications define product behavior and scope.
- ADRs record consequential, hard-to-reverse architectural trade-offs.
- Implementation plans/tasks define execution order.
- If documents conflict, do not silently choose: record the conflict and reconcile it through an owner-approved amendment.
- Blueprint changes require an updated version and decision record.
- No implementation, installation, deployment, or external project modification is authorized merely by this document.

## 25. Glossary

- **Factory:** the system that governs projects, policies, work, execution, verification, and delivery.
- **Project:** an independently scoped software repository and its context/policies.
- **WorkItem:** the durable, user-visible unit of requested work.
- **DispatchRequest:** one logical request to execute work.
- **DispatchAttempt:** one concrete execution of a DispatchRequest.
- **Worker:** a replaceable executor that operates only within its assigned capabilities.
- **Runtime:** the isolation and resource-control environment in which a Worker runs.
- **Model Provider:** a source of model inference.
- **Verifier:** an independently operated process that checks a candidate result.
- **Review:** assessment of design and quality, separate from deterministic verification.
- **Approval:** scoped authorization for a specific action.
- **Artifact:** stored content identified by its content hash.
- **Evidence:** contextual record supporting a claim, check, or decision.
- **Policy Engine:** authoritative evaluator of allowed actions and permissions.
- **Skill:** versioned procedural guidance; never a permission grant.
- **Draft PR:** a reviewable proposal, not merge authorization.
