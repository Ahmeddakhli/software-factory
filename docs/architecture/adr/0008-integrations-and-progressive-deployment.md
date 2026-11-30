# ADR-0008: Optional Integrations and Progressive Deployment

**Status:** Accepted  
**Date:** 2026-12-01

## Context

The Factory needs GitHub integration first and a long-term path to deployment across different application types, without making any vendor or cloud service a core dependency.

## Decision

GitHub is the first official external integration, preferably through a least-privilege GitHub App, signed webhooks, deduplication, and Factory-controlled Draft PR creation. MCP is optional and read-only-first; all requests pass through policy and are not themselves approvals.

Define Static, Static SPA, Serverless, Fullstack, and Containerized deployment profiles. Support Local/Development, Preview, Staging, and Production profiles architecturally. Enable deployment progressively: Preview, then Staging, then Production only after security, health, rollback, and cost-control proof.

Deployment operations are performed by Factory brokers under per-project/environment policy. Workers never receive production credentials. Application rollback and database recovery are separate operations.

## Alternatives considered

- **Vendor-specific deployment logic in Factory Core:** rejected due to lock-in.
- **MCP as core control plane:** rejected because it is optional and must not become an authority boundary.
- **Production deployment in MVP:** rejected due to unproven security and recovery controls.

## Consequences

Positive:
- Extensible integrations and hosting providers.
- Safe incremental path toward autonomous deployment.

Negative:
- Provider adapters and deployment proof suites add later work.
- Current hosting prices/limits must be rechecked when a provider is selected.

## Follow-up

Implement GitHub first. Defer MCP and actual deployment until the relevant integration/security qualification gates pass.
