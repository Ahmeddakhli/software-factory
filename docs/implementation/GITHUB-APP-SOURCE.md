# GitHub App Source Integration

## Purpose

The GitHub source provider creates a deterministic, secret-filtered workspace
from one immutable commit. It does not check out or execute repository code.
The provider uses a bare, shallow, blob-filtered Git clone and exports the
requested commit with `git archive`.

## GitHub App permissions

Create a GitHub App and grant only:

- **Contents: Read-only**
- **Metadata: Read-only**

Install it only on repositories the Factory is authorized to access. Do not
grant Actions, Administration, Workflows, Issues, Pull requests, or write
permissions for source acquisition. If the separate GitHub Actions verification
adapter is enabled, grant **Checks: Read-only** as well; that adapter requests a
separate Checks-only token and never requests Checks write.

The installation token provider requests a short-lived token restricted to
the requested repository and read-only Contents/Metadata permissions. Tokens
are cached in memory until shortly before expiry. The App JWT and installation
token are never written to the repository, workspace archive, database, task,
or Worker environment.

## Runtime configuration

Inject these values into the trusted Factory control plane using the hosting
platform's secret manager (for example, Azure Container Apps secrets backed
by Key Vault):

- `SOFTWARE_FACTORY_GITHUB_APP_ID`
- `SOFTWARE_FACTORY_GITHUB_APP_INSTALLATION_ID`
- `SOFTWARE_FACTORY_GITHUB_APP_PRIVATE_KEY_PEM`

Never commit the private key or paste it into a Work Item. Do not expose these
secrets to the sandbox or Worker. The Factory deployment must install the
`security` extra for RSA JWT signing.

The provider also requires an explicit repository allowlist, for example
`{"Ahmeddakhli/TransitX"}`. An empty allowlist is rejected. The CLI entry point is:

```bash
sf source snapshot \\
  --repository Ahmeddakhli/TransitX \\
  --commit FULL_40_OR_64_CHARACTER_COMMIT_SHA \\
  --artifact-store /var/lib/software-factory/artifacts \\
  --workspace-root /var/lib/software-factory/workspaces \\
  --allowed-repository Ahmeddakhli/TransitX
```

The command emits the immutable workspace descriptor; it does not execute code. Create the workspace root beforehand, ensure it is writable by the Factory service, and do not make it or any parent component a symlink.
Repository URLs
must be HTTPS `github.com` URLs or exact `owner/repo` slugs. Branch names,
tags, arbitrary hosts, and mutable refs are not accepted: callers must supply
a full lowercase 40- or 64-character commit SHA.

## Source acquisition controls

- Git is invoked with argument arrays, `shell=False`, a timeout, no terminal
  prompts, no global/system Git configuration, and no LFS smudge execution.
- Each Git command runs in a dedicated process group. Linux `prlimit` bounds
  CPU time, address space, core dumps, and each individual file created by Git
  before Git is exec'd. Timeout cleanup terminates the complete process group,
  including Git helpers. Per-file limits are not a total temporary-filesystem
  quota; deployment must still use a dedicated staging filesystem with a disk
  quota.
- The installation token is supplied only as a host-scoped Git HTTP
  extra-header in the trusted control-plane process environment; it is not
  embedded in the remote URL or command arguments.
- The clone is bare and no checkout hooks or repository scripts are executed.
- `git archive` exports the exact commit. Symlinks are rejected unless their
  path is already excluded by the workspace policy; hardlinks and special
  files are rejected.
- The importer applies the same secret/cache/runtime exclusions before writing
  source files to staging, and records exclusion counts in the snapshot
  manifest.
- The resulting snapshot embeds the normalized owner/repository slug and immutable commit SHA in its manifest and dispatch descriptor. Approval scope binds the archive digest, manifest digest, repository slug, and source revision.

## Current boundary

The source provider and App token minting are implemented and tested, but the
provider is not yet wired into a project-facing API or RuntimeSupervisor.
The project-scoped `sf source snapshot-project` command now loads the registered Project repository, requires an explicit immutable commit SHA, calls `fetch_snapshot`, and emits a repository-bound workspace descriptor. The resulting descriptor and ArtifactStore can then be passed into `create_dispatch_attempt`.
The verified archive bytes—not host paths or credentials—are the only
workspace material eligible for transfer to the isolated sandbox.

A live private-repository test still requires an owner-created GitHub App,
installation on the pilot repository, and the three secrets above. No App,
installation, or credential has been created by this change.