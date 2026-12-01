# ACA Sandbox Runtime Adapter Contract

## Purpose

This module defines a fail-closed `RuntimeAdapter` contract for ACA Sandboxes without importing the preview Azure SDK or provisioning any resources. The Factory core remains Python 3.12 and dependency-free.

## Safety order

1. A separate qualification gate must pass G-A and G-B and require an independent signer. If it fails, the adapter performs no Azure client calls.
2. The dispatch workspace descriptor is verified against the local ArtifactStore before any sandbox is created.
3. The provider verifies the disk image resource's actual SHA-256 digest, then creates exactly one sandbox. The create request includes deny-default egress, no VNet, no inbound ports, no managed identity, no secrets, no volumes, no auto-suspend, and a 600-second maximum.
4. The provider waits for Running and reads back the effective policy. HTTP must be Deny with Full inspection and no rules; TDS and transport must also be Deny with no rules. Any mismatch stops the run.
5. The workspace is transferred only after policy verification. The sandbox-side extractor must verify the archive digest, manifest digest, file count, repository slug, and immutable commit SHA. The returned transfer evidence must match the approved dispatch descriptor exactly.
6. Only then may the command provider supply a bounded command. The client must enforce the timeout.
7. Sandbox deletion is mandatory and must be confirmed. Cleanup failure fails the attempt.

## Provider interface

`AcaSandboxClient` is a normalized protocol. A concrete SDK, CLI, or REST adapter must map its native models to the canonical policy and transfer-result shapes. No Azure SDK types cross the core boundary.

The current PyPI Python SDK (`azure-containerapps-sandbox` 1.0.0b1) is preview, requires Python 3.13+, and has no published PyPI provenance. It is therefore not a dependency of the Python 3.12 Factory core. A concrete implementation must be isolated, pinned, source-reviewed, and separately qualified.

## Deliberately not enabled

- No actual SDK/CLI client is wired into RuntimeSupervisor.
- `AcaSandboxRuntime` requires an injected qualification gate and client; the gate is not provisioned in this repository.
- No sandbox group, role assignment, image, sandbox, or Azure resource is created.
- No project code is executed by the tests; all client interactions are fakes.
- The existing `FixtureRuntime` remains the only enabled RuntimeSupervisor mode.

## First live canary

The first canary is one fresh sandbox per attempt, no VNet, no auto-suspend/resume, no inbound ports, no identity, no secrets, no volumes, no snapshots, deny-default egress, and explicit deletion. The current public service reports include private-VNet readiness delays and intermittent auto-suspend resume failures, so neither feature is used until independently qualified.

## Independent attestation gate

`IndependentAttestationGate` validates the proof report against the pinned trust store, exact adapter ID (region, image digest, CPU, and memory), and expected host fingerprint. It accepts only signer IDs whose raw Ed25519 public-key SHA-256 fingerprint was pinned as an independent reviewer. Owner signer IDs must be configured separately and cannot overlap the independent reviewer set. A valid owner signature alone never enables ACA execution.
