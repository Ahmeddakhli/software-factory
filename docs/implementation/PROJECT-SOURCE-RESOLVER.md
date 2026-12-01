# Project Source Resolver

## Purpose

The project source resolver removes repository ambiguity from source acquisition. It loads the repository registered to a Factory Project and requires the caller to supply a full immutable Git commit SHA.

## Command

```bash
sf source snapshot-project \
  --project-id transitx \
  --commit FULL_40_OR_64_CHARACTER_COMMIT_SHA \
  --db ~/.software-factory/factory.sqlite3 \
  --artifact-store /var/lib/software-factory/artifacts \
  --workspace-root /var/lib/software-factory/workspaces \
  --allowed-repository Ahmeddakhli/TransitX
```

The registered Project repository is the source of truth; the command does not accept a repository override. The explicit allowlist remains mandatory, and the GitHub App must have read-only access to the selected repository.

## Guarantees and limits

- The resolver reads one registered Project record and passes its repository to the GitHub source provider.
- The caller must pin a complete lowercase 40- or 64-character commit SHA; branches and tags are not accepted.
- The source provider binds the normalized owner/repository slug and commit SHA into the workspace manifest and dispatch descriptor.
- The repository slug and commit SHA are included in the dispatch approval scope.
- The command only downloads, filters, and packages source. It does not run project code, create a dispatch attempt, consume an approval, or invoke a Worker.
- The output can be used to construct a dispatch contract, but dispatch creation still requires the existing digest-bound approval flow.

The resolver is an explicit source-acquisition seam. RuntimeSupervisor remains fixture-only until the G-A/G-B isolation and independent-attestation gates are qualified.
