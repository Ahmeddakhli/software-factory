# Dyad Reference Assessment for Software Factory V6

**Date:** 2026-12-01  
**Reference repository:** `dyad-sh/dyad`  
**Reference ref inspected:** `main` (source paths resolved from the current GitHub default branch; several inspected files resolve to commit `fc5d8c1fde58c411c5b143f0af8130f9e9479ea9`)  
**Factory repository:** `Ahmeddakhli/software-factory`  
**Assessment type:** Read-only architecture and source review. No Dyad code was copied, no Factory runtime code was changed, no project code was executed, and no TransitX repository was accessed.

## Executive decision

**Use Dyad as a design and implementation reference, not as the Factory execution engine or sandbox.**

Dyad has valuable engineering patterns for local project workspaces, Git/worktree coordination, model-provider catalogs, scoped host capabilities, consent flows, operation lifecycle coordination, and explicit tool safety review. These are relevant to gaps already identified in Factory V6.

However, Dyad explicitly documents that its MustardScript guest is in-process and is **not a hard security boundary**. Its optional shell capability runs commands on the user's host and explicitly has no filesystem sandbox. These are incompatible with Factory's G-A requirement for a qualified OS-level isolation boundary and trusted attestation. Dyad must not be treated as evidence that G-A has passed.

Dyad's documented product scope is JavaScript-based applications. Its FAQ says it does not currently support PHP or Ruby projects. This makes it unsuitable as the direct builder/runtime for the PHP/Laravel TransitX candidate if TransitX is confirmed to use that stack.

## What was inspected

- `README.md` — project positioning and license split.
- `package.json` — current package version, dependencies, and runtime/test scripts.
- `docs/security.md` — MustardScript capabilities and explicit security-boundary limitations.
- `src/ipc/utils/sandbox/capabilities.ts` — app-relative path checks, symlink containment, protected paths, dotenv redaction, bounded reads, and host capability surface.
- `src/shared/shell_capability.ts` — conditions for enabling host shell and explicit host-execution semantics.
- `src/prompts/shell_review_policy.ts` — independent safety review, ask/block/allow decisions, untrusted-input handling, and consent constraints.
- `rules/local-agent-tools.md` — operational constraints for local agent tools and worker-thread script execution.
- `rules/git-workflow.md` — Git workflow guidance.
- `rules/app-operation-coordination.md` — resource-domain coordination for repository refs/worktrees, runtime, tests, and other app operations.
- `src/ipc/shared/language_model_helpers.ts` — built-in/custom/local provider and model catalog aggregation.
- Official Dyad documentation for local models, model providers, FAQ, import workflows, and releases.

## Findings and applicability

### 1. Local workspace and project import — useful pattern

Dyad supports local-folder and GitHub project import, including in-place import, preserving a project's original directory. Its apps are ordinary local Git repositories. This supports a useful Factory design principle: project workspace identity should be explicit and separate from the agent session.

**Factory adaptation:**
- Add a first-class workspace/worktree manager only after the G-A/G-B security boundary is proven.
- Keep the canonical project checkout immutable during task execution; create a disposable task worktree from a recorded base commit.
- Record workspace ID, base commit, worktree path, and resulting patch/artifact digests in the existing WorkItem and audit trail.
- Never allow a Worker to choose arbitrary host paths.

### 2. Git and operation coordination — strong reference

Dyad's operation coordinator models distinct resources such as repository refs, repository worktree, runtime, runtime configuration, and test files. It requires atomic acquisition of all resources an operation touches and waits for all subprocesses to settle before releasing claims. This is a useful reference for preventing races between Git snapshots, file mutation, tests, preview startup, and cleanup.

**Factory adaptation:**
- Reuse the resource-domain concept, not Dyad's app-specific implementation.
- Map Factory resources to project checkout, task worktree, artifact store, runtime instance, test inputs, and deployment target.
- Keep lease/fencing ownership in Factory's existing dispatch model.
- Require cancellation and timeout cleanup to confirm process-tree settlement before releasing a worktree or capability lease.

### 3. Tool capability and filesystem policy — useful but insufficient as sandbox proof

Dyad's capability layer rejects absolute/home/UNC paths and traversal, resolves symlinks, checks containment under the app root, denies sensitive paths (including Git metadata, package-manager credentials, SSH/AWS/config directories, key and PEM files), redacts dotenv values, and bounds reads/output. Writes have additional mutation-path checks and reject protected paths.

These are good defense-in-depth patterns for Factory's Tool Gateway. They are not OS isolation: path checks inside an application process cannot by themselves constrain arbitrary native processes, kernel interfaces, inherited descriptors, or host shell commands.

**Factory adaptation:**
- Implement equivalent path/capability tests inside the qualified sandbox and host-side gateway.
- Add adversarial tests for symlink swaps/races, hard links, mount points, path case behavior, archive extraction, and cleanup.
- Keep secrets outside the Worker filesystem and environment by default; use narrowly scoped injected capabilities where needed.
- Do not port in-process guest execution as the trusted runtime.

### 4. Shell execution — explicitly reject as Factory's sandbox

Dyad's shell guidance states that commands execute on the user's host, not in a filesystem sandbox. It applies independent command review and requires one-time approval for consequential actions, but approval and LLM review do not create isolation.

**Factory decision:** never use Dyad's host shell execution mode as the Factory Worker runtime. Factory Workers must execute only inside a separately qualified sandbox with deny-by-default filesystem/network/resource controls. A review/approval layer remains necessary but is not a substitute for isolation.

### 5. Agent tool execution — borrow protocol, not authority model

Dyad separates tool availability, validation, consent, execution, mutation tracking, and user-visible result cards. Its shell policy treats repository content, model arguments, paths, and tool outputs as untrusted evidence. It also distinguishes a genuine execution failure from a denied or blocked action, preventing denial from being used as a reason to retry through a weaker path.

**Factory adaptation:**
- Preserve the same separation in the Tool Gateway: validate → authorize → execute → record evidence.
- Treat all repository files, prompts, generated commands, and tool output as untrusted data.
- Never turn policy denial, missing consent, lease expiry, or sandbox rejection into a fallback execution.
- Record exact operation arguments, policy decision, lease/fencing identity, result digest, and bounded output.
- Continue to require digest-bound approvals for consequential external effects.

### 6. Model providers — useful adapter/catalog reference, not Resource-Aware Inference

Dyad has a broad provider catalog, custom OpenAI-compatible providers, and local provider integrations. Its local-model documentation supports Ollama and LM Studio. The inspected helper merges built-in provider metadata with custom providers and model catalog entries.

This is useful for provider adapter discovery and catalog representation. It does not establish Factory's required automatic selection based on task quality, CPU/RAM/GPU, latency, cost, privacy, context capacity, and qualification evidence. Dyad's own docs also warn that local models can be too weak for reliable coding and that free provider tiers can have data-use trade-offs.

**Factory adaptation:**
- Reuse the concept of a provider-neutral adapter registry and model metadata catalog.
- Keep Resource-Aware Inference as a separate policy/routing layer above adapters.
- Require explicit model qualification profiles and measured resource envelopes.
- Make remote egress opt-in per task/policy, and record route rationale and provider/model identity.
- Do not assume a model is privacy-safe because it is free or local-provider-compatible.

### 7. Language/runtime compatibility — not a direct TransitX builder

Dyad's FAQ states that its current app-builder support is JavaScript-based and does not support PHP/Ruby project generation. It is a desktop application rather than a server-side headless Worker platform. Therefore it is not a direct replacement for the Factory's language-agnostic Worker adapter, nor a suitable default execution environment for a PHP/Laravel application.

**Factory decision:** keep language/runtime selection in the project manifest and Worker adapter contract. Do not introduce React/Vite assumptions into TransitX onboarding.

### 8. Licensing and dependency caution

Dyad's README states that code outside `src/pro` is Apache-2.0, while `src/pro` is under Functional Source License 1.1 with Apache-2.0 change date terms. The package metadata reports MIT, but the repository's path-specific license notice governs source files. Do not copy code until the exact source path's license and all relevant dependencies are reviewed. This report recommends patterns, not code transplantation.

## Factory V6 decision matrix

| Dyad area | Decision | Factory target |
|---|---|---|
| Local project import/in-place workspace | Adapt concept | Workspace manager after G-A |
| Git checkpoints/worktrees | Adapt concept | Task worktree manager |
| Resource-domain operation coordination | Strongly adapt | Coordinator and lifecycle safety |
| Path/symlink/protected-file policy | Adapt as defense-in-depth | Tool Gateway inside sandbox |
| MustardScript in-process guest | Reject as security boundary | Never qualify G-A with it |
| Host shell + LLM safety review | Reject as Worker runtime | Keep review pattern only |
| Consent and tool lifecycle separation | Adapt | Tool Gateway enforcement |
| Provider registry/catalog | Adapt | Resource-Aware Inference adapters |
| Local Ollama/LM Studio | Candidate adapters | Qualify per model and host |
| JavaScript app templates/runtime | Do not impose | Preserve language-neutral project contract |
| Dyad desktop UI | Optional future reference | Not an MVP blocker |

## Updated implementation priorities

This assessment does not change the previously agreed order:

1. **G-A — sandbox proof first.** Discover the actual execution host and qualify filesystem, process, resource, network, secret, policy/verifier integrity, and teardown boundaries. Require trusted signed attestation. Keep real execution disabled on any failure.
2. **G-B — enforce Tool Gateway capabilities inside that qualified sandbox.** Use safe path resolution, exact argv allowlists, no shell, bounded output, minimal environment, and revocation on lease/cancellation/expiry.
3. **One Worker vertical slice.** Add a minimal Coordinator and one qualified Worker adapter; begin with concurrency one and retain two as a hard ceiling.
4. **Independent verification/review.** Bind evidence to exact base and patch digests in a clean environment.
5. **Resource-Aware Inference.** Build provider-neutral adapters and task/resource/model qualification profiles.
6. **TransitX discovery.** Only after the separately authorized repository-access gate; establish the real stack and commands from repository evidence.
7. **First low-risk TransitX task.** End with independent evidence and a Draft PR; no merge or deployment in the first pilot.

## Non-goals

- No Dyad fork or wholesale integration.
- No replacement of Factory Core, approval ledger, policy resolver, dispatch leases, artifact integrity, or evidence records.
- No production code execution until G-A and G-B are passed.
- No change to TransitX or its manifest based on assumptions about its stack.
- No automatic merge/deploy.
- No worker swarm; one Worker first, two maximum.

## Evidence limitations

This was a remote source/document review through the repository's current default branch. No local build, unit tests, runtime experiments, dependency audit, or adversarial security test suite was run against Dyad. The findings establish documented/source-level behavior only, not an independent security certification.

## Sources

- Dyad repository: https://github.com/dyad-sh/dyad
- Security notes: https://github.com/dyad-sh/dyad/blob/main/docs/security.md
- Capability implementation: https://github.com/dyad-sh/dyad/blob/main/src/ipc/utils/sandbox/capabilities.ts
- Shell capability: https://github.com/dyad-sh/dyad/blob/main/src/shared/shell_capability.ts
- Shell review policy: https://github.com/dyad-sh/dyad/blob/main/src/prompts/shell_review_policy.ts
- Operation coordination: https://github.com/dyad-sh/dyad/blob/main/rules/app-operation-coordination.md
- Local agent tools rules: https://github.com/dyad-sh/dyad/blob/main/rules/local-agent-tools.md
- Local models: https://www.dyad.sh/docs/guides/ai-models/local-models
- Model providers: https://www.dyad.sh/docs/guides/ai-models
- FAQ: https://www.dyad.sh/docs/faq
- Import existing projects: https://www.dyad.sh/blog/import-project-ai-app-builder
