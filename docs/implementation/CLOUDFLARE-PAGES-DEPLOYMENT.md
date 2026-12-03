# Cloudflare Pages static/SPA provider adapter

The first provider adapter accepts **prebuilt static/SPA output only**. It does not run a project build, package manager, Git command, or shell process. The caller must have obtained the output from a separately qualified Worker and verified its immutable build artifact digest.

## Current implementation

- Scans the output directory and rejects symlinks, special files, unsafe paths, .env* files, private-key files, missing root index.html, files above 25 MiB, more than 20,000 files, or more than 100 MiB total.
- Builds a deterministic SHA-256 content manifest. Cloudflare's Direct Upload API uses its provider content hash as the asset key; SHA-256 remains the Factory-side integrity digest.
- Requests a short-lived project upload JWT, checks which assets are missing, uploads only missing assets in bounded batches, registers the complete hash set for future deduplication, and creates a deployment from the prebuilt manifest.
- Requires an exact one-time Factory approval before any provider request. The approval binds project, WorkItem, environment, provider project, branch, commit SHA, artifact digest, plan digest, and previous deployment ID.
- Polls deployment status, performs HTTPS health checks only on the returned pages.dev URL, and can roll back staging/production when a previously successful deployment ID is supplied and the new health check fails.
- Preview, staging, and production are mapped to three distinct, pre-created Pages projects. Staging uses that project's production deployment environment; Preview uses preview; Production uses production.

## Create an approval before deployment

Use plan_static(...) to produce a deterministic approval request without network access. The returned action, subject_digest, and scope are the exact values to pass to the existing approval service or CLI. Do not edit any scope field after the plan is produced.

The approval request uses:
- action: deploy.preview, deploy.staging, or deploy.production
- digest: the plan SHA-256
- scope: every exact field returned by plan_static(...), including project_id and work_item_id

The `DeploymentRunAuthorizer` consumes the approval atomically and creates the persistent deployment run through Factory's exact action/digest/scope checks. The broker requires a trusted owner identity callback before this consumption. The callback is invoked exactly once, immediately before approval consumption and before the first provider request. An expired, denied, revoked, mismatched, or already-consumed approval stops before the first provider API request.

### Trusted host identity binding

A production host must create one `TrustedHostIdentity` instance per authenticated owner request. First call `plan_static(...)`, then bind the signed assertion audience to the exact plan:

```text
software-factory:deployment:<action>:<subject_digest>
```

Pass a callback equivalent to:

```python
approval_identity_check=lambda: host_identity.authorize_deployment(
    action=plan["action"],
    subject_digest=plan["subject_digest"],
)
```

The assertion must carry the `owner` role, a pinned trusted signer, and the current session-binding digest. The request-scoped identity object is single-use. Do not reuse it for another deployment or plan. If the output changes after planning, the plan digest changes and the identity audience no longer matches.

## Explicit limitations

- CLI plan/deploy commands and read-only ledger inspection are available. The deploy command is fail-closed unless the current host has a trusted qualified sandbox report and a trusted owner identity provider; automatic project provisioning is not enabled.
- The persistent deployment-run/promotion ledger and broker are implemented. They bind one consumed approval to an immutable run, enforce Preview → Staging → Production promotion of the same artifact digest and commit, record health-check outcomes, and permit rollback only to a Factory-recorded Healthy release for the same project/environment.
- The ACA runtime now defines a bounded build-output collection contract. When a provider client returns a build archive, the runtime verifies its archive and manifest digests, source repository/commit provenance, file count, safe extraction, root `index.html`, and rejects secret-bearing paths/files before storing the immutable archive and descriptor in ArtifactStore. The concrete sync ACA Sandbox SDK adapter now implements disk-image verification, deny-all sandbox creation, workspace transfer, bounded execution, and build-output collection. `sf artifact materialize-build` verifies the stored descriptor/archive and extracts a new local Pages input directory; the operator must still invoke the separate deployment plan/approval/deploy flow. The SDK adapter is not yet configured against a sandbox group or a signed independent G-A/G-B proof.
- A successful API upload is not a successful release. Require provider status success and a healthy HTTPS check.
- If Production health fails and no previous successful deployment ID is supplied, the result is recovery_required; the adapter does not pretend rollback happened.
- Live deployment remains disabled until a concrete ACA Sandbox client and isolated build runtime are qualified, build outputs are exported and verified into immutable Factory artifacts, a trusted owner identity provider is integrated, operator-configured Pages projects/credentials are supplied, and a disposable end-to-end promotion/rollback drill passes.

## Owner setup requirements

1. Create three separate Cloudflare Pages Direct Upload projects manually: Preview, Staging, and Production. Do not enable automatic Git deployments.
2. Verify the account plan and limits. Do not upgrade or bind paid Workers/Functions automatically.
3. Create a narrowly scoped Cloudflare API token with Pages Write and the required read access. Supply it only to the trusted deployment broker, never to Worker/project code.
4. Keep the API token in the approved secret source; never commit it or include it in the Factory backup.
5. Configure the project names and account ID only after reviewing the target account and confirming the projects are disposable for the first drill.

The adapter intentionally does not create or delete Cloudflare projects and does not provision any cloud resources.


## CLI workflow

Configure these environment variables in the trusted operator shell (never in project code or a committed file):

- CLOUDFLARE_ACCOUNT_ID
- CLOUDFLARE_API_TOKEN (required only for deployment)
- SF_PAGES_PREVIEW_PROJECT
- SF_PAGES_STAGING_PROJECT
- SF_PAGES_PRODUCTION_PROJECT

Generate a deterministic plan without network access:

    sf deployment plan --artifact-dir dist --environment preview --branch feature/demo --commit-sha SOURCE_SHA --project-id FACTORY_PROJECT_ID --work-item-id WORK_ITEM_UUID

Request approval using the exact action, subject digest, and scope returned by the plan. Then deploy:

    sf deployment deploy --artifact-dir dist --environment preview --branch feature/demo --commit-sha SOURCE_SHA --project-id FACTORY_PROJECT_ID --work-item-id WORK_ITEM_UUID --approval-id APPROVAL_UUID

For staging and production, provide the previous successful deployment ID when one exists. Promotion is rejected unless the same artifact digest and commit are Healthy in the lower environment. The deploy command also requires both a qualified sandbox host and a configured trusted owner identity provider; on the current unqualified Codespaces host it must refuse before consuming approval or contacting Cloudflare.

Inspect the persistent run ledger with sf deployment status, sf deployment list, and sf deployment show. These inspection commands are read-only.


## Materialize a verified build output

After a qualified sandbox runtime returns a build descriptor digest, materialize it into a new directory before planning a Pages deployment:

    sf artifact materialize-build --root ~/.software-factory/artifacts --descriptor-digest DESCRIPTOR_SHA256 --destination dist

The command verifies the content-addressed descriptor and archive, source repository/commit provenance, manifest digest, file count, safe extraction rules, protected-file exclusions, and root `index.html`. The destination must be new and remain within the current working directory. It never executes project code. The provider client must still implement `collect_build_output`; the current repository does not provide that concrete ACA SDK adapter.
