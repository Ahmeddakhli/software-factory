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

## Working principles

- Keep each project isolated and explicitly scoped.
- Follow the Spec-Driven Development lifecycle.
- Require human approval for sensitive decisions and production-impacting actions.
- Verify changes with evidence before proposing a merge.
- Workers are not permitted to execute against real project repositories until the local sandbox proof suite passes.
