# Linux Sandbox Namespace Preflight

## Purpose

T-023 needs evidence about whether the intended host permits the Linux
namespaces that may be used by a future local sandbox adapter. The existing
runtime inventory only reports whether the unshare executable exists.
This preflight separately checks whether the current Codespaces process can
create user+mount, network, and PID namespaces.

## Run

From the repository root:

    python scripts/diagnostics/sandbox_preflight.py

## Exact behavior

- Uses the discovered unshare executable, if present.
- Starts only a bounded /bin/true child process for each probe.
- Uses an argument array; no shell is invoked.
- Each attempt has a five-second timeout.
- Emits only success booleans and coarse failure categories, never raw stderr.
- Does not run project code, mount project files, change host settings, or
  generate network traffic.

## Interpretation

A successful user+mount probe means only that this process could create those
namespaces. A successful network probe means only that a network namespace
could be created; it does not prove that egress is blocked or mediated. A
successful PID probe means only that a PID namespace could be created.

**This is not a sandbox qualification and must never authorize worker execution.**
It does not test filesystem boundaries, mount propagation, capabilities,
seccomp, cgroups, CPU/memory/PID limits, network egress enforcement, cleanup,
policy/verifier tampering, or credential isolation. The full T-023 proof suite
must test those properties before any untrusted worker code is allowed to run.

## Current Codespaces evidence

The owner-provided runtime inventory reports Linux x86_64, Python 3.12.11,
two logical CPUs, non-root execution, and an unshare executable. Docker,
Podman, bubblewrap, Firejail, and nsjail were not found. Namespace creation
permissions remain unknown until this preflight is run on that Codespaces host.

The runtime inventory also reported GITHUB_TOKEN present. Its value was
not read. Future worker processes must receive a deliberately constructed
environment allowlist and must not inherit the Codespaces environment or GitHub
credential variables.

## Decision

Do not select unshare as the production sandbox based on this preflight.
Treat it as a candidate capability only. Keep worker execution disabled until
T-023 and the relevant security gates pass.
