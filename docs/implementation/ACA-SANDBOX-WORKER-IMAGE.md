# ACA Sandbox worker image

## Purpose and compatibility

This image is the trusted supervisor environment for one disposable Azure
Container Apps Sandbox. The Factory core and its helper modules use Python 3.12.
The host-side Azure Sandbox SDK adapter runs in a separate Python 3.13+
environment; the SDK is not installed in this worker image. The trusted
Factory helper package is copied directly into Python's pinned
`site-packages` path; the image build does not run pip or resolve Python
build-time dependencies.

The image is intentionally **not published** by CI. The workflow builds it and
checks its runtime invariants only. An operator must publish the verified image
to an approved OCI registry, record its immutable digest, create/configure the
ACA disk image, and have the image independently reviewed before a real worker
can use it.

## Privilege boundary

The container starts as root because the fixed Factory supervisor must create
and verify a root-only temporary directory, safely transfer workspace files,
change their ownership, and collect build output. It does not run project
commands as root.

The ACA SDK adapter checks for the root supervisor and the `nobody` account.
Before a project argv is launched, the root supervisor uses `setpriv`
to switch to UID/GID 65534, clear supplementary groups, and set
`no_new_privs`. The image also removes all SUID/SGID bits. The build step
verifies that the project process has effective and permitted capability sets
equal to zero and `NoNewPrivs=1`.

The image strips all set-user-ID and set-group-ID bits, does not install
`sudo`, exposes no inbound port, and includes only the bounded process
helpers required by the adapter. The trusted root supervisor is acceptable
only inside the separate ACA microVM after G-A/G-B qualification; this image
does not itself establish a sandbox boundary.

## Included project toolchains

- Python 3.12 and the Factory's fixed workspace/artifact helpers.
- PHP CLI and common Laravel extensions, plus Composer.
- Node.js and npm.
- Git.
- `setpriv`, `prlimit`, `timeout`, and `pkill` for the supervisor's
  bounded process lifecycle.

This image supplies toolchains, not project dependencies. Composer/npm/pip
dependency retrieval still requires a separately approved network-egress
proxy. Direct sandbox network access remains denied.

## Build and verification

The build context is the repository root:

```bash
docker build --pull \
  --file deploy/aca-sandbox/worker/Dockerfile \
  --tag software-factory-aca-worker:local .
```

GitHub Actions runs the same build without publishing the image, then checks
the UID/GID, required commands, no-SUID/SGID invariant, and Factory module
imports. The exact image digest must be recorded after publication and passed
to `AcaSandboxSpec`; floating tags are not sufficient.

## Operational gate

G-A/G-B remain mandatory. Before enabling worker execution, an independent
reviewer must test the actual published image in the configured ACA region for
filesystem isolation, process limits, network denial, resource enforcement,
hostile workloads, and cleanup. A green image build is not an isolation
attestation. No Azure resources, registry push, or live project execution are
performed by this workflow.
