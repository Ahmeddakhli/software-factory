# ACA Sandbox G-A Evidence Canary

## Scope

\`AcaSandboxGACanary\` is a one-shot infrastructure evidence collector for the
Azure Container Apps Sandboxes pilot. It is **not** the Worker runtime and it
never executes project code. Its only guest command is a fixed diagnostic
probe embedded in the Factory package.

The canary creates one temporary disk image from the plan's digest-pinned OCI
reference, then creates one XS sandbox with a fixed Python sleep entrypoint.
This overrides the image's normal Worker entrypoint, so Worker startup code
cannot run before network restrictions are applied. The canary fetches the
complete structured egress policy, sets HTTP Deny + Full inspection, TDS Deny,
and TCP/UDP transport Deny with no allow rules, writes the complete policy
back, and verifies all three sections before running the fixed diagnostic
probe. It then deletes the sandbox and temporary disk image and verifies both
are absent. It does not create a resource group, sandbox group, role
assignment, VNet, registry credential, managed identity, volume, or snapshot.

## Mandatory gates

Before any Azure side effect, the caller must:

1. Pass \`validate_aca_sandbox_plan\`; the plan digest, subscription region
   allowlist, immutable image reference, tier, one-sandbox limits, network,
   identity, persistence, current pricing evidence, and recomputed cost
   estimate are checked.
2. Explicitly set \`authorize_live_provisioning=True\`.
3. Explicitly acknowledge \`acknowledge_no_provider_spend_cap=True\`.
4. Supply \`max_approved_spend_usd\` greater than or equal to the plan estimate.
5. Supply a read-only group snapshot verifier. The included SDK snapshot
   loader reads the group, VNet connections, and current sandboxes; the
   verifier checks resource ID and region, succeeded provisioning state,
   exactly one maximum sandbox, bounded default timeout, no managed identity,
   no VNet connections, and no pre-existing sandboxes.
6. Supply an image-attestation verifier that binds a trusted signer to the
   exact OCI digest in the plan. The included owner-signed verifier checks the
   builder repository/workflow, commit, run ID, timestamp, signature digest,
   and Ed25519 signature against the configured trust store. The owner must
   independently inspect the corresponding build run before signing.

The caller-provided spend ceiling is a local approval check only. Azure does
not enforce it as a hard billing cap. A live run can incur charges even when
the sandbox is deleted promptly. No live Azure resources are created by CI.
The SDK client factory is lazy, requires Python 3.13+, pins SDK version 1.0.0b1, and accepts a caller-supplied TokenCredential;
it does not create or persist Azure credentials. The data-plane SDK does not
manage sandbox groups: the snapshot loader uses the separate Azure Resource
Manager client (Microsoft.App sandboxGroups API version 2026-07-01) to read
the group and VNet-connection ARM resources. The group snapshot digest covers
only observed group properties; per-sandbox HTTP/TDS/transport egress is
separately configured and read back from the sandbox. The CLI uses
`DefaultAzureCredential` locally; no credential is forwarded to the sandbox.

## Egress and lifecycle order

The canary does not upload source or execute project code. Sandbox creation
overrides the image entrypoint with a fixed Python sleep process. This keeps
the image's normal Worker entrypoint from running during the short interval
before egress policy is configured. The canary then fetches the full structured
policy, sets HTTP (Deny + Full inspection), TDS (Deny), and transport (Deny)
with empty rule lists, writes the complete policy back, and reads it back.
It refuses to run even its diagnostic probe if any section differs.

Cleanup is fail-closed:

- The sandbox is deleted first.
- The sandbox group is queried to confirm the sandbox ID is absent.
- Only after sandbox absence is confirmed is the temporary disk image deleted.
- The group is queried again to confirm the disk image ID is absent.
- If sandbox deletion cannot be confirmed, the disk image is deliberately
  retained rather than deleting a disk that may still be attached. The report
  marks cleanup as failed.

Unique run labels and disk-image names allow recovery if a create operation
times out after Azure created the resource but before the SDK returned its ID.

## Evidence interpretation

The canary writes a content-addressed evidence bundle to \`ArtifactStore\` and
creates an unsigned G-A proof report whose per-check evidence digests bind to
the bundle contents. It does not sign the report.

The following checks may pass from observed canary evidence:

- \`network_egress_denied\`: deny/full policy readback and all fixed outbound
  TCP probes blocked.
- workspace_write_boundary remains NotRun: guest-only writable-path probes do not establish a host-mounted workspace boundary.
- \`resource_limits\`: sandbox CPU/memory readback matches the planned tier and
  CPU, memory, and PID cgroup limits are finite.
- \`cleanup\`: both sandbox and temporary disk image are deleted and absent.

The following remain \`NotRun\` by design until stronger independent evidence
exists:

- \`filesystem_isolation\`: guest-side checks cannot independently prove the
  microVM-to-host filesystem boundary.
- \`process_namespace\`: namespace inode values inside the guest do not attest
  separation from the host kernel.
- \`policy_integrity\` and \`verifier_integrity\`: this canary executes no
  untrusted project code, so it cannot prove those controls against a hostile
  Worker.

Therefore this canary alone can **never** qualify G-A. A \`not_qualified\`
report is the expected and safe result until the remaining checks have
independent evidence and an independent reviewer's signature, validated against a separately pinned Ed25519 public-key fingerprint. Owner approval keys are explicitly rejected by the runtime qualification gate.

## SDK supply-chain note

The Microsoft ACA Sandbox Python SDK is still a beta/pre-release package and
its PyPI wheel currently has no provenance attestation. The referenced wheel
is azure-containerapps-sandbox==1.0.0b1 with SHA-256
fee08931e201aae54d75cc31558c66d5d7e7b15123b37c4cf074b7085f498a93.
PyPI marks this release as requiring Python 3.13+. Keep the SDK optional and
out of the default Factory install. The group snapshot reader uses the
separate Azure Resource Manager client and the Microsoft.App/sandboxGroups
API version 2026-07-01.

In a separate Python 3.13+ environment, install the stable support clients,
then install the SDK wheel without dependency resolution using the committed
hash lock:

```bash
pip install 'azure-identity>=1.19,<2' 'azure-mgmt-resource>=23,<27'
pip install --no-deps --require-hashes -r requirements/aca-sandbox-sdk.lock
```

The runtime refuses any SDK version other than 1.0.0b1. The hash pins the
wheel bytes but does not replace source review or provenance verification.
Do not install a floating version in CI or a production worker image.

## Current status

- Plan validation, lazy SDK client construction, read-only group snapshot
  loading, owner-signed image attestation, and canary orchestration are
  implemented.
- Unit tests use fake clients; they do not contact Azure and do not prove the
  service's live isolation behavior.
- No Azure sandbox or disk image has been provisioned by this change.
- No project Worker execution is enabled.


## CLI workflow

The repository exposes two explicit commands, but does not yet build or publish
the Worker image itself:

1. Create a dedicated owner attestor key/trust-store entry using
   `sf sandbox init-attestor --signer-id image-owner --private-key ~/.software-factory/attestation/image-ed25519.pem --trust-store ~/.software-factory/trust/attestors.json`.
2. Independently inspect the exact image digest and the corresponding CI build
   run. Then sign that reviewed digest with
   `sf sandbox attest-image --image-reference REGISTRY/IMAGE@sha256:DIGEST --image-digest sha256:DIGEST --workflow .github/workflows/ACTUAL-BUILD.yml --commit-sha COMMIT --run-id RUN_ID --signer-id image-owner --private-key ~/.software-factory/attestation/image-ed25519.pem --output image-attestation.json --reviewed`.
3. After creating and reviewing a current dry-run plan, run
   `sf sandbox canary-aca --plan-file plan.json --image-attestation image-attestation.json --trust-store ~/.software-factory/trust/attestors.json --subscription-id SUBSCRIPTION --resource-group RESOURCE_GROUP --sandbox-group SANDBOX_GROUP --artifact-root ~/.software-factory/artifacts --max-approved-spend-usd APPROVED_USD --expected-workflow .github/workflows/ACTUAL-BUILD.yml --report-output aca-g-a-report.json --authorize-live-provisioning --acknowledge-no-provider-spend-cap`.

The workflow path is deliberately required rather than defaulted to a
non-existent build pipeline. The owner signature records manual review; it is
not a substitute for GitHub/Sigstore build provenance. The canary command's
zero exit status means the one-shot operation completed without a failed
observed control and cleaned up its resources. It does **not** mean G-A is
qualified; inspect `g_a_qualified` and the per-check statuses in the report.



Plan and image-attestation JSON inputs, plus JSON files created by the CLI output/report helpers, are confined to the current working directory. Parent-directory traversal, symlink components, and overwriting existing output files are rejected; use relative paths from the repository root (or run the CLI from a dedicated working directory). The separate attestor trust-store and private-key paths are managed by the attestation workflow; keep them in a private directory with restrictive filesystem permissions.
