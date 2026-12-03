# ACA Sandbox Runtime Adapter Contract

## Purpose

This module defines a fail-closed `RuntimeAdapter` contract for ACA Sandboxes without importing the preview Azure SDK or provisioning any resources. The Factory core remains Python 3.12 and dependency-free.

## Safety order

1. A separate qualification gate must pass G-A and G-B and require an independent signer. If it fails, the adapter performs no Azure client calls.
2. The dispatch workspace descriptor is verified against the local ArtifactStore before any sandbox is created.
3. The provider verifies that the disk image is Ready and exposes the exact configured OCI base SHA-256 digest, then creates exactly one sandbox. Unknown or unsupported provider schema fields fail closed. The create request includes deny-default egress, no VNet, no inbound ports, no managed identity, no secrets, no volumes, no auto-suspend, and a 600-second maximum.
4. The provider waits for Running and reads back the effective policy. HTTP must be Deny with Full inspection and no rules; TDS and transport must also be Deny with no rules. Any mismatch stops the run.
5. The workspace is transferred only after policy verification. The sandbox-side extractor must verify the archive digest, manifest digest, file count, repository slug, and immutable commit SHA. The returned transfer evidence must match the approved dispatch descriptor exactly.
6. Only then may the trusted command provider select one exact argv already authorized by the validated dispatch contract. The in-sandbox launcher rejects shell interpreters and inline-code flags, invokes the process with shell=False, and enforces wall/CPU/memory/process/output limits. The sandbox image must run as a non-root user and provide Python 3.12 for the trusted launcher. Network, model, Git, and deployment capabilities remain denied.
7. Sandbox deletion is mandatory and must be confirmed. Cleanup failure fails the attempt.

## Provider interface

`AcaSandboxClient` is a normalized protocol. A concrete SDK, CLI, or REST adapter must map its native models to the canonical policy and transfer-result shapes. No Azure SDK types cross the core boundary.

The Python SDK (`azure-containerapps-sandbox` 1.0.0b1) is preview, requires Python 3.13+, and has no published PyPI provenance, so it is not a dependency of the Python 3.12 Factory core. A separate `AcaCliSandboxClient` now implements this protocol through the official Microsoft `aca` CLI `1.0.0-preview.5`. It requires an absolute, non-symlink executable path, checks the exact CLI version, runs `aca auth status` and `aca doctor`, verifies a Ready disk image exposing the configured immutable OCI SHA-256 base digest, validates the sandbox manifest before apply, applies deny-by-default egress at creation, and confirms deletion. The official CLI release archive SHA-256 is documented below for operator-side verification; the adapter itself checks the exact CLI version but does not download, install, or hash the executable. All CLI interactions use argv with `shell=False`; no CLI is installed automatically.

## Deliberately not enabled

- The CLI adapter is not configured or wired into RuntimeSupervisor. The runtime still requires an injected client and a valid independent signed qualification report.
- No `aca` CLI is installed, no Azure login is performed, and no sandbox group, role assignment, disk image, sandbox, or Azure resource is created.
- Provider compatibility tests use a fake runner only. No real CLI command, provider API, or project code is executed by CI. The CLI adapter accepts only the fixed base64 argv-runner command; arbitrary remote shell commands are rejected. The workspace extractor is a separate fixed module invocation, not dynamically generated shell code.
- `FixtureRuntime` remains the only enabled RuntimeSupervisor mode; the adapter does not qualify G-A or G-B and does not enable Worker execution.

## First live canary

The first canary is one fresh sandbox per attempt, no VNet, no auto-suspend/resume, no inbound ports, no identity, no secrets, no volumes, no snapshots, deny-default egress, and explicit deletion. The current public service reports include private-VNet readiness delays and intermittent auto-suspend resume failures, so neither feature is used until independently qualified.

## Independent attestation gate

`IndependentAttestationGate` validates the proof report against the pinned trust store, exact adapter ID (region, image digest, CPU, and memory), and expected host fingerprint. It accepts only signer IDs whose raw Ed25519 public-key SHA-256 fingerprint was pinned as an independent reviewer. Owner signer IDs must be configured separately and cannot overlap the independent reviewer set. A valid owner signature alone never enables ACA execution.


## Pinned CLI installation and operator prerequisites

The adapter supports only the official Linux x64 release `aca 1.0.0-preview.5`. Before using it, an operator must install that exact release and verify the archive SHA-256 below; the Factory never downloads or updates the CLI:

```text
Release: https://github.com/microsoft/azure-container-apps/releases/tag/aca-cli-v1.0.0-preview.5
Linux x64 archive SHA-256: 9c2619f5dc3cb33b99a81e60284614d2ec1016eafb132a803f5678860407355a
```

The operator must also have Azure CLI installed and authenticated with an Entra ID account, the `Container Apps SandboxGroup Data Owner` role, an existing sandbox group, and a private disk image created directly from a digest-pinned OCI image. Personal Microsoft accounts are not supported by the current CLI authentication flow. UAE North (`uaenorth`) is listed as a supported ACA Sandboxes region, but subscription quota and feature availability still require an operator-side check.

No installation, login, role assignment, group/image provisioning, or paid sandbox usage is performed by this repository. The CLI release and service are preview; the fake-runner tests do not substitute for a real provider compatibility and security qualification.


## Current G-A / G-B boundary

The new AcaSandboxRuntime validates the complete dispatch contract before creating a sandbox. It accepts only exact argv entries from process.allowed_argv, enforces the dispatch limits against the sandbox specification, and runs the project process through sandbox_command_runner.py. The launcher uses subprocess with shell=False, a restricted environment, non-root execution, CPU/address-space/process/file-size/file-descriptor limits, wall-clock termination, process-group cleanup, and bounded stdout/stderr.

This is the G-A build-process path only. It does not implement the Tool Gateway's QualifiedToolRuntime protocol, persistent per-attempt tool sessions, filesystem tool operations, or any network request broker. Egress remains deny-all; no direct project network access is enabled. G-B therefore remains unqualified and disabled.
