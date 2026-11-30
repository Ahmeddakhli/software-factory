# ADR-0003: Worker Isolation and Trust Boundary

**Status:** Accepted  
**Date:** 2026-12-01

## Context

Coding agents process untrusted repository content and may execute tools or package scripts. A separate directory or Git worktree does not prevent host access, credential theft, or network exfiltration.

## Decision

Workers run only in isolated disposable runtimes. Network is deny-by-default. Factory owns raw credentials and mediates authorized external actions. Workers receive task-scoped capabilities and cannot access Factory Core, other projects, production secrets, or Git push/merge credentials.

Project content, Skills, MCP responses, webhooks, and Worker outputs are untrusted data. Policy enforcement occurs in code through the Policy Engine, Tool Gateway, runtime controls, and patch validation.

Package installation is permitted inside the sandbox subject to egress policy and dependency audit; host OS package installation is prohibited.

## Alternatives considered

- **Prompt-only security:** rejected because prompts cannot enforce OS or network permissions.
- **Git worktree only:** rejected because it is not an isolation boundary.
- **Unrestricted shared network:** rejected because it permits uncontrolled egress.

## Consequences

Positive:
- Clear separation between untrusted execution and Factory authority.
- Reduced blast radius for compromised agents and package scripts.

Negative:
- Local sandbox implementation is a critical engineering task.
- Some workflows may need explicit broker-mediated capabilities.

## Follow-up

Qualify a Linux isolation mechanism with adversarial tests for host files, Factory Core, secrets, egress, symlinks, process limits, and cleanup. No Worker is production-qualified before the proof suite passes.
