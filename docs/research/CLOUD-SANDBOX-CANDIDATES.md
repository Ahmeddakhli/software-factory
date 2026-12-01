# Cloud sandbox candidate selection (updated 2026-12-01)

## Executive decision

**Primary target for real Software Factory Worker execution: Azure Container Apps Sandboxes (ACA Sandboxes), using one disposable hardware-isolated microVM per task.**

Microsoft announced general availability on 2026-09-23. Unlike the earlier Dynamic Sessions Python interpreter, ACA Sandboxes provide direct command execution, individual sandbox lifecycle, OCI-based disk images, snapshots, and per-sandbox egress policies. The service documents a hardware-isolated microVM with its own Linux kernel. This fits the Factory's need for PHP/Laravel, Node, Python, Git, and other project-specific toolchains.

This is an architecture selection, not authorization to provision billable Azure resources. The first live pilot remains gated on account-region/quota verification and an explicit cost ceiling.

## Candidate comparison

| Candidate | Isolation / control | Workload fit | Cost / maturity | Decision |
|---|---|---|---|---|
| **Azure Container Apps Sandboxes (GA)** | Hardware-isolated microVM with its own Linux kernel; per-sandbox egress policy; direct exec; lifecycle and snapshots | General Linux, public images include Ubuntu, Azure Dev, PHP, Node and Python; custom OCI images supported | Pay per vCPU-second and GiB-second while running; stopped sandboxes incur no CPU/memory charge; stored images/snapshots/volumes may incur storage charges | **Primary target** |
| Azure Container Apps Code Interpreter Dynamic Sessions | Hyper-V isolation; designed for untrusted code; pool policy can disable egress and managed identity | Built-in Python interpreter, upload/download API, 220-second execution cap | One-hour session billing increments; less control over a general Linux workspace | Retain as a small fixed-code canary/fallback, not the full Worker |
| Azure Container Apps Custom Container Dynamic Sessions | Hyper-V-isolated custom containers; egress can be disabled | Custom image and HTTP service required | Dedicated E16 compute instances; cost must be reviewed | Deprioritize in favor of ACA Sandboxes |
| GitHub-hosted Actions runner | Fresh VM per job; CI permissions can be read-only; no proof of a separate hardware boundary per task | Excellent for trusted CI and Factory self-tests | CI usage can be billable; not the default hostile-code boundary | Keep as CI and trusted Worker smoke only |
| Current Codespaces host | Namespace preflight failed for user/mount, PID, and network namespaces | Not qualified for untrusted execution | Required isolation primitives unavailable in the observed environment | Do not run real Worker code here |

## ACA Sandboxes capabilities relevant to the Factory

- A sandbox is a hardware-isolated microVM with its own Linux kernel, separate from other sandboxes and the host.
- The platform supports direct command execution, file operations, OCI-based disk images, snapshots, suspend/resume, and per-sandbox resource tiers.
- Public disk images listed by Microsoft include `ubuntu`, `azure-dev`, `python-3.12-code-interpreter`, Node images, and `php-8.3` / `php-8.4`; the catalog can change, so verify the portal catalog before selecting an image.
- Custom OCI images can bundle pinned PHP/Composer, Node, Python, Git, test runners, and project-specific tooling.
- The egress policy engine supports default `Deny`, explicit allow/deny rules, and traffic inspection. For the G-A pilot, require `traffic_inspection = Full` so non-HTTP traffic is blocked, with default-deny and no allow rules unless a reviewed task requires them.
- Do not configure VNet integration, inbound ports, managed identity, secrets, or persistent volumes in the first pilot. Block metadata endpoints explicitly as defense in depth.
- Resource tiers range from XS (0.25 vCPU, 0.5 GiB, 5 GiB disk) upward. Begin with the smallest tier that passes the selected test workload; increase only with measured need.
- Running sandboxes are billed per vCPU-second and GiB-second. Stopped sandboxes do not incur CPU/memory charges. Stored custom images, snapshots, and volumes may incur storage charges; verify current pricing before enabling snapshots or persistent volumes.

Official references:
- GA announcement (2026-09-23): https://techcommunity.microsoft.com/blog/appsonazureblog/azure-container-apps-sandboxes-now-generally-available/4559125
- Overview and architecture: https://learn.microsoft.com/en-us/azure/container-apps/sandboxes-overview
- Supported regions: https://sandboxes.azure.com/docs/sandboxes/regions
- Egress policies: https://learn.microsoft.com/en-us/azure/container-apps/sandboxes-egress-policies
- Python SDK quickstart: https://learn.microsoft.com/en-us/azure/container-apps/sandboxes-quickstart-python-sdk
- Cost model: https://sandboxes.azure.com/docs/sandboxes/cost

## Region and subscription fit

The user's current Azure for Students region allowlist is:
- `uaenorth`
- `francecentral`
- `austriaeast`
- `denmarkeast`
- `germanywestcentral`

The current ACA Sandboxes region list includes UAE North, France Central, Austria East, and Germany West Central, but does not list Denmark East. Therefore four of the five allowed regions overlap. **UAE North is the first region to check** for proximity to Egypt; the portal must still confirm actual subscription eligibility, quota, and capacity. No resource group or sandbox should be created until the cost ceiling is explicitly approved.

## Target runtime design

1. Factory remains the control plane and source of truth: WorkItems, approvals, policy resolution, dispatch contracts, leases, fencing, Tool Gateway, verification, review, artifacts, and delivery approvals stay outside the sandbox.
2. Create one short-lived ACA Sandbox per task attempt (or a narrowly scoped reusable sandbox only after isolation and cleanup tests prove safe).
3. Start from an immutable, digest-pinned OCI image containing only the required project toolchains. Do not mount Factory state, home directories, SSH agents, Docker sockets, or credential files.
4. Apply egress `default_action = Deny` at sandbox creation. Do not enable broad internet access. Dependency access should use prebuilt caches or a separate Factory-controlled broker with narrow allow rules.
5. Do not assign a managed identity to the sandbox. The Factory-side broker retains all Azure, GitHub, model-provider, and project credentials.
6. Send a bounded workspace snapshot and a digest-bound task contract. The Worker receives only the workspace and operation capabilities required for that task.
7. Enforce wall time, CPU, memory, disk, process count, output, artifact size, and concurrency. Recheck authorization and lease/fencing before every capability.
8. Retrieve bounded artifacts, verify their hashes, then stop/delete the sandbox and verify cleanup. No snapshot reuse until cross-task data-remanence tests pass.
9. Keep merge, push, production deploy, and secret-bearing operations outside the sandbox and behind separate owner approvals.

## G-A / G-B qualification gates

ACA Sandboxes are the strongest current candidate, but selecting the service does not automatically qualify the Factory runtime. Before enabling Worker execution, evidence must cover:

- Filesystem isolation: only the task workspace is writable; Factory host and other task data are inaccessible.
- Workspace write boundary and symlink/path traversal resistance.
- Process and PID isolation; no host process visibility or escape.
- CPU, memory, wall-clock, disk, process-count, and output limits are actually enforced.
- Network default-deny, including DNS, IPv4/IPv6, TCP/UDP, metadata endpoints, and proxy bypass attempts.
- No managed identity or credential exposure inside the guest.
- Factory policy, verifier, approval ledger, and broker integrity against Worker modification.
- Cleanup of the sandbox, processes, temporary files, sessions, and any attached storage.
- Independent review of the evidence bundle and trusted attestation bound to the exact image digest, sandbox policy, host/service configuration, and proof-suite digest.
- G-B Tool Gateway integration with least-privilege, one-time, lease-bound capabilities.

The current ExperimentalCiRuntime remains a fixed-command CI smoke runtime, **not** a qualified sandbox. LocalSandboxRuntime stays disabled until G-A and G-B pass.

## Cost and provisioning guardrails

- No Azure resources have been provisioned by this research.
- Do not create a sandbox group, sandbox, image, volume, or snapshot without first checking the subscription's current balance, eligible region, resource tier price, storage price, and a maximum pilot spend.
- Start with one sandbox, one task, the smallest workable tier, no snapshots, no persistent volume, no managed identity, and default-deny egress.
- Always stop/delete the sandbox in a finally/cleanup path and verify the resulting state.
- Stop the pilot if actual usage or the portal estimate exceeds the approved ceiling.

## Decision

1. Adopt ACA Sandboxes GA as the target execution substrate for the full multi-language Worker.
2. Retain Azure Code Interpreter Dynamic Sessions only as a narrow Python canary/fallback; do not connect it to RuntimeSupervisor as the general project runtime.
3. Keep GitHub Actions for CI and trusted Factory self-tests, not as the hostile-code sandbox.
4. Keep the current Codespaces host unqualified.
5. Implement the provider adapter and non-billable mocked tests first. Run the live Azure canary only after the explicit cost ceiling and region are approved.
