# Claude and Video Learnings — Software Factory Integration

**Status:** Proposed architecture integration, ready for owner review  
**Date:** 2026-12-01  
**Provenance:** Conversation-recovered decisions and research notes. This is not a verbatim transcript of Claude sessions or video transcripts; unavailable source details are explicitly marked as needing source attachment.

## 1. Purpose

Consolidate the useful architecture conclusions developed through Claude-assisted discussions and technical videos into the Software Factory repository. Preserve decisions and turn validated ideas into traceable engineering work without treating every video or tool demo as an implementation requirement.

## 2. Architecture decisions to carry forward

### 2.1 Resource-Aware Inference Layer

Add a distinct layer between the Factory Coordinator and Model Provider Interface.

Responsibilities:
- Inspect host resources and task requirements before selecting an inference route.
- Select only qualified models using capability, quality evidence, available CPU/RAM/VRAM, latency, privacy classification, and cost.
- Prefer local execution when a qualified local option meets task requirements.
- Support permitted external providers through adapters, but never assume a consumer subscription grants API access.
- Enforce explicit data-egress approval and provider/data eligibility before any remote request.
- Record selected model, route, reason, resource snapshot, policy decision, and outcome.
- Apply bounded fallback; never silently switch to an unapproved remote provider.

Design constraints:
- Local-first and Free-first.
- Provider-neutral adapters; avoid coupling orchestration to one vendor.
- Resource-aware routing is policy-controlled, not a permission escalation mechanism.
- A model's presence on the machine does not qualify it for production use.

MVP scope:
- Implement deterministic route selection using declared capabilities and resource thresholds.
- Start with local candidates and an explicit “no qualified route” outcome.
- Add remote routing only behind the Model Egress Broker and per-attempt approval.
- Defer dynamic benchmarking, predictive scheduling, and complex fleet optimization.

### 2.2 Adaptive Model Fleet

Treat available models as a fleet of candidates rather than one permanently selected default.

Each candidate needs a capability record:
- Supported task types and modalities.
- Context-window and output limits where known.
- Runtime/provider adapter and version.
- Resource requirements and observed resource use.
- Qualification status and evidence.
- Privacy/data-egress class.
- Cost and rate-limit metadata where applicable.
- Known limitations and fallback eligibility.

Selection must be explainable and reproducible. A candidate without current qualification evidence is not eligible for automatic dispatch.

### 2.3 Factory-owned Custom Delegation

The Factory owns task decomposition and delegation policy. Model or coding-agent products may provide capabilities, but must not become the source of truth for project policy, task state, approval, or evidence.

- One logical Coordinator owns the Work Item lifecycle.
- Specialized Workers receive bounded assignments and minimum required context.
- Parallel execution is allowed only for independent work with non-overlapping write scopes.
- Worker outputs are untrusted proposals until independently verified.
- The Coordinator resolves dependencies, conflicts, retries, cancellation, and final delivery.
- MVP starts with one Worker; a second Worker is enabled only after concurrency and resource isolation are proven.

### 2.4 Orchestrator–Workers pattern

Use a single logical Orchestrator with specialized Workers rather than an unbounded swarm.

Worker contract:
- Work Item ID, attempt ID, project ID, role, base revision, allowed paths, allowed tools, time/resource limits, and lease.
- No broad credentials or production secrets.
- No permission inheritance from model prompts or skill text.
- Every output is bound to the attempt and base revision.
- Cancellation, lease expiry, or revocation must invalidate further writes.

### 2.5 Context Engineering

Introduce a minimal Context Builder rather than sending the full repository or conversation to every Worker.

Responsibilities:
- Build role-specific, project-scoped context.
- Apply relevance filters and explicit token/context budgets.
- Include source paths, revisions, digests, and provenance.
- Keep summaries linked to original source artifacts; summaries never replace evidence.
- Exclude secrets and data outside the Worker's authorization.
- Prevent cross-project context leakage.

MVP: deterministic context assembly and budget enforcement. No vector database or RAG requirement.

### 2.6 Security and policy boundaries

- Deny Always Wins across factory, project, role, task, and environment scopes.
- Lower-level policies cannot expand a higher-level restriction.
- Tool Gateway owns approvals and capability issuance.
- Network access is deny-by-default in local sandboxes.
- No host execution, broad PATs, production credentials, or unrestricted filesystem access for Workers.
- Remote model calls require a per-attempt data-egress decision and a content package digest.
- Skills provide instructions, not authority; a skill cannot grant permissions.

## 3. Video-derived ideas: evaluation, not automatic adoption

### 3.1 Running compact/local models on constrained hardware

A video discussion identified the smolmaxxing GitHub project as an example of experimenting with small models on consumer/edge hardware, including a Xiaomi TV demonstration. The reusable lesson is to investigate constrained-device inference and hardware-aware model qualification.

Potential value:
- Edge/ARM-compatible model adapters.
- Small-model quantization and memory-footprint measurements.
- Repeatable benchmark suite for latency, memory, task quality, and thermal stability.
- A route that can choose a capable small local model for bounded tasks.

Not yet established:
- Exact hardware compatibility matrix.
- Whether the referenced TV demonstration is reproducible on our devices.
- Whether the project is suitable for production use.
- Whether its license and dependencies fit the Factory.

Adoption gate: inspect upstream repository, license, release/commit, supported runtimes, reproducibility, and security before integrating code or dependencies. Until then, treat it as a research lead only.

### 3.2 Matt Pocock engineering skills and workflow

The user requested applying Matt Pocock's engineering practices to implementation. The intended workflow is:
1. Work from an explicit spec or ticket.
2. Define test seams and acceptance evidence before implementation.
3. Use TDD where practical and at agreed seams.
4. Run focused tests and type checks frequently.
5. Run the full relevant suite after implementation.
6. Perform a separate code-review pass.
7. Commit only after verification and review.

These practices guide the engineering workflow; they do not replace the Factory's own authorization, sandbox, or verification controls. Skill content must be reviewed and pinned by version/digest before becoming a trusted Factory skill.

## 4. Delivery architecture implications

| Component | MVP responsibility | Deferred |
|---|---|---|
| Resource-Aware Inference | Deterministic local candidate selection and reason | Predictive fleet scheduling |
| Model Provider Interface | Provider-neutral adapter contract | Broad provider catalog |
| Model Egress Broker | Deny remote by default; per-attempt approval | Automatic remote fallback |
| Context Builder | Scoped, budgeted, provenance-linked context | Vector DB / RAG |
| Coordinator | One authoritative Work Item lifecycle | Multi-agent swarm |
| Worker Runtime | One qualified local sandbox Worker | Cloud execution |
| Verification | Independent evidence and review | Autonomous merge/deploy |

## 5. Proposed implementation work

These are proposed additions to the task graph and must be reconciled with existing task IDs before execution:
- Resource routing: minimal capability/resource-aware local route selection.
- Model egress broker: enforce remote-call denial by default, per-attempt approval, content digest, provider eligibility, and auditable decision.
- Context Builder: build bounded project/role-specific context with provenance and secret filtering.
- Constrained hardware research: reproducible benchmark and compatibility report for small local models, including ARM/edge where relevant.
- Skill governance: pin approved skills by source/version/digest and verify integrity before use.
- Worker concurrency qualification: prove non-overlapping writes, lease fencing, cancellation, and combined resource limits before enabling a second Worker.

## 6. Non-goals and safety boundaries

- No production deployment based solely on a video, demo, model benchmark, or Claude recommendation.
- No automatic remote source-code upload.
- No automatic model/provider switching that bypasses policy.
- No autonomous merge in the MVP.
- No installation of unreviewed skills, dependencies, or external repositories.
- No assumption that a device demo proves a production-grade runtime.

## 7. Evidence and provenance register

| Item | Current status | Evidence needed before implementation |
|---|---|---|
| Resource-Aware Inference Layer | Accepted architectural direction from conversation | Final ADR and measurable MVP acceptance criteria |
| Adaptive Model Fleet | Accepted architectural direction from conversation | Candidate schema and qualification evidence format |
| Factory-owned Custom Delegation | Accepted architectural direction from conversation | Coordinator/Worker contract and lifecycle tests |
| Context Engineering | Accepted architectural direction from conversation | Context policy, budget tests, leakage tests |
| Orchestrator–Workers | Accepted architectural direction from conversation | Lease, isolation, conflict, and cancellation tests |
| smolmaxxing | Research lead from video discussion | Exact upstream URL/commit, license, reproducibility, device matrix |
| Matt Pocock skills | User-requested engineering practice | Pinned skill versions/digests and review of each skill |

## 8. Source completion needed

The repository currently records conclusions available in conversation memory. To make this a fully auditable research archive, attach or link:
- Exact Claude conversation exports or final decision summaries.
- Exact video URLs/titles and timestamps.
- The precise smolmaxxing upstream repository URL and commit inspected.
- Any additional demos or tools the user wants retained.

Until those sources are added, this document must be read as a conversation-recovered synthesis, not a claim that every source was independently re-verified.
