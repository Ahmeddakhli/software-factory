# SPIKE-01 — Spec Kit CLI qualification

**Status:** Executable qualification in progress  
**Pinned release:** Spec Kit `v1.4.5`  
**Source:** Official `github/spec-kit` release tag  
**Execution boundary:** Disposable GitHub Actions runner fixture only; no Factory or project files are initialized or modified.

## Why this pin

The official Spec Kit release page identifies `v1.4.5` as the latest stable release at the time this spike was prepared (2026-12-01). The official installation guide documents source installation pinned to an exact release tag:

```bash
uv tool install specify-cli --from git+https://github.com/github/spec-kit.git@v1.4.5
```

The exact tag is pinned so a future upstream release cannot silently change the spike result.

## Qualification procedure

Workflow: `.github/workflows/spec-kit-spike.yml`

1. Use a clean Ubuntu GitHub Actions runner with Python 3.12.
2. Install the official CLI from the exact `v1.4.5` source tag.
3. Record `specify version` and the top-level CLI command surface.
4. Run a non-interactive initialization into a disposable directory under `$RUNNER_TEMP`, using the Copilot scaffold integration while skipping the agent executable check.
5. Assert that the generated `.specify` directory exists.
6. Record the generated file inventory and SHA-256 hashes in the workflow log.

The fixture is not a project onboarding, does not contain application code or secrets, and is discarded with the hosted runner. No coding agent is invoked.

## Acceptance criteria

- [ ] Exact pinned release installs successfully.
- [ ] CLI reports its version and exposes a usable help/command surface.
- [ ] Headless initialization completes without interactive input.
- [ ] Generated scaffold is present in the disposable fixture.
- [ ] File inventory and hashes are captured in CI logs.
- [ ] Factory repository and any project repository remain untouched by the fixture command.

## Command-to-artifact mapping

Pending the first successful run. Record only commands and artifacts actually observed in the workflow logs; do not infer generated paths from examples or upstream docs.

## Result

Pending GitHub Actions run.

## Boundaries and follow-up

- This spike qualifies CLI installation and headless scaffold generation only.
- It does not qualify any coding-agent integration, Worker, model provider, project repository access, or sandbox.
- It does not authorize importing upstream/community extensions, presets, workflows, or skills.
- Review generated scaffold content before selecting any artifacts for the Factory's own SDD adapter.
- If the spike fails, preserve the logs, diagnose the failure, and update this record before changing the pin or flags.
