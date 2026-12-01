# Owner Handoff — Codespaces Verification

**Purpose:** Complete the small amount of verification that cannot be performed through the GitHub repository connection.
**Current branch:** `implementation/foundation-v0.1-main`
**Pull request:** https://github.com/Ahmeddakhli/software-factory/pull/4

## What is already verified remotely

- GitHub Actions workflow for the current foundation commit completed successfully on Python 3.12.
- The workflow installed the package and development dependencies, then completed the pytest step successfully.
- This does not prove that the user's Codespaces container was created successfully or that the environment works interactively.

## Owner steps — perform when convenient from a computer

1. Open the pull request above and confirm its head branch is `implementation/foundation-v0.1-main`.
2. Open the existing Codespace for this repository and branch. Do not create another Codespace unless the existing one is unavailable.
3. Open a new Terminal in VS Code/Codespaces.
4. Paste and run this block:

```bash
printf '\n--- LOCATION ---\n'
pwd
printf '\n--- BRANCH ---\n'
git status --short --branch
printf '\n--- PYTHON ---\n'
python --version
printf '\n--- INSTALL ---\n'
python -m pip install -e '.[dev]'
printf '\n--- CLI ---\n'
sf --help
printf '\n--- TESTS ---\n'
python -m pytest
```

5. Send the complete terminal output or a screenshot. Do not paste tokens, passwords, private keys, or other secrets.

## Expected result

- Current directory is the repository workspace.
- Branch is `implementation/foundation-v0.1-main`.
- Python reports version 3.12.x.
- Editable installation succeeds.
- `sf --help` displays the CLI commands.
- Pytest exits with code 0.

## If something fails

Send the full error output without attempting destructive fixes. Do not run `git reset`, `git clean`, `sudo`, Docker privileged commands, or commands that alter project data.

## What this does not authorize

This verification does not qualify Codespaces as a Worker sandbox. Do not run coding agents against TransitX or any other real project from this environment. Do not merge the pull request or deploy anything as part of this checklist.