# ADR-0020: Security hardening execution boundaries

- **Status:** Accepted for this hardening effort
- **Date:** 2026-12-07
- **Context:** The requested roadmap includes changes to lease/fencing enforcement, approvals, sandbox qualification, provider invocation, and signed evidence. These are security boundaries, not ordinary refactors.

## Decision

1. Preserve the Factory Constitution and operating workflow as higher-priority policy. A blanket instruction to proceed without approval does not authorize changing security-boundary behavior, trusting caller assertions, merging, deploying, spending money, or sharing data externally.
2. Keep real provider calls and billable cloud experiments out of automated hardening. Use fake transports and disposable local test data.
3. Preserve signed local sandbox evidence and protected private keys. The owner signs only a freshly generated, reviewed report digest.
4. Keep unqualified execution fail-closed. A CI runner that lacks required host facilities is not a successful sandbox qualification.
5. Make no security claim based solely on a code review performed by the same author. Independent review must be identified as such.
6. Implement on a feature branch and prepare a PR; do not write to `main` or merge automatically.

## Consequences

- Some gates may remain open after all repository-accessible work is complete.
- Owner-only signing, provider terms/spend decisions, live invocation, and merge approval are explicitly listed in `OWNER-NEXT-STEPS.md`.
- Readiness reports must distinguish implemented, tested, host-qualified, independently reviewed, and owner-approved states.

## Alternatives rejected

- Treating caller-asserted local approvals as authenticated owner approval.
- Editing signed local-5 evidence or fabricating a signature.
- Running generated code outside the qualified sandbox.
- Calling a failed or unsupported host CI smoke test a qualification pass.
- Merging a security-sensitive change without review and explicit owner approval.
