# GitHub Actions Verification Adapter

## Purpose and boundary

`GitHubActionsChecksRuntime` is a read-only verification adapter. It waits for
named GitHub Actions check runs on one immutable commit SHA and returns success
only when every required check has completed successfully.

It does **not** create branches or pull requests, trigger workflows, execute
project code in the Factory, download artifacts, or deploy. GitHub-hosted
runners execute the repository's workflow. This is ordinary trusted-repository
CI verification, **not** the G-A isolated sandbox and not a substitute for
G-A/G-B qualification.

Use it only for explicitly allowlisted repositories whose maintainers trust
the workflow and source being tested. Do not pass production secrets to the
workflow. GitHub-hosted runners have outbound network access unless the
workflow/organization separately constrains it; a malicious workflow can read
the checked-out repository and exfiltrate accessible data.

## GitHub App permissions

Use a read-only GitHub App installation token with **Checks: Read-only** and
Metadata: Read-only. The provider requests only Checks read; Metadata may be
returned implicitly by GitHub. Do not grant Checks write, Actions write,
Contents write, Pull requests write, or other write permissions.

The token provider can be configured separately from the source provider:

```python
checks_token_provider = GitHubAppInstallationTokenProvider.from_environment(
    requested_permissions={"checks": "read"}
)
```

The same App ID, installation ID, and private key secret variables documented
in [GitHub App Source Integration](GITHUB-APP-SOURCE.md) are used. The App
installation must include the pilot repository and the Checks read permission.
Tokens remain in the Factory control plane and are never sent to CI or project
code.

## Runtime contract

The adapter accepts exactly:

```json
{
  "repository": "Ahmeddakhli/TransitX",
  "source_revision": "<full immutable commit SHA>",
  "required_checks": ["CI", "PHPUnit"],
  "timeout_seconds": 900,
  "poll_interval_seconds": 5
}
```

Each required check name must match a completed check run from the
`github-actions` app on the exact requested commit SHA. A failed, cancelled,
skipped, or otherwise non-success conclusion fails verification. Missing or
in-progress checks are polled until success or timeout. More than 100 check
runs is rejected rather than partially verified.

Example construction:

```python
runtime = GitHubActionsChecksRuntime(
    checks_token_provider,
    allowed_repositories={"Ahmeddakhli/TransitX"},
)
```

The runtime can be passed to `RuntimeSupervisor` as a verification adapter
after the project PR and required workflows already exist. It does not trigger
those workflows. The same read-only operation is available from the CLI:

```bash
sf github checks \\
  --repository Ahmeddakhli/TransitX \\
  --commit FULL_IMMUTABLE_COMMIT_SHA \\
  --required-check CI \\
  --required-check PHPUnit \\
  --allowed-repository Ahmeddakhli/TransitX \\
  --timeout 900 \\
  --poll-interval 5
```

## Workflow requirements

The target repository must own the required workflow definitions. At minimum:

- Trigger on `pull_request` for the intended base branch.
- Set explicit least-privilege workflow permissions (normally
  `contents: read`).
- Use `actions/checkout` with `persist-credentials: false`.
- Do not expose repository, organization, deployment, or cloud secrets.
- Pin third-party actions to reviewed immutable commit SHAs.
- Use exact stable check names in the Factory verification contract.

A successful result means only that the specified GitHub Actions checks passed
for the exact commit. It does not prove that the code is secure, that tests are
complete, or that a sandbox isolation proof passed.
