# GitHub Codespaces Development Guide

## Purpose and boundary

Codespaces is an optional, disposable development environment for editing the Factory foundation and running its tests. It is **not** the Factory's production runtime, a qualified Worker sandbox, or authorization to execute coding agents against real project repositories.

The architecture remains local-first. Cloud execution and cloud Workers remain separately gated and are not enabled by this configuration.

## Create the environment

1. Open `Ahmeddakhli/software-factory` on the branch you intend to work on.
2. Select **Code → Codespaces → Create codespace on <branch>**.
3. Select a 2-core machine. Check the current included quota and spending controls in GitHub Billing before creation; included usage and prices can change.
4. Wait for the container to finish creating. The post-create step installs this project and its pytest development dependency.
5. Verify the environment:

```bash
python --version
sf --help
python -m pytest
```

## Cost controls

- Prefer the 2-core machine for this small Python foundation.
- Stop the Codespace when you finish; closing a browser tab does not necessarily stop the machine.
- Review the Codespaces usage page and budget/spending limits in GitHub Billing.
- Do not assume Student Developer Pack benefits increase Codespaces quota; verify the entitlement shown in your account.
- This repository configuration does not set an idle timeout or billing budget. Configure those in GitHub account settings.

## Security scope

This development container intentionally:
- Does not enable privileged mode, Docker-in-Docker, or host Docker socket access.
- Does not install or auto-start coding agents, model runtimes, Workers, or background services.
- Does not configure secrets, personal access tokens, production credentials, or deployment credentials.
- Does not forward application ports.
- Installs only the repository's declared `dev` extra after the container is created.

Use Codespaces only for work you trust in this repository. Never paste secrets into source files, terminal history, issues, or logs. Use GitHub's supported secret mechanisms only when a later, explicitly scoped task requires them.

## Current limitations

A passing test suite in Codespaces does not prove OS-level sandbox isolation. The Factory's local sandbox proof suite, policy enforcement, egress controls, independent verification, and delivery gates remain mandatory before any real-project Worker execution. No merge, deployment, or production action is performed by this setup.
