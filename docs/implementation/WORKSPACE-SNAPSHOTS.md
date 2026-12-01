# Secure workspace snapshots

## Purpose

`WorkspaceSnapshotBuilder` converts a trusted, already-checked-out project directory into a deterministic gzip-compressed tar archive stored in the content-addressed `ArtifactStore`. It does not clone repositories, execute project code, extract archives, or connect to a sandbox.

The snapshot exposes a bounded dispatch descriptor. `verify_workspace_artifact` retrieves the object from ArtifactStore, rechecks its SHA-256 and size, and checks the embedded manifest digest and metadata. Dispatch schema v1 accepts the descriptor and includes it in the canonical contract digest; dispatch approval scope also binds both the archive and manifest digests so an approved task cannot silently substitute another source snapshot. When a contract includes a workspace, `create_dispatch_attempt` requires the matching ArtifactStore and verifies the object before consuming any approval.

## Included data

- Regular source and configuration files that pass the size and path checks.
- A normalized executable bit (0644 or 0755); original ownership and timestamps are not preserved.
- A generated `__software_factory__/manifest.json` with each included path, SHA-256, size, and normalized mode.

## Excluded by default

- VCS metadata: `.git`, `.hg`, `.svn`.
- Dependency/build/cache directories: `vendor`, `node_modules`, `.venv`, `venv`, `dist`, `build`, `target`, test/lint caches, and similar generated output.
- Runtime data: root `storage/`, `public/storage`, and `bootstrap/cache` (including the common Laravel storage symlink).
- Environment and credential material: `.env*`, `*.env`, SSH/AWS/Azure/Kubernetes/Docker credential directories, `.npmrc`, `.pypirc`, `.netrc`, Git credentials, private-key/certificate formats, service-account files, and common local database/log files.
- Additional project-specific paths supplied by the validated project policy.

The exclusion list is intentionally conservative. A required dependency or file excluded by default must be supplied through a reviewed dependency/image process, not by weakening secret filters globally.

## Filesystem safety

- Requires an explicit allowed workspace root, POSIX descriptor-relative traversal, `O_NOFOLLOW`, and directory file descriptors; otherwise it fails closed. The filesystem root cannot be used as the allowlist.
- Rejects root or nested symlinks, hardlinks, special files, path control characters, reserved manifest paths, and files that change while being read.
- Uses `openat`-style descriptor-relative file and directory access to reduce path replacement races.
- Enforces a default maximum of 20,000 files, 10 MiB per file, 100 MiB uncompressed file content, 200 MiB uncompressed tar stream, and 25 MiB compressed ArtifactStore archive.
- Produces deterministic tar metadata and content hashes; no project file is executed.

## Example

```python
from software_factory.artifacts import ArtifactStore
from software_factory.workspace import WorkspaceSnapshotBuilder, verify_workspace_artifact

store = ArtifactStore("/var/lib/software-factory/artifacts")
snapshot = WorkspaceSnapshotBuilder(
    store, allowed_root="/srv/checkouts"
).build("/srv/checkouts/project-a")
descriptor = snapshot.to_dispatch_descriptor()
archive = verify_workspace_artifact(store, descriptor)
print(descriptor, len(archive))
```

## Current boundary and next steps

This is not yet connected to GitHub App repository checkout or an ACA Sandbox runtime. Dispatch schema v1 accepts the descriptor, includes it in the canonical contract digest, and requires the approval scope to bind the archive and manifest digests. `create_dispatch_attempt` also requires an ArtifactStore and verifies the archive and embedded manifest before it consumes the approval. A digest- and manifest-verifying `safe_extract_workspace_archive` rejects non-regular members, symlinks, hardlinks, traversal paths, duplicate JSON keys, and mismatched file hashes before extracting into a new directory using no-follow descriptor-relative writes. Run this extractor **inside the isolated sandbox only**, never on the Factory host. Workspace transfer and RuntimeSupervisor integration are still pending. The Worker must never receive host paths, Git credentials, or the ArtifactStore root. Only the verified archive bytes and descriptor are eligible for transfer to the isolated sandbox. The CLI requires `--artifact-store` for `sf dispatch create` whenever the contract includes a workspace descriptor.

Do not treat a valid snapshot as proof of sandbox isolation. G-A/G-B and trusted attestation remain mandatory before arbitrary project code is executed.

## GitHub source provider

`GitHubRepositorySourceProvider` accepts only allowlisted `owner/repo` repositories and immutable commit SHAs. It uses a repository-scoped, short-lived GitHub App installation token, a bare shallow clone, and `git archive`; it does not run checkout hooks or repository code. The source commit is embedded in the workspace manifest and dispatch descriptor. See [GitHub App Source Integration](GITHUB-APP-SOURCE.md) for required permissions and secret configuration. The provider is not yet wired into the project-facing API or RuntimeSupervisor.
