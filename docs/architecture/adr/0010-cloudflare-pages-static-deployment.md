# ADR-0010: Cloudflare Pages as the First Static/SPA Deployment Adapter

**Status:** Accepted; provider adapter and persistent approval-gated broker implemented; account provisioning and live deployment remain disabled  
**Date:** 2026-12-03  
**Scope:** Static and prebuilt SPA assets only

## Context

The Factory needs a real provider adapter for progressive Preview → Staging → Production delivery, but it must remain local-first, avoid recurring spend, never run project build scripts on the Factory host, and keep provider credentials outside Worker workspaces.

Cloudflare Pages exposes a REST API for Direct Upload, deployment status, and production rollback. The Direct Upload workflow accepts already-built assets and therefore fits the Factory's future boundary: project build happens only inside a qualified Worker runtime; the deployment broker uploads the resulting immutable build artifact.

## Decision

1. **First provider:** implement Cloudflare Pages Direct Upload for prebuilt static and SPA assets only. Do not use Git-connected builds or provider-side build commands in the first adapter.
2. **Profiles:** support only Static and SPA. Serverless, Fullstack, and Containerized profiles remain unsupported by this adapter until separate runtime, secrets, database, and rollback contracts are approved.
3. **Environment mapping:** use three pre-created, owner-controlled Pages projects:
   - Preview project: create deployment with the `preview` environment.
   - Staging project: use its own project with the `production` environment.
   - Production project: use the `production` environment.
   This avoids treating a preview URL as a staging environment and keeps staging rollback isolated from production.
4. **Provider projects:** the Factory does not create, delete, rename, or reconfigure Cloudflare projects automatically in the first release. The owner creates and configures the three projects manually, with automatic Git deployments disabled.
5. **Artifact boundary:** the adapter accepts only a prebuilt, immutable static artifact with a validated manifest. It must reject symlinks, path traversal, special files, oversized files, excessive file counts, invalid MIME metadata, and a manifest/artifact digest mismatch. It must not execute build scripts or package managers.
6. **Credentials:** use a narrowly scoped Cloudflare API token with Pages Write and read access required for deployment inspection. Keep the token in the trusted deployment broker's secret source only; never expose it to Workers, project code, build processes, logs, or approval scopes. Use the short-lived project upload token for asset upload.
7. **Approval and release order:** every environment requires an exact, expiring `deploy.<environment>` approval bound to the deployment plan digest, artifact digest, project, and environment. Staging and Production require a healthy lower-environment release of the same artifact digest. Production deployment is never automatic.
8. **Health and rollback:** after deployment, poll the provider status until a terminal success/failure state, then run configured HTTPS health checks against the exact returned deployment URL. Stop on failure. Production and staging projects can be rolled back to their previous successful production deployment; preview deployments are disposable and are not rollback targets. If rollback cannot be confirmed, mark the run RecoveryRequired and block further promotions.
9. **Cost posture:** the adapter is designed for a Cloudflare Free account and prebuilt asset uploads, not paid Workers compute. The owner must verify the account's current plan and usage before enabling it. Do not upgrade the account, create paid services, or set paid bindings automatically.

## Verified provider constraints (2026-12-03)

- Pages is available on all Cloudflare plans. The Free plan currently documents 500 builds/month and one concurrent build; deployments are retained for 30 days, with the 100 most recent and current production deployment retained longer.
- Direct Upload supports up to 20,000 files and 25 MiB per file through Wrangler. The API uses an upload token and asset hash/upload endpoints.
- A Direct Upload project cannot later be switched to Git integration; create a separate project if that model is needed.
- Pages rollback applies to a previous successful production deployment; preview deployments are not valid rollback targets.
- Workers Free currently documents 100,000 requests/day and 10 ms CPU per invocation. The first Pages adapter does not opt into paid Workers or Functions.

## Alternatives considered

- **Cloudflare Git-connected builds:** rejected for the first adapter because the provider would execute project build scripts outside the Factory's independently qualified Worker boundary and may have project build environment variables.
- **Direct Wrangler CLI on the Factory host:** rejected because it would add a host-side process execution path and extra Node/npm dependencies.
- **Vercel/Netlify first:** deferred; compare their current free-tier limits and rollback/API contracts before adding another provider.
- **One project for all environments:** rejected because Preview and Production have different provider semantics and rollback support; separate staging project gives a clean promotion boundary.

## Consequences

Positive:
- Free-first, vendor-neutral adapter seam with no provider-side build execution.
- Exact immutable artifact handoff, status polling, health checks, and rollback can be tested without live credentials.
- Preview, staging, and production are separate deployment targets.

Negative:
- Owner must create and configure three Pages projects and provide a scoped API token.
- Static/SPA only; dynamic backend, databases, secrets, and containers are not supported.
- Direct Upload project type is a one-way choice relative to Git integration.

## Follow-up / enablement gates

- [x] Implement a fake-transport-tested Pages REST client and provider adapter.
- [x] Add deterministic asset manifest, hash deduplication, upload batching, response validation, and deployment polling.
- [x] Integrate the adapter with the persistent deployment broker and exact one-time approval consumption.
- [x] Add tests for health-check failure, rollback success/failure, idempotency, and same-artifact environment promotion.
- Keep live deployment disabled until the Worker runtime is qualified, the owner configures the three projects and token, and a disposable Preview → Staging → Production drill with rollback passes.


## Provider references

- Pages REST API and API-token permission model: https://developers.cloudflare.com/pages/configuration/api/
- Direct Upload workflow and constraints: https://developers.cloudflare.com/pages/get-started/direct-upload/
- Create deployment API and manifest contract: https://developers.cloudflare.com/api/resources/pages/subresources/projects/subresources/deployments/methods/create/
- Upload-token API: https://developers.cloudflare.com/api/resources/pages/subresources/projects/methods/get_upload_token/
- Missing-assets API: https://developers.cloudflare.com/api/resources/pages/subresources/assets/methods/check_missing/
- Upsert asset hashes API: https://developers.cloudflare.com/api/resources/pages/subresources/assets/methods/upsert_hashes/
- Asset upload API: https://developers.cloudflare.com/api/resources/pages/subresources/assets/methods/upload/
- Deployment status API: https://developers.cloudflare.com/api/resources/pages/subresources/projects/subresources/deployments/methods/get/
- Production rollback API: https://developers.cloudflare.com/api/resources/pages/subresources/projects/subresources/deployments/methods/rollback/
- Pages limits: https://developers.cloudflare.com/pages/platform/limits/
- Workers Free limits (relevant only if Functions are later enabled): https://developers.cloudflare.com/workers/platform/limits/
