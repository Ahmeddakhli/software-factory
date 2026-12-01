# OpenClaw Reference Assessment for Software Factory V6

**Date:** 2026-12-01  
**Reference repository:** `openclaw/openclaw`  
**Reference branch:** `main`  
**Factory repository:** `Ahmeddakhli/software-factory`  
**Assessment:** Source and official-documentation review. No OpenClaw installation, runtime execution, code copying, Factory runtime modification, or TransitX repository access was performed.

## Executive decision

**OpenClaw is a strong candidate for an optional Personal Agent / Human Interface layer around Software Factory, not a replacement for Factory Core, Coordinator, Worker runtime, Tool Gateway, or G-A sandbox qualification.**

Its strongest fit is the user-facing control plane: multi-channel messaging, authenticated Gateway clients, session routing, scheduled triggers, model/provider plugins, agent personas, and a mature tool/approval surface. It could let the owner ask for status, submit bounded requests, receive review/approval notifications, and retrieve artifacts from Telegram or another supported channel.

The central security distinction is non-negotiable: OpenClaw's Gateway is a trusted control plane, while tool execution is a separate execution surface. Its sandboxing is **off by default**, and its documentation explicitly says the sandbox is not a perfect security boundary. Main-session tools can run on the Gateway host. Therefore a default installation must never be connected to Factory write/execute capabilities or a TransitX workspace.

## What was inspected

- `README.md` — project scope, self-hosted deployment, supported channels, telemetry statement, installation and security warning.
- `docs/start/why-openclaw/the-trust-boundary.md` — trusted Gateway vs configured isolated execution, sandbox backends, worker/node model.
- `docs/gateway/sandboxing.md` — sandbox default-off behavior, tool policy precedence, elevated escape hatch.
- `docs/tools/exec.md` — exec mutability, process lifecycle and resource protections.
- `docs/tools/exec-approvals.md` — host approvals, policy/allowlist/approval layering, limits of approval as a security boundary.
- `docs/gateway/security/running-the-audit.md` and `docs/gateway/security/audit-checks.md` — audit checks, threat surfaces, plugin/skill and network exposure controls.
- `docs/concepts/multi-agent.md` — per-agent workspace, auth, sessions and routing; workspace is not itself a sandbox.
- `docs/providers/index.md` — provider catalog, including local model integrations.
- `docs/gateway/protocol.md` — Gateway WebSocket API and roles/scopes.
- Official docs surfaced through the current documentation site.

## Findings

### 1. Gateway as a human-facing control plane — strong fit

OpenClaw uses one long-lived Gateway per host to own channel connections, sessions, routing, events, tools, and operator API access. Messaging channels and clients connect to that Gateway. It supports Telegram, WhatsApp, Discord, Slack, Signal, iMessage, and other channels.

**Factory adaptation:**
- Consider an OpenClaw integration as an optional remote operator interface.
- OpenClaw should submit a typed request to a narrow Factory API; it must not receive direct database, filesystem, Git, shell, or Worker credentials.
- Factory remains authoritative for identity mapping, project permissions, WorkItem state, approvals, and audit events.
- Responses should be read-only by default: status, plans, diffs, test evidence, and artifact links.

### 2. Security posture — useful architecture, unsafe defaults for autonomous coding

OpenClaw explicitly documents that:
- Sandboxing is off by default.
- The Gateway process stays on the host; only tool execution moves into the sandbox when enabled.
- Main-session host tools can run without prompts in the default trusted-operator setup.
- The sandbox materially limits filesystem/process access but is not a perfect security boundary.
- Exec approvals reduce accidental execution risk but are not a per-user authorization boundary or filesystem read-only policy.
- Elevated exec can escape the sandbox.
- External content and inbound messages must be treated as untrusted input.

Its own trust-boundary guide is valuable: trusted control plane, separately configured execution, explicit policy, scoped authority, and no silent fallback from a requested sandbox to host execution.

**Factory decision:**
- Do not connect OpenClaw host exec to Factory execution.
- Do not rely on pairing, prompt instructions, model review, approval prompts, or OpenClaw sandbox alone to qualify G-A.
- If piloted, disable shell/process/filesystem/browser tools not required for the pilot; use a strict tool allowlist and an isolated OpenClaw instance.
- Never expose the Gateway publicly; use authenticated loopback or a deliberately secured private network path.
- Treat messages, attachments, fetched pages, skills, and plugin outputs as untrusted inputs.

### 3. Approval and policy model — useful integration pattern, not a replacement

OpenClaw layers tool policy, execution policy, allowlists, and optional human approvals. The approval system binds approved commands to execution context and checks current authority. However, documentation explicitly states approval is not a filesystem security boundary.

**Factory adaptation:**
- OpenClaw may collect an owner decision, but Factory must independently validate the authenticated principal, WorkItem digest, policy version, expiry, lease/fencing state, and approval scope.
- Translate owner actions into Factory's existing digest-bound approval records.
- An OpenClaw approval event is only an input signal; it is not itself the authoritative Factory approval.
- Revocation, expiry, lease loss, cancellation, or policy denial must prevent execution even if OpenClaw still displays an earlier approval.

### 4. Multi-agent routing and session separation — useful, but not execution isolation

OpenClaw agents can have separate workspaces, auth profiles, state directories, and SQLite session stores. Bindings route channel accounts or senders to agents. However, its docs state that an agent workspace is only a default working directory, not a hard sandbox; absolute paths may still reach host locations unless sandboxing is enabled.

**Factory adaptation:**
- Separate roles can inform a future human-facing assistant, researcher, and reviewer interface.
- Do not equate OpenClaw agent separation with Factory Worker isolation.
- Do not create a swarm. Factory's existing limit remains one Worker initially, two maximum after measurement.
- Keep reviewer independence and evidence validation in Factory, not as a second OpenClaw persona reviewing its own agent's claims.

### 5. Provider catalog and local models — useful reference, not Resource-Aware Inference

OpenClaw has a broad provider catalog including hosted and local providers such as Ollama, LM Studio, llama.cpp, vLLM, and SGLang. It also supports provider/model selection and failover.

**Factory adaptation:**
- Treat the catalog as a discovery reference for future provider adapters.
- Do not delegate model selection to OpenClaw.
- Resource-Aware Inference remains the Factory-owned policy layer that qualifies models by task quality, CPU/RAM/GPU, context, latency, cost, privacy, and measured evidence.
- Any remote model egress must be authorized by Factory policy; OpenClaw's own provider configuration does not grant that authorization.

### 6. Scheduling and notifications — good low-risk value

Gateway automations, cron, webhooks, and channel delivery could support notifications for:
- WorkItem accepted / blocked / awaiting owner approval.
- Verification passed / failed.
- Draft PR ready for review.
- Sandbox qualification status and scheduled health summaries.

These should be read-only event subscriptions or narrowly scoped outbound notifications at first. They must not autonomously trigger production deployment or merge.

### 7. Local privacy claims — qualify carefully

OpenClaw stores its state, credentials, memory, and session data locally, but prompts and context are sent to whichever model provider and chat platforms the operator configures. Its README also documents a daily update check by default; feature statistics are opt-in, and update checks can be disabled.

**Factory decision:** local storage is not equivalent to end-to-end local inference or zero external data transfer. Classify each channel and provider as an egress destination and apply data minimization.

### 8. Licensing and operational cost

The inspected README declares MIT licensing and no paid tier or hosted service from the project. This does not eliminate costs for hosted model APIs, messaging channels, VPS, network tunnels, or operational maintenance. Local models still require adequate hardware.

## Factory V6 integration proposal

| Capability | Decision | Proposed boundary |
|---|---|---|
| Telegram/WhatsApp/chat interface | Candidate integration | OpenClaw → narrow Factory API |
| WorkItem status and notifications | Adapt | Read-only events/status initially |
| Owner approval UX | Candidate | Factory validates and stores authoritative digest-bound approval |
| Gateway session/channel routing | Reference | Never authoritative for Factory permissions |
| OpenClaw skills/plugins | Deny by default | Allowlist and review individually |
| OpenClaw host exec | Reject | No Factory credentials or workspace access |
| OpenClaw sandbox | Optional containment only | Does not qualify Factory G-A |
| OpenClaw multi-agent | Reference only | No Worker swarm |
| Provider catalog | Reference | Factory-owned Resource-Aware Inference |
| Cron/webhooks | Candidate | Notifications only in initial pilot |

## Suggested pilot after G-A/G-B

A separate OpenClaw instance could be tested as a read-only owner interface:
1. Pair only the owner's Telegram account; deny group/public ingress.
2. Use a local-only Gateway bind or secured private access.
3. Disable exec, process, filesystem mutation, browser control, elevated tools, and unneeded plugins.
4. Expose a small Factory API with read-only methods: health, queue, WorkItem status, PR status, verification summary.
5. For approval, have OpenClaw submit a typed decision request; Factory re-authenticates and verifies the exact approval digest before changing state.
6. Record channel identity, Gateway request ID, Factory principal, WorkItem ID, and event receipt.
7. Test spoofed senders, prompt injection in attachments, replay, stale approvals, revocation, and Gateway compromise assumptions.

No production or TransitX project access is part of this pilot.

## Relationship to previous references

- **Bolt.diy:** agent interaction patterns, streaming actions, workbench concepts.
- **Dyad:** local project workspaces, Git/worktree coordination, capability checks.
- **OpenClaw:** multi-channel personal operator interface, Gateway/control-plane client model, notifications and approval UX.
- **Software Factory:** sole authority for project state, policy, approvals, dispatch, sandbox qualification, execution, verification, evidence, and release gates.

## Priority impact

OpenClaw does **not** change the current critical path:
1. G-A sandbox proof and trusted attestation.
2. G-B Tool Gateway enforcement inside qualified isolation.
3. One Worker vertical slice, concurrency one (two maximum).
4. Independent verification/review bound to exact base/patch digests.
5. Resource-Aware Inference implementation.
6. Authorized TransitX discovery and first low-risk task.
7. Optional OpenClaw read-only operator-interface pilot, only after the Factory API boundary exists.

Do not pause G-A to install or configure OpenClaw. It is not a prerequisite for TransitX.

## Non-goals

- No OpenClaw installation or Gateway exposure.
- No code copied or dependency added.
- No Factory runtime, policy, approval, or sandbox changes.
- No direct OpenClaw access to TransitX.
- No autonomous merge, deployment, or production actions.
- No new Worker swarm or expanded concurrency.

## Evidence limitations

This is a remote review of repository source and official documentation. No installation, configuration, penetration test, Docker/Podman/OpenShell qualification, or runtime experiment was performed. Findings describe documented behavior and inspected source, not a security certification.

## Sources

- Repository: https://github.com/openclaw/openclaw
- README: https://github.com/openclaw/openclaw/blob/main/README.md
- Trust boundary: https://github.com/openclaw/openclaw/blob/main/docs/start/why-openclaw/the-trust-boundary.md
- Sandboxing: https://github.com/openclaw/openclaw/blob/main/docs/gateway/sandboxing.md
- Exec tool: https://github.com/openclaw/openclaw/blob/main/docs/tools/exec.md
- Exec approvals: https://github.com/openclaw/openclaw/blob/main/docs/tools/exec-approvals.md
- Security audit: https://github.com/openclaw/openclaw/blob/main/docs/gateway/security/running-the-audit.md
- Security audit checks: https://github.com/openclaw/openclaw/blob/main/docs/gateway/security/audit-checks.md
- Multi-agent routing: https://github.com/openclaw/openclaw/blob/main/docs/concepts/multi-agent.md
- Provider catalog: https://github.com/openclaw/openclaw/blob/main/docs/providers/index.md
- Gateway protocol: https://github.com/openclaw/openclaw/blob/main/docs/gateway/protocol.md
