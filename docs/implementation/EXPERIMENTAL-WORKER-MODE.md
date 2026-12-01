# Experimental Worker Mode

## Purpose

Experimental Worker Mode is a narrowly scoped bridge to a real process
execution attempt while the full Local Sandbox Proof Suite (G-A) remains open.
It is not a replacement for G-A and must not be used for arbitrary project code.

## Runtime boundary

- Runs only on a Linux GitHub-hosted Actions runner and requires the workspace
  to exactly match `GITHUB_WORKSPACE`.
- Executes exactly `python -m pytest`; no shell strings, arbitrary argv,
  package installation from task input, model invocation, Git operation, or deployment.
- Uses `shell=False`, `stdin=DEVNULL`, a bounded wall timeout, Linux CPU and
  address-space limits, process-group termination, bounded streaming output,
  and a subprocess environment allowlist.
- The workflow grants only `contents: read`, disables checkout credential
  persistence, and passes no application secrets to the subprocess.
- The runner is disposable, but this mode does **not** prove filesystem or
  network isolation. GitHub-hosted runner egress is not blocked by this
  implementation. Repository test code executes with the runner's user
  privileges and can access the checked-out workspace.
- Never use this mode for untrusted pull requests, third-party repositories,
  production data, or secret-bearing jobs.

## Run

The `Experimental Worker Smoke` workflow runs only after trusted pushes to
`main`, `implementation/**`, or `security/**`, or through an explicit
`workflow_dispatch`. It does not run on pull requests. The ordinary Factory
CI workflow runs the test suite for pull requests without invoking this Worker.
It creates a temporary
Factory database, creates and approves one exact dispatch attempt, and runs
the fixed test command through `Coordinator` and `ExperimentalCiRuntime`.
A successful result proves that the Factory dispatch/supervision path invoked
a real process and recorded its exit status. It does not prove an autonomous
AI Worker, source-code modification, or a qualified sandbox.

## Exit criteria for the next stage

1. Smoke workflow completes with a successful dispatch attempt and non-zero
   evidence of executed tests.
2. Runtime boundary regression tests pass.
3. G-A/G-B qualification is completed before accepting arbitrary Worker code,
   project-defined commands, secrets, network access, Git writes, or deployment.
