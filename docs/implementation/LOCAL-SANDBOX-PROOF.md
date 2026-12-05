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

A SHA-256 report digest detects accidental or unauthorized edits; it is not a signature. The Factory now implements Ed25519 signature verification against an explicit public-key trust store. The trust store must be pinned out of band, stored outside project workspaces, and must not be group/world writable. The Factory does not generate or store signer private keys.

The attestation signature binds the complete proof report (excluding only the signature bytes, their digest, and the report digest itself) to the signer ID and Ed25519 algorithm. The report digest separately binds the final signature and signature digest. Schema version 2 invalidates older proof reports.

Validate with:

    sf sandbox validate-report --file <qualification-report.json> --trust-store <trusted-attestors.json>

The trust store schema is version 1 and contains signer IDs mapped to an Ed25519 raw public key encoded as base64. The signer must independently review the evidence before signing the canonical payload returned by attestation_signing_payload(). No trusted signer or public key is provisioned in this repository, so reports remain NotQualified until the owner pins a trusted public key and an external signer produces a valid signature.

LocalSandboxRuntime remains disabled and has no bypass flag. This report validator is not wired to enable it. G-B (Tool Gateway/broker integration) is also outstanding. No Worker code or TransitX project files are executed by this proof-suite implementation.


### Trust store example

Install the optional verifier dependency with:

    python -m pip install "software-factory[security]"

The trust store is a JSON file outside all project workspaces, for example
~/.software-factory/trust/attestors.json:

    {
      "schema_version": 1,
      "trusted_signers": {
        "independent-reviewer-2026": {
          "algorithm": "Ed25519",
          "public_key": "<base64-encoded 32-byte raw public key>"
        }
      }
    }

Protect the file and its parent directory from group/world writes (for example
chmod 600 attestors.json and chmod 700 the trust directory). The private key
must remain with the independent signer and must never be placed in a project
workspace, repository, Worker environment, or CI artifact. A signer should
review the proof evidence and sign the canonical bytes returned by
attestation_signing_payload(report). The report must then include the
base64 signature and SHA-256 digest before its final report_digest is computed.


### Owner attestor workflow

The Factory can create an encrypted owner-held key outside the repository and
pin its public key in the local trust store:

    sf sandbox init-attestor

After all required checks have Passed, the report has been reviewed, and its
evidence is acceptable, the owner can sign it:

    sf sandbox attest-report --file <qualification-report.json> --reviewed

The command prompts for the private-key passphrase, confirms that the private
key matches the pinned public key, refuses incomplete reports, and writes the
signature atomically. The private key is encrypted and mode 0600; the key and
trust store are kept under ~/.software-factory, not in the project workspace.

An owner-generated key represents **owner approval**, not an independent
third-party security audit. If policy requires independent attestation, pin a
public key supplied out of band by that independent reviewer and do not use
the owner key as a substitute. No key is generated automatically and no
report is signed by a Worker.


## Local bwrap runner and LocalSandboxRuntime (T-023 follow-up)

`software_factory/local_sandbox.py` runs commands in `bwrap` (user/pid/net/ipc/uts/cgroup namespaces,
all capabilities dropped, nested user namespaces disabled, read-only `/usr`, one writable `/work`,
no `/home`), under a seccomp-BPF deny-list (`seccomp_filter.py`, x86_64 only, hand-assembled, no
libseccomp dependency), inside a transient `systemd-run --user --scope` cgroup (MemoryMax, MemorySwapMax=0,
TasksMax, CPUQuota) plus rlimits. Scopes are stopped, `reset-failed` and verified gone after every run; a
scope that cannot be torn down raises (fail closed). The seccomp filter is a deny-list, not an allow-list.

`sf sandbox prove-local --out-dir DIR` executes benign probes for all required checks and writes
`report.json` (unsigned, `not_qualified`) and `evidence.json`. Each `evidence_digest` is the SHA-256 of the
recorded observations. `adapter_id` embeds a digest of the runner source, so a report signed for older
enforcement code is rejected as stale.

`LocalSandboxRuntime()` with no arguments stays disabled. It executes only when given a
`LocalSandboxQualificationGate(report, trust_store)`, which re-verifies on every call: the signed report,
the pinned trust store, the current runner digest, and the live host fingerprint. It creates a private
workspace per attempt, always removes it, and returns exit code 124 on timeout.

Not provided: signing (owner action), an allow-list seccomp policy, non-x86_64 support, Worker adapter/model
qualification. Worker execution remains disabled until the owner signs a current report and wires the gate.

### CPU quota proof and its limits
`resource_limits` now also requires measured CPU throttling: a 3 s busy loop is run under CPUQuota 100% (expect >2.4 CPU-s),
25% (expect <1.2) and two spinners sharing one 50% group budget (expect <2.4 total). The metric is CPU seconds consumed
(`process_time`), not wall-clock duration. Limitations: quota is enforced by CFS in 100 ms periods, so results have
granularity; heavy host load can make the unlimited control run below 2.4 CPU-s, which fails the check (a false negative,
never a false pass); on hosts with fewer cores than spinners the shared-budget case is weaker evidence. Re-run on a quiet host.

### Scope-residue check (hardened after independent review)
`unit_residue()` walks the scope's entire cgroup subtree (nested cgroups included), treats an unanswered systemd
query as "unknown" (never clean), and `run_sandboxed` signals a process group only while its leader is still
running (stragglers die through the scope kill). Reports generated before this change are stale.
