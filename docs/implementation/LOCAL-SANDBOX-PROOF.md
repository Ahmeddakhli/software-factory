# Local Sandbox Proof Suite (T-023 / G-A)

This milestone adds a reproducible host fingerprint and a fail-closed proof-report contract. It does not qualify or enable a Worker runtime.

## Required G-A checks

A candidate adapter must provide digest-bound evidence for all of:

1. Filesystem isolation and read-only host root.
2. Workspace-only write boundary.
3. Process/PID isolation and process limits.
4. CPU, memory, wall-clock, and process resource limits.
5. Network namespace and default-deny egress.
6. Factory policy integrity against Worker modification.
7. Verifier integrity against Worker modification.
8. Cleanup of processes, mounts, workspaces, and temporary resources.

The proof-suite digest binds the required check set and suite version. Reports also bind to a coarse host fingerprint; a report from another host is not reusable.

## Current commands

    sf sandbox inspect
    sf sandbox status
    sf sandbox validate-report --file <qualification-report.json>

inspect reads host capability metadata and runs only the existing bounded namespace preflight, whose subprocess command is fixed to /bin/true. It does not run Worker code, mount project files, or change host settings.

## Attestation gate

A SHA-256 report digest detects accidental or unauthorized edits only when the report itself is trusted; it is not a signature. Even if every isolation check says Passed, the report remains NotQualified until a trusted attestation verifier validates the signer and signature. That attestation verifier is not implemented yet.

LocalSandboxRuntime remains disabled and has no bypass flag. This report validator is not wired to enable it. G-B (Tool Gateway/broker integration) is also outstanding. No Worker code or TransitX project files are executed by this proof-suite implementation.
