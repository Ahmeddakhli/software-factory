# Software Factory

A local-first, spec-driven workspace for building and operating multiple software projects.

## Current implementation

The first executable foundation is available as a Python 3.12+ CLI:
- Initialize a local SQLite Factory database with versioned schema migrations.
- Register and list projects.
- Create and list WorkItems with explicit acceptance criteria.
- Record append-only domain events for project registration and WorkItem creation.
- Run the automated test suite in GitHub Actions.

See [Foundation v0.1](docs/implementation/FOUNDATION-v0.1.md) for installation, commands, verification, and current limitations.

## Development with GitHub Codespaces

Codespaces is supported as an optional development and test environment; it does not change the Factory's local-first runtime architecture.

1. Open the repository on the branch containing your work and choose **Code → Codespaces → Create codespace**.
2. Choose a **2-core** machine to keep the environment modest.
3. Wait for the Python 3.12 environment and development dependencies to finish installing.
4. Run the checks below.

```bash
sf --help
python -m pytest
```

See [Codespaces development guide](docs/implementation/CODESPACES.md) for cost controls, scope, and security limitations. Stop the Codespace when finished and review your account's current included usage and spending limits before creating one.

## Working principles

- Keep each project isolated and explicitly scoped.
- Follow the Spec-Driven Development lifecycle.
- Require human approval for sensitive decisions and production-impacting actions.
- Verify changes with evidence before proposing a merge.
- Workers are not permitted to execute against real project repositories until the local sandbox proof suite passes.
