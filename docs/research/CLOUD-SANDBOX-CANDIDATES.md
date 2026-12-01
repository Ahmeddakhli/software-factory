# Cloud sandbox candidate selection (accelerated T-018)

## Why this research was pulled forward

The current Codespaces host failed the user/mount, PID, and network namespace preflight with permission denied. That environment is not qualified to run Worker code. This research identifies a disposable alternative; it does not provision cloud resources or enable execution.

## Candidate comparison

| Candidate | Isolation / network | Workload fit | Cost / limitation | Decision |
|---|---|---|---|---|
| Azure Container Apps Code Interpreter Dynamic Sessions | Hyper-V isolation; designed for untrusted code; outbound network disabled by default | Python-only code execution, file upload/download, API execution limit 220 seconds | Billed per session-hour; a recent East US price extraction suggests about USD 0.03/session-hour, but UAE North pricing must be checked; not a full custom Linux runtime | Best first G-A canary |
| Azure Container Apps Custom Container Dynamic Sessions | Hyper-V-isolated custom containers; egress can be disabled | Full custom image, arbitrary supported runtime stack | Dedicated plan; session pools use E16 compute instances, so cost must be estimated before provisioning | Candidate for PHP/Laravel or longer tasks only after cost review |
| GitHub-hosted Actions runner + Docker container | Each hosted job gets a fresh VM; Docker can further constrain the Worker container and disable its network | Good for trusted CI and bounded build/test jobs | Runner VM still has host networking; Docker shares the VM kernel. Treat as lower-assurance than Hyper-V sessions for hostile code. Private-repo Actions minutes may be chargeable | Keep as CI; not the first hostile-code boundary |
| Current Codespaces namespace runtime | Namespace creation denied by the observed preflight | No safe untrusted Worker execution | Missing required isolation primitives | Not qualified |

## Azure Code Interpreter: recommended proof pilot

Microsoft documents that Code Interpreter sessions:
- Run behind a Hyper-V isolation boundary and are designed for untrusted code.
- Support executing code and uploading/downloading files.
- Limit a single code execution to 220 seconds.
- Default to blocked outbound network requests through Dynamic Sessions network settings.
- Use a secure session identifier and Microsoft Entra authentication for the management API.

The documented supported regions include France Central, Germany West Central, and UAE North. Availability can change and must be confirmed in the Azure portal before deployment.

The official pricing page lists a per-session-hour meter but does not render a fixed numeric price in its static table. A third-party extraction of the Azure Retail Prices API reported about USD 0.03 per session-hour for East US on 2026-11-30; this is not a UAE North quote. See the cost section in the implementation guide.

Official references:
- Dynamic Sessions overview: https://learn.microsoft.com/en-us/azure/container-apps/sessions
- Code Interpreter sessions: https://learn.microsoft.com/en-us/azure/container-apps/sessions-code-interpreter
- Usage and security model: https://learn.microsoft.com/en-us/azure/container-apps/sessions-usage
- Billing: https://learn.microsoft.com/en-us/azure/container-apps/billing

### Required configuration

- One session at a time for the pilot.
- Network egress explicitly set to EgressDisabled.
- No managed identity available inside the session.
- No secrets, GitHub tokens, PATs, or production credentials uploaded.
- Cryptographically random session identifier; never expose it to the Worker.
- Session API token remains in the Factory coordinator and is never passed into session code.
- Upload only a bounded project snapshot and approved inputs; download only bounded artifacts.
- Delete the session immediately after verification and artifact retrieval.
- Keep the Factory policy, verifier, approval ledger, and GitHub credentials outside the session.

### Limitations

This is suitable for a Python-only canary, not the full general-purpose runtime. It does not provide a custom PHP/Composer environment, and the 220-second execution limit means long tasks must be split into bounded calls. It is not yet a G-A pass: the Factory still needs to verify the provider behavior with canary probes and trusted evidence.

## Custom Container Dynamic Sessions

Custom containers are the likely route for a general PHP/Laravel Worker because they allow a custom image. However, Microsoft documents custom-container sessions as billed on the Dedicated plan and running on dedicated E16 compute instances. Do not provision this option until the exact region price, pool minimums, ready-session configuration, and expected monthly ceiling have been checked in the Azure pricing calculator.

## GitHub-hosted runner alternative

GitHub documents that each hosted job runs in a fresh runner instance, and standard hosted Linux runners are new VMs (with the documented exception of single-CPU runners). GitHub also documents that pull_request workflows for forked PRs receive read-only GITHUB_TOKEN permissions and no secrets by default. This is useful for CI, but a Docker container still shares the runner VM kernel and does not itself provide a Hyper-V boundary. The Worker container must never receive GITHUB_TOKEN, Actions runtime tokens, secrets, Docker socket, or host mounts.

References:
- Runner selection and VM lifecycle: https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/choose-the-runner-for-a-job
- Secure use of Actions: https://docs.github.com/en/actions/reference/security/secure-use

## Decision

1. Use Azure Code Interpreter Dynamic Sessions as the first disposable Python G-A canary, subject to a cost check and explicit pool provisioning.
2. Keep Custom Container Dynamic Sessions as the general runtime candidate for PHP/Laravel after pricing review.
3. Keep GitHub Actions for CI and trusted Factory builds, not as the default hostile-code runtime.
4. Do not run a Worker in the current Codespaces host.
5. No cloud resource has been created and no subscription credit has been spent by this research.
