# ADR-003: Azure Container Apps Sandboxes as the Worker execution substrate

- **Status:** Accepted for architecture and adapter implementation; live provisioning is cost-gated
- **Date:** 2026-12-01
- **Decision owners:** Software Factory owner
- **Supersedes:** The general-runtime portion of the Azure Dynamic Sessions preference in the cloud sandbox candidate research; it does not remove the Dynamic Sessions canary client.

## Context

The Factory currently has a fixture-only runtime, an experimental fixed-command GitHub Actions runtime, an Azure Code Interpreter Dynamic Sessions client, and a fail-closed G-A proof-report validator. None is currently qualified and connected to RuntimeSupervisor for arbitrary project code.

The Factory must support multiple project stacks, including PHP/Laravel, Node, and Python. Azure Code Interpreter Dynamic Sessions provide a useful Hyper-V-isolated Python canary, but the built-in interpreter is not the best general-purpose multi-language workspace. Custom Container Dynamic Sessions introduce a dedicated E16 pool cost model and a custom HTTP service.

Microsoft announced Azure Container Apps Sandboxes as generally available on 2026-09-23. The service provides hardware-isolated microVMs with their own Linux kernel, direct command execution, OCI disk images, per-sandbox lifecycle, snapshots, resource tiers, and per-sandbox egress policies. Microsoft lists public disk images for Ubuntu, Azure development, PHP, Node, and Python; custom OCI images are also supported.

## Decision

Use **Azure Container Apps Sandboxes (ACA Sandboxes)** as the target provider for real Software Factory Worker execution.

The target design is:
- one isolated sandbox per dispatch attempt;
- immutable, digest-pinned OCI disk image with required runtimes;
- default-deny egress with `traffic_inspection = Full`, no VNet/ingress, no managed identity, and no credentials in the guest;
- Factory-owned control plane, approvals, policy, leases, fencing, Tool Gateway, model broker, verification, review, and delivery;
- bounded task workspace transfer and bounded result/artifact retrieval;
- explicit stop/delete and verified cleanup;
- independent G-A evidence and G-B authorization before enabling arbitrary Worker execution.

Keep Azure Code Interpreter Dynamic Sessions as a narrow fixed-code canary/fallback. Keep ExperimentalCiRuntime for trusted repository CI only. Do not connect either directly to arbitrary project execution.

## Region choice

The user's currently approved Azure for Students region allowlist overlaps the current ACA Sandboxes region list in:
- UAE North (`uaenorth`)
- France Central (`francecentral`)
- Austria East (`austriaeast`)
- Germany West Central (`germanywestcentral`)

Denmark East is not listed for ACA Sandboxes at the time of this decision. UAE North is the first region to check for latency from Egypt, but the Azure portal must confirm this subscription's actual eligibility, quota, and capacity before provisioning.

## Cost and approval

ACA Sandboxes bill running CPU and memory by vCPU-second and GiB-second. Stopped sandboxes do not incur CPU/memory charges; custom disk images, snapshots, and volumes may incur storage charges.

This ADR authorizes architecture and non-billable adapter work only. It does **not** authorize creating Azure resources, assigning roles, running a billable sandbox, enabling persistent storage, or spending subscription credit. Those actions require a separately approved pilot ceiling after current regional prices and account eligibility are checked.

## Consequences

### Positive
- A real Linux environment with a hardware-isolated microVM boundary and direct command execution.
- Better fit for PHP/Laravel, Node, Python, Git, and future project-specific toolchains.
- Per-sandbox default-deny egress and clear separation between Factory control plane and Worker guest.
- Per-second compute billing and stop-to-zero lifecycle instead of one-hour Dynamic Sessions billing increments.

### Trade-offs and risks
- The Python SDK package is still pre-release/beta and its current PyPI release has no published provenance; pin the exact version and SHA-256, review the Microsoft source, isolate it behind an adapter, and keep the Factory core independent of the SDK.
- The current `azure-containerapps-sandbox` 1.0.0b1 PyPI release is a pre-release, requires Python 3.13+, and has no PyPI provenance; the Factory core and CI currently target Python 3.12. Do not add it to core dependencies. Any future SDK adapter must run in a separate pinned worker environment after source/hash review, or use a separately verified CLI/REST client.
- The data-plane SDK does not create or manage sandbox groups; group provisioning and the SandboxGroup Data Owner role remain an owner-controlled, out-of-band step.
- Egress is unrestricted when no policy is configured. The current policy model separates HTTP, TDS, and transport rules; all three must be verified as deny-by-default, and HTTP inspection must be Full, before workspace transfer or execution.
- Community reports describe 13–20 second private-VNet route readiness delays and intermittent auto-suspend resume failures (409/504). The first pilot therefore uses no VNet, disables auto-suspend, and creates/deletes a fresh sandbox per attempt until those behaviors are independently tested.
- ACA Sandboxes does not make code inherently safe; G-A/G-B tests and trusted evidence remain mandatory.
- The egress proxy and its policy configuration must be validated for HTTP and non-HTTP traffic, IPv4/IPv6, DNS, and bypass attempts.
- Persistent snapshots and volumes introduce cross-task data-remanence risk and stay disabled until specifically qualified.
- The service's region list, public disk images, price, and quota can change; verify at provisioning time.
- The first live canary must verify effective HTTP/TDS/transport egress policy, disk-image digest, Running state, lifecycle, and cleanup before any transfer or command.

## Qualification gates

1. Build an optional provider adapter behind the existing RuntimeAdapter contract with no mandatory Azure dependency in the core package.
2. Unit-test all SDK interactions with fakes: create, exact exec, bounded stdout/stderr, timeout, stop/delete, cleanup verification, and failures.
3. Add a dry-run plan that reports subscription, region, resource tier, image digest, egress policy, lifecycle, and estimated cost without creating resources.
4. Add a live one-sandbox canary only after explicit cost-ceiling approval.
5. Complete G-A isolation evidence and independent attestation.
6. Integrate G-B capability tokens and the Factory-controlled egress/model broker.
7. Enable arbitrary project Worker execution only after the preceding gates pass.

## References

- Microsoft GA announcement: https://techcommunity.microsoft.com/blog/appsonazureblog/azure-container-apps-sandboxes-now-generally-available/4559125
- Microsoft overview: https://learn.microsoft.com/en-us/azure/container-apps/sandboxes-overview
- Supported regions: https://sandboxes.azure.com/docs/sandboxes/regions
- Egress policy: https://learn.microsoft.com/en-us/azure/container-apps/sandboxes-egress-policies
- Python SDK quickstart: https://learn.microsoft.com/en-us/azure/container-apps/sandboxes-quickstart-python-sdk
- Pricing: https://sandboxes.azure.com/docs/sandboxes/cost
