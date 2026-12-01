# SPIKE-01 — Spec Kit CLI qualification

**Status:** Passed for pinned CLI installation and disposable headless scaffold generation  
**Pinned release:** Spec Kit `v1.4.5`  
**Resolved upstream commit:** `6ba8beefff8d6408cadd62038e92d459093e33a8`  
**Runner:** GitHub-hosted Ubuntu 26.04, Python 3.12.16, x86_64  
**Toolchain pinning:** immutable action commit SHAs and uv 0.13.10  
**Execution boundary:** Disposable GitHub Actions runner fixture only; no Factory or project files were initialized or modified.

## Why this pin

The official Spec Kit release page identifies `v1.4.5` as the latest stable release at the time this spike was prepared (2026-12-01). The official installation guide documents source installation pinned to an exact release tag. The tag resolved during qualification to commit `6ba8beefff8d6408cadd62038e92d459093e33a8`; the repeatable workflow pins that immutable commit rather than relying on a movable tag.

```bash
uv tool install specify-cli --from git+https://github.com/github/spec-kit.git@6ba8beefff8d6408cadd62038e92d459093e33a8
```

The workflow also pins the setup action revisions and uv version used by the qualification run.

## Qualification procedure and observed result

Workflow: `.github/workflows/spec-kit-spike.yml`

1. Clean Ubuntu GitHub Actions runner with Python 3.12.16 — **passed**.
2. Install official CLI from the exact Spec Kit source commit — **passed**; installed package reported `specify-cli==1.4.5`.
3. Run `specify version` — **passed**; reported CLI 1.4.5, Python 3.12.16, Linux, x86_64.
4. Run `specify --help` — **passed**; observed top-level commands: `init`, `check`, `version`, `mcp`, and `self`.
5. Initialize fixture non-interactively with Copilot integration and shell scripts — **passed**:
   ```bash
   specify init sf-spike-fixture --integration copilot --non-interactive --ignore-agent-tools --script sh
   ```
6. Assert `.specify` exists — **passed**.
7. Record file inventory and SHA-256 hashes — **passed** in CI logs.

The successful pre-hardening run is [available here](https://github.com/Ahmeddakhli/software-factory/actions/runs/46583269569). The immutable-action/source pin hardening is rerun by the current branch workflow.

## Observed command-to-artifact mapping

The disposable fixture generated the following groups:

| Area | Observed artifacts |
|---|---|
| Agent skills | `.github/skills/speckit-{analyze,checklist,clarify,constitution,converge,implement,plan,specify,tasks}/SKILL.md` |
| Integration metadata | `.specify/integration.json`, `.specify/integrations/copilot.manifest.json`, `.specify/integrations/speckit.manifest.json` |
| Constitution | `.specify/memory/constitution.md`, `.specify/memory/.constitution-template.json` |
| Shell helpers | `.specify/scripts/bash/{check-prerequisites,common,create-new-feature,resolve-template,setup-plan,setup-tasks}.sh` and `markdown_sections.py` |
| Templates | `.specify/templates/{checklist,constitution,plan,spec,tasks}-template.md` |
| Workflow | `.specify/workflows/speckit/workflow.yml`, `.specify/workflows/workflow-registry.json` |

The complete observed inventory and per-file SHA-256 values are preserved in the workflow log. This is a scaffold inventory, not an endorsement or security review of every generated file.

## Important observations

- Process commands such as specify, plan, tasks, implement, clarify, and analyze are invoked inside the coding agent; they are not equivalent to top-level terminal subcommands.
- The installer displayed an explicit warning that agent folders may contain credentials or private artifacts and recommended reviewing `.github/` ignore rules. Generated agent folders must not be copied into a repository blindly.
- The `--ignore-agent-tools` option allowed scaffold generation without installing or invoking GitHub Copilot.
- No coding agent was invoked and no project repository was opened.

## Acceptance criteria

- [x] Exact pinned release installs successfully.
- [x] CLI reports its version and exposes a usable help/command surface.
- [x] Headless initialization completes without interactive input.
- [x] Generated scaffold is present in the disposable fixture.
- [x] File inventory and hashes are captured in CI logs.
- [x] Factory repository and any project repository remain untouched by the fixture command.

## Decision

**Accept Spec Kit v1.4.5 as a qualified SDD scaffolding candidate for a controlled adapter experiment.** Do not make it a mandatory runtime dependency and do not bulk-import generated skills, scripts, templates, or workflow components. Next, inspect only the specific files needed for the adapter, pin their source hashes, and wrap them behind Factory-owned contracts and policies.

## Boundaries and follow-up

- This spike qualifies CLI installation and headless scaffold generation only.
- It does not qualify any coding-agent integration, Worker, model provider, project repository access, or sandbox.
- It does not authorize importing upstream/community extensions, presets, workflows, or skills.
- A future adapter must preserve Factory-owned SDD stages and record source/version/digest for any adopted upstream artifact.
