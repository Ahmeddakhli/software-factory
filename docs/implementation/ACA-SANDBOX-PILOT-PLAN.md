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
- Egress default action `Deny` with `Full` traffic inspection and no allow rules.
- No VNet, inbound ports, managed identity, or secrets in the guest.
- No persistent volumes or snapshots.
- Custom image reference pinned to an immutable digest.
- Maximum runtime capped at 600 seconds.
- Cost estimate must not exceed the supplied ceiling.
- Output includes `side_effects: false`, `provisioning_authorized: false`, and `spend_cap_enforced: false`.

## What this does not do

A valid plan is not approval to provision. The planning ceiling is only a threshold for the supplied compute and retained-image estimate; it is **not** a provider-enforced spending cap. The estimate excludes taxes, network charges, and any additional storage or control-plane charges. It is not a G-A pass, does not prove Azure's effective policy, and does not enable RuntimeSupervisor. A separate live pilot authorization must identify a hard operational stop condition and maximum approved spend, then confirm region/quota and current pricing in the Azure portal. After that, the live canary must verify the actual effective egress policy, image identity, resource tier, lifecycle, cleanup, and evidence collection before any Worker execution is enabled.
