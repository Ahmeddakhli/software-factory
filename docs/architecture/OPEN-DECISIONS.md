# Open Technical Decisions

**Related baseline:** Software Factory Architecture Blueprint v1.0.0  
**Purpose:** Keep implementation choices visible without reopening settled product/architecture decisions.

| ID | Decision | Options to evaluate | Minimum acceptance evidence | Owner |
|---|---|---|---|---|
| O-001 | SQLite access layer | SQLAlchemy; direct SQL with a small repository layer | Migration tests, transaction behavior, concurrency, typing, maintainability | Factory owner |
| O-002 | Linux worker isolation | Bubblewrap; rootless Podman; another qualified mechanism | Host-file denial, network egress, process/resource limits, symlink/path escape, secret isolation, cleanup | Factory owner |
| O-003 | Default coding agent | OpenCode; Aider | Same-task benchmark, headless operation, structured output, sandbox compliance, no push/merge | Factory owner |
| O-004 | Local model baseline | Ollama-compatible models and other permitted local providers | Correctness, context handling, hardware fit, latency, privacy, resource usage | Factory owner |
| O-005 | Identifier generator | UUIDv7 library; UUIDv4 | Python-version compatibility, maintenance, uniqueness and ordering requirements | Factory owner |
| O-006 | State transition guards | Explicit transition table for WorkItem, Attempt, Verification, Review, Approval | Positive/negative transition tests, concurrency and recovery tests | Factory owner |
| O-007 | Backup protection | Encrypted archive and local key strategy | Backup/restore drill, key-loss procedure, access-control review | Factory owner |
| O-008 | Hosting provider selection | Provider adapters selected per app profile | Current price, quotas, persistence, region, cold starts, data location, rollback support | Factory owner |
| O-009 | GitHub App permissions | Minimum repository permissions and webhook event allowlist | Integration tests and proof that unrelated repository actions are unavailable | Factory owner |
| O-010 | Resource profiles | CPU, RAM, disk, process count, runtime, retry ceilings | Measurement and stress tests on target Linux machine | Factory owner |

## Rules

1. Do not ask the owner to decide facts that can be measured or researched.
2. Do not silently turn a candidate into an approved dependency.
3. Prefer the simplest option that satisfies the security and reliability requirements.
4. Do not install tools or activate paid services as part of a decision spike without explicit authorization.
5. Record the evidence and decision in an ADR when the trade-off is hard to reverse or surprising to future maintainers.
