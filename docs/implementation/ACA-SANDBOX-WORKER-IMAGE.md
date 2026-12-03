# ACA Sandbox worker image

## Purpose and compatibility

This image supplies the trusted Factory supervisor and fixed project toolchains
inside one disposable Azure Container Apps Sandbox. The supervisor uses
Python 3.12 and the host-side Azure Sandbox SDK adapter runs in a separate
Python 3.13+ environment; the Azure SDK itself is not installed in this image.

The trusted Factory helper package is copied directly into Python's pinned
`site-packages` path. The image build does not install or resolve Python
build dependencies. PHP CLI and common Laravel extensions, Composer, Node.js,
npm, and Git are included as project toolchains, not as project dependencies.

The image is intentionally **not published** by CI. The workflow builds it and
checks runtime invariants only. Publishing to an approved OCI registry,
recording the immutable digest, creating/configuring the ACA disk image, and
independent review are separate operator activities.

## Privilege boundary

The container defaults to the dedicated non-root supervisor account
UID/GID 10001. Project commands run as UID 65534 and GID 10002 with
`no_new_privs`, empty supplementary groups, and no effective/permitted
capabilities.

Three capability-scoped helper binaries (`setpriv`, `pkill`, and `chown`)
are copied into `/opt/software-factory/supervisor`, a root-owned directory
with mode 0750 and supervisor-only group access. They receive only the
individual file capabilities needed for identity switching, terminating
orphaned project processes, and normalizing workspace ownership. The project
identity is not a member of the supervisor group and cannot traverse this
directory or execute those helpers. The supervisor process itself runs with
no ambient or effective capabilities.

The image removes every SUID/SGID bit, does not install `sudo`, exposes no
inbound port, and creates a private supervisor runtime directory with mode
0700. Project workspace directories are owned by the supervisor and a shared
project group; group-write permissions let the project identity edit its own
files while the supervisor can verify and collect them.

This is process-level hardening inside the disposable ACA microVM. It does not
itself establish the microVM isolation boundary. G-A/G-B remain mandatory
before any untrusted project code can run.

## Network policy

Direct network egress remains denied in the SDK adapter. Composer/npm/pip
dependency retrieval requires a separately reviewed and approved egress proxy
with destination allowlists, identity binding, audit, and secret controls.
The image has no credentials or inbound listener.

## Build and verification

The build context is the repository root:

```bash
docker build --pull \
  --file deploy/aca-sandbox/worker/Dockerfile \
  --tag software-factory-aca-worker:local .
```

GitHub Actions runs the same build without publishing the image. It checks:
- the default supervisor is UID/GID 10001 and is not root;
- project identity is UID 65534/GID 10002;
- the supervisor is in the shared project group;
- each private helper has only its required file capability;
- the project identity cannot access the private helper directory;
- project execution has `NoNewPrivs=1` and zero effective/permitted caps;
- no SUID/SGID files remain and Factory modules import successfully.

The exact image digest must be recorded after publication and passed to
`AcaSandboxSpec`; floating tags are not sufficient.

## Operational gate

G-A/G-B remain mandatory. An independent reviewer must test the actual
published image in the configured ACA region for filesystem isolation,
process limits, network denial, resource enforcement, hostile workloads, and
cleanup. A green image build is not an isolation attestation. No Azure
resources, registry push, or live project execution are performed by this
workflow.
