# Read-only Runtime Inventory

## Purpose

`scripts/diagnostics/runtime_inventory.py` records a minimal, secret-safe snapshot of the current Linux/macOS/Windows host capabilities to support T-003 runtime discovery.

## Run

From the repository root:

```bash
python scripts/diagnostics/runtime_inventory.py
```

The output is JSON and can be attached to a diagnostic report. Review it before sharing.

## What it reads

- OS family/release/architecture and Python version.
- Logical CPU count, available host memory where exposed, cgroup CPU/memory limits where exposed, and free space on the current filesystem.
- Presence/absence of selected executables using `shutil.which`; executable paths are not emitted.
- Presence/absence of selected credential-related environment variable names; values are never read or emitted.

## What it does not do

- Does not read environment variable values, credential files, keychains, SSH directories, Git configuration, or cloud metadata endpoints.
- Does not invoke shell commands or execute discovered tools.
- Does not make network requests, install packages, alter files, or change system configuration.
- Does not qualify any runtime or sandbox. Tool presence is discovery evidence only.

## Evidence boundaries

GitHub Actions can run this script against its own hosted runner, but that result is not evidence about the owner's Codespaces or local Linux host. A host-specific inventory must be collected on the intended host before selecting a sandbox mechanism or setting resource limits.

The script is deliberately advisory. A discovered `docker`, `podman`, or `bwrap` executable is not proof of safe isolation. The separate sandbox proof suite remains mandatory.
