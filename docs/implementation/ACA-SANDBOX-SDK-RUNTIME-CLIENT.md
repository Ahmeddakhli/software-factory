# ACA Sandbox SDK runtime client

## Purpose

`AcaSandboxSdkClient` implements the provider-neutral `AcaSandboxClient` protocol used by `AcaSandboxRuntime`. It is an optional adapter over an already-authenticated Azure Container Apps Sandboxes data-plane SDK client. The Factory core does not import Azure SDK packages or provision sandbox groups, role assignments, images, or Azure credentials.

## Compatibility and setup

- Run this integration in a separate Python 3.13+ environment.
- Install the exact SDK version from `requirements/aca-sandbox-sdk.lock` (currently `azure-containerapps-sandbox==1.0.0b1`).
- Use an already-created sandbox group and an identity with the required data-plane role.
- The subscription, resource group, sandbox group, and region must be configured by the operator.
- The SDK remains a preview dependency. Review its release and package provenance before upgrading.

Example construction:

```python
from azure.identity import DefaultAzureCredential
from software_factory.aca_sandbox_runtime import AcaSandboxRuntime, AcaSandboxSpec
from software_factory.aca_sandbox_sdk_client import create_aca_sandbox_sdk_client

spec = AcaSandboxSpec(
    region="uaenorth",
    disk_image_id="/subscriptions/.../resourceGroups/.../providers/Microsoft.App/sandboxGroups/.../diskImages/worker",
    image_digest="sha256:" + "a" * 64,
    cpu_millicores=1000,
    memory_mib=2048,
    max_runtime_seconds=600,
)
client = create_aca_sandbox_sdk_client(
    region=spec.region,
    credential=DefaultAzureCredential(),
    subscription_id="...",
    resource_group="...",
    sandbox_group="...",
    spec=spec,
)
runtime = AcaSandboxRuntime(
    client=client,
    qualification_gate=independently_configured_gate,
    artifact_store=artifact_store,
    spec=spec,
    command_provider=approved_command_provider,
)
```

The example is a wiring pattern, not a runnable configuration. The qualification gate, artifact store, command provider, signed image attestation, and exact resource identifiers must be supplied by the trusted host.

## Enforced adapter behavior

1. Verify the selected disk image is Ready and its immutable OCI base reference ends in the exact pinned SHA-256 digest.
2. Create one disposable sandbox with no inbound ports, no managed identity, no secrets, no VNet connection, no mounted volumes, and no auto-suspend override.
3. Start only a fixed, trusted idle Python process. Immediately set HTTP, TDS, and transport egress defaults to Deny, set HTTP inspection to Full, and clear every allow rule. The runtime reads the effective policy back and refuses workspace transfer if any section differs.
4. Verify the non-root supervisor (UID/GID 10001), project group 10002, and the supervisor-only capability-scoped helpers. Transfer only a verified archive; the supervisor owns the workspace while the project identity receives group-based read/write access.
5. Execute the approved project command as UID 65534/GID 10002, behind GNU `timeout` and `prlimit` wrappers. A supervisor-only `setpriv` helper switches identity, clears supplementary groups, and sets `no_new_privs`; project code cannot traverse the helper directory. Output is capped at 64 KiB.
6. Collect build output using a fixed Factory-owned collector (not project code), run as the non-root supervisor. It rejects symlinks, hard links, special files, secret-like paths, oversized files, and excessive file counts; it produces a source-bound manifest and bounded archive. The caller re-verifies the archive and validates the static build tree before storing it.
7. Delete the sandbox and confirm it is absent. Failure to confirm deletion is a hard cleanup error.

### Egress setup window

The current SDK path exposes egress policy as a sandbox operation after creation. The adapter therefore creates only a blank sandbox running a fixed idle process, applies deny-all policy immediately, and does not transfer project files or execute project commands until the runtime has read back and verified all three deny-by-default policy sections. No user code, project data, model credentials, managed identity, or other secrets are present during this setup window. If the SDK cannot expose or set all three sections, the adapter deletes the sandbox and fails closed.

### Command timeout

The SDK's `exec` method does not expose a server-side command timeout. The adapter wraps a fixed Python argv launcher with GNU `timeout`; the launcher uses `subprocess.Popen(..., shell=False)`, enforces the exact dispatch argv allowlist, bounds output, and terminates the process group. Project processes receive a `prlimit` CPU-time ceiling. It requires supervisor-private `setpriv`, `pkill`, and `chown` helpers, plus `prlimit` and `timeout`, in the pinned worker image. Leftover UID 65534 processes are killed after each command.

## Qualification boundary

This adapter does **not** pass G-A or G-B. It does not create a qualification report, sign an attestation, configure an independent reviewer, or enable worker execution. `AcaSandboxRuntime` continues to call its external qualification gate before any client operation. G-A/G-B remain blocked until a real sandbox has been independently tested for isolation, filesystem boundaries, process limits, network denial, resource limits, cleanup, and hostile workloads, with a separately pinned independent attestation.

No Azure resources were provisioned by adding this adapter, and no live sandbox execution was performed in CI. CI uses fakes and local archive fixtures only.
