# Persistent Deployment Ledger

## Purpose

The deployment ledger is the Factory's durable record of provider deployment attempts and environment promotion. It prevents a provider-side deployment from being treated as a successful release merely because an API returned a deployment identifier.

## Schema v18

The deployment_runs table records:
- Factory project and WorkItem
- one exact consumed deployment approval
- provider and preconfigured target project
- environment and deployment profile
- source branch and commit SHA
- immutable artifact digest and plan digest
- previous provider deployment ID, when present
- provider deployment ID and URL
- lifecycle status, health status, rollback status, timestamps, and optimistic version

The database trigger rejects inserts unless the referenced approval is already Consumed and its action, subject digest, project, WorkItem, provider, target, environment, branch, commit, artifact digest, plan digest, and previous deployment ID all match the new run. The trigger also prevents immutable-field changes, invalid status transitions, version skipping, and deletion.

## Lifecycle

- Prepared: exact approval consumed and durable run created in one SQLite transaction.
- Deploying: provider deployment ID and URL recorded.
- Healthy: provider reports success and the configured HTTPS health check passes.
- Failed: provider deployment fails before a release is accepted.
- RolledBack: health check failed, the prior release was restored, and the rollback health check passed.
- RecoveryRequired: provider outcome is uncertain, rollback failed, or no prior release exists after an unhealthy production/staging deployment.

Every transition updates the run with an optimistic version check and appends a Factory event. A stale writer cannot silently overwrite a newer deployment state.

## Promotion policy

- Preview is the first environment and has no rollback target.
- Staging can be prepared only after a Healthy Preview run exists for the exact same artifact digest and commit SHA.
- Production can be prepared only after a Healthy Staging run exists for the exact same artifact digest and commit SHA.
- Each environment requires its own exact, expiring, one-time approval.
- Reusing an approval for a different target, environment, artifact, commit, or previous deployment is rejected.

## Current implementation boundary

The schema, atomic approval consumption, passphrase-protected local owner identity, immutable signed approval bindings, state transitions, audit events, promotion-order checks, and Cloudflare Pages deployment broker are implemented. The broker consumes exact approvals through DeploymentRunAuthorizer, persists the run before provider calls, verifies provider status and HTTPS health, and records rollback/recovery outcomes. The ledger and broker still do not qualify the build runtime or prove a live provider rollback drill.

Live deployment remains disabled until:
1. the operator initializes a passphrase-protected local owner identity with `sf owner-identity init`; deployment approvals are signed against the exact action, digest, scope, decision, and version, and the immutable binding is required by the database trigger;
2. the isolated build runtime is qualified;
3. owner-configured Preview, Staging, and Production Pages projects and a least-privilege token are available;
4. a disposable Preview → Staging → Production run with a forced health-check failure and verified rollback passes;
5. the operator reviews the resulting event trail and recovery procedure.

No provider project is provisioned, no credentials are stored in the repository/database, and no deployment is initiated by the schema migration. Read-only CLI inspection is available through sf deployment status/list/show.
