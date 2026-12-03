# Azure Container Apps Sandbox SDK adapter

The Factory now has a concrete synchronous adapter for the Azure Container Apps Sandbox data-plane SDK:

- `software_factory.aca_sandbox_sdk_client.AcaSandboxSDKClient`
- Optional dependency extra: `aca-sandbox` (pinned to SDK preview `0.1.0b4`)
- Supports pinned disk-image verification, ephemeral sandbox creation, deny-all egress policy readback, workspace transfer through the SDK file API, bounded command execution, verified build-output collection, and deletion confirmation.

## Install and authenticate

Use a dedicated Python 3.12+ environment and install only the optional adapter dependencies:

    python -m pip install -e ".[aca-sandbox]"

Authenticate using Azure CLI / DefaultAzureCredential:

    az login

The sandbox group must already exist. The identity must already have the **Container Apps SandboxGroup Data Owner** role scoped to that resource group or sandbox group. This adapter does not create resource groups, sandbox groups, role assignments, disk images, VNets, managed identities, secrets, or volumes.

## Connect to an existing group

    from software_factory.aca_sandbox_sdk_client import AcaSandboxSDKClient

    with AcaSandboxSDKClient.connect(
        region="uaenorth",
        subscription_id="YOUR_SUBSCRIPTION_ID",
        resource_group="YOUR_RESOURCE_GROUP",
        sandbox_group="YOUR_SANDBOX_GROUP",
    ) as client:
        # Pass client to AcaSandboxRuntime only with the independent G-A/G-B gate.
        ...

Do not put subscription identifiers, tokens, or credentials in a project dispatch contract.

## Runtime safety boundary

The adapter enforces the current isolated pilot profile:

- Pinned disk-image resource ID must belong to the configured subscription/resource group/sandbox group.
- The actual disk image must be Ready and its OCI base reference must end in the expected immutable SHA-256 digest.
- CPU/memory must match an approved pilot tier.
- No VNet connection, inbound ports, managed identity, secrets, volumes, or auto-suspend customization is accepted.
- HTTP, TDS, and transport egress policies are set to deny-by-default and read back before any project command runs.
- The sandbox image must contain the pinned Factory workspace/artifact modules and a bounded command-timeout utility.
- Workspace archives are transferred through the SDK file API and extracted by the trusted Factory safe extractor.
- Project commands run through a bounded timeout wrapper. Captured stdout/stderr is limited to 1 MiB per stream.
- Static build output is archived with source repository/commit provenance, capped at 25 MiB, and subsequently verified and filtered by the host before ArtifactStore persistence.
- Sandbox deletion is confirmed against group inventory.

The adapter uses the Azure SDK's preview surface. Its API may change; keep the version pinned and re-run the canary and qualification suite after any SDK upgrade.

## What remains blocked

This adapter is **not** proof that the current Azure environment is qualified. It does not provision or configure Azure resources and is not wired to a standalone `sf sandbox execute` command or a `QualifiedToolRuntime` backend for iterative ToolGateway file/process calls. It currently provides the one-shot build-runtime SDK surface only; general project tool execution remains disabled. `AcaSandboxRuntime` still calls the independent G-A/G-B qualification gate before it can create a sandbox or execute project code. The gate must receive a signed report from a separately pinned independent reviewer for the exact host, region, image digest, and resource tier.

The current Codespaces environment previously failed the required namespace/isolation probes. Do not execute untrusted project code there or disable the qualification gate to force a run.

The adapter's default egress policy remains deny-all. Dependency installation and arbitrary network access require a separately designed and qualified egress broker; this SDK adapter intentionally does not enable them.


## Build the trusted Worker disk image

Build from the repository root so the Dockerfile can install the exact Factory source:

    docker build -f deploy/aca-sandbox/worker/Dockerfile -t YOUR_ACR.azurecr.io/software-factory-worker:VERSION .

The image starts from the official Docker Hub Python 3.12 Bookworm slim multi-platform index pinned to `sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64` ([official image metadata](https://hub.docker.com/layers/library/python/3.12-slim-bookworm/)). It includes Python 3.12, PHP CLI/extensions, Composer, Node.js/npm, Git, and the Factory runtime package. It creates a dedicated non-root \`sfproject\` user (UID/GID 10001) as the image default, removes all setuid/setgid bits, installs no sudo, and verifies that the default user has no effective/permitted capabilities and runs with \`no_new_privs\`.

The adapter checks that it is already running as UID/GID 10001, verifies the private project home and workspace ownership, and launches every helper and project command as that non-root user with \`no_new_privs\`, zero effective/permitted capabilities, a clean environment, and a bounded timeout. Workspace extraction and artifact collection never require root. Temporary helper artifacts are created under the account's private home, not in a shared world-writable temporary directory.

Build and push the image only to an already-existing registry that you control. This repository does not create an ACR, registry credentials, or Azure resources. The image digest must be immutable and attested before it can be referenced by an \`AcaSandboxSpec\`.

**Network limitation:** the sandbox remains deny-all egress. Composer/npm/pip can use preinstalled tools and local caches, but they cannot fetch missing dependencies until a separate allowlisted network broker is designed, deployed, and qualified. The Dockerfile does not embed registry credentials or secrets.


## Read-only provider inspection

After the worker image has been pushed to an existing registry and its ACA disk image has been created, verify the existing group and exact image digest without allocating a sandbox:

    sf sandbox inspect-aca \
      --region uaenorth \
      --subscription-id YOUR_SUBSCRIPTION_ID \
      --resource-group YOUR_RESOURCE_GROUP \
      --sandbox-group YOUR_SANDBOX_GROUP \
      --disk-image-id YOUR_DISK_IMAGE_RESOURCE_ID \
      --image-digest sha256:YOUR_64_HEX_DIGEST

This command uses `DefaultAzureCredential` and performs a read-only disk-image lookup. It creates no Azure resources, does not start a sandbox, and does not execute project code. A nonzero exit means the group/image could not be verified; it does not imply the environment is qualified for untrusted execution.


### SDK version compatibility

The adapter currently pins `azure-containerapps-sandbox==0.1.0b4` because the Factory's supported host baseline is Python 3.12 and the adapter is aligned with the existing ACA canary contract. PyPI's newer `1.0.0b1` release (published November 26, 2026) requires Python 3.13 or newer. Upgrade only after moving the control-plane runtime to Python 3.13 and re-running the SDK contract, egress-policy, lifecycle, and deletion tests; do not silently change the SDK version.
