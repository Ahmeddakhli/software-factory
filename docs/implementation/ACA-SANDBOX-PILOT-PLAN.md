# ACA Sandbox pilot plan (dry-run only)

## Purpose

The `sf sandbox plan-aca` command validates a single-sandbox pilot configuration and estimates cost using regional rates supplied by the operator. It does not authenticate to Azure, call ARM, create a sandbox group, allocate a sandbox, or spend subscription credit.

## Inputs required

- An ACA Sandboxes-supported region that is also allowed by the selected subscription.
- An immutable OCI image reference ending in its exact `sha256` digest.
- A tier and maximum runtime (the first pilot is capped at 600 seconds and one sandbox).
- Current regional vCPU-second, GiB-second, and storage GiB-month rates.
- Image storage size and retention duration.
- An explicit USD planning ceiling (not an Azure-enforced spend cap).

Do not copy rates from another region. Obtain the current values from the Azure pricing source for the target region. If the price cannot be verified, do not generate a plan for provisioning.

## Example

```bash
sf sandbox plan-aca \
  --region uaenorth \
  --allowed-region uaenorth \
  --allowed-region francecentral \
  --image-reference ghcr.io/OWNER/factory-worker@sha256:REPLACE_WITH_64_HEX_DIGEST \
  --image-digest sha256:REPLACE_WITH_64_HEX_DIGEST \
  --tier XS \
  --max-runtime-seconds 120 \
  --vcpu-rate VERIFIED_USD_PER_VCPU_SECOND \
  --memory-rate VERIFIED_USD_PER_GIB_SECOND \
  --storage-rate VERIFIED_USD_PER_GIB_MONTH \
  --image-storage-gib VERIFIED_IMAGE_SIZE_GIB \
  --image-retention-hours 1 \
  --max-cost-usd PLANNING_CEILING_USD \
  --pricing-source-url https://azure.microsoft.com/pricing/calculator/ \
  --pricing-checked-on YYYY-MM-DD
```

The command rejects placeholders and invalid rates; the example is a template, not a runnable price quote. Pricing provenance must point to an HTTPS Microsoft Azure pricing/documentation URL and have been checked within the last seven days.

## Enforced plan posture

- One sandbox and one concurrent sandbox only.
- Egress default action `Deny` with `Full` HTTP traffic inspection and no allow rules; verify HTTP, TDS, and transport defaults are all `Deny` before transfer or execution.
- No VNet, inbound ports, managed identity, or secrets in the guest.
- No auto-suspend or resume in the first canary; create a fresh sandbox and delete it after each attempt.
- No persistent volumes or snapshots.
- Custom image reference pinned to an immutable digest.
- Maximum runtime capped at 600 seconds.
- Cost estimate must not exceed the supplied ceiling.
- Output includes `side_effects: false`, `provisioning_authorized: false`, and `spend_cap_enforced: false`.

## What this does not do

A valid plan is not approval to provision. The planning ceiling is only a threshold for the supplied compute and retained-image estimate; it is **not** a provider-enforced spending cap. The estimate excludes taxes, network charges, and any additional storage or control-plane charges. It is not a G-A pass, does not prove Azure's effective policy, and does not enable RuntimeSupervisor. A separate live pilot authorization must identify a hard operational stop condition and maximum approved spend, then confirm region/quota and current pricing in the Azure portal. After that, the live canary must verify the actual effective egress policy, image identity, resource tier, lifecycle, cleanup, and evidence collection before any Worker execution is enabled.


## Current SDK and service constraints (verified 2026-12-04)

- The current Python SDK release is a preview (`1.0.0b1`), requires Python 3.13+, and has no PyPI provenance. The optional adapter and lazy client factory now exist in `src/software_factory/aca_sandbox_sdk_client.py`; Factory core and CI remain Python 3.12 and do not import the Azure SDK. Before any live use, install the hash-locked wheel in a separate pinned Python 3.13+ environment and complete independent source/hash review. Fake-SDK tests validate the adapter contract but do not qualify the real provider environment.
- The data-plane SDK expects an already-created sandbox group and does not manage the group or its role assignments. Group provisioning and `Container Apps SandboxGroup Data Owner` RBAC are separate owner-controlled setup.
- ACA Sandboxes have unrestricted outbound traffic when no egress policy is configured. Configure deny-default at creation and read back the effective policy. HTTP, TDS, and TCP/UDP transport defaults are separate; all must be deny-by-default.
- The first pilot must not use a VNet or auto-suspend/resume. Public reports describe a 13–20 second private-route readiness window after boot/resume and intermittent resume failures. These are qualification risks, not assumptions about every deployment.
- The runtime adapter must not transfer a workspace or execute a command until the sandbox is Running, the effective deny policy is verified, the disk image digest matches, and the transferred archive/manifest/source repository/commit digests match the approved dispatch descriptor.
