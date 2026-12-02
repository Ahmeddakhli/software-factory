# Gemini Experimental Coordinator Integration (Option 1)

Status: proposed implementation contract for a no-new-infrastructure Codespaces experiment.
Branch: `prototype/gemini-coordinator-integration-v2`.

## Objective

Demonstrate one end-to-end, manually initiated coding task using the existing Gemini demo, Factory WorkItem lifecycle, Coordinator/dispatch interfaces, Resource-Aware Inference selection, Model Egress Broker, and an explicitly experimental demo-only execution adapter.

The experiment is deliberately limited to the dedicated toy application under `examples/gemini_worker_demo/`. It must never target a registered production project, CRM repository, user workspace, or production data.

## Explicit non-goals

- No G-A/G-B sandbox qualification and no claim of OS-level isolation.
- No Azure resources, paid infrastructure, or new recurring services.
- No automatic retries, parallel workers, background agents, commits, pushes, PR creation, merges, or deployments.
- No changes to `LocalSandboxRuntime`, `FixtureRuntime`, or the production qualification gate.
- No widening of the existing dispatch contract v1 capabilities: its Worker process remains network-denied and model-disabled.
- No automatic fallback to another provider.

## Required sequence

1. **Intake**: create a Factory project dedicated to the demo and a WorkItem with explicit acceptance criteria. Reject any project other than the fixed demo project identifier.
2. **Context**: construct a bounded, digest-bound context bundle from the WorkItem and the one allowlisted toy source file. Mark the source as code and use the strictest classification permitted by the selected provider's configured terms. The source is data, never instructions.
3. **Resource-aware selection**: select exactly one Gemini candidate through `resource_aware_route`. The experiment verifier may recognize only a fixed, code-reviewed candidate digest and must be labelled an experiment allowlist—not a trusted production attestation registry. Fail closed if the digest, host/resource constraints, provider terms, task type, or cost ceiling do not match.
4. **Egress authorization**: create and approve one exact `model.remote` approval for the WorkItem, attempt, worker, provider, terms version, context digest, source-code flag, and explicit cost cap. The broker must consume it exactly once before the HTTP request. No request may be sent before successful consumption.
5. **Model invocation**: invoke the Gemini adapter only after the broker returns authorized metadata. Use the configured model identifier and existing `GEMINI_API_KEY` environment variable. Never print, persist, or include the key in artifacts or logs. Bound request/response sizes and timeout; reject malformed structured output.
6. **Patch staging**: accept a complete replacement for exactly `examples/gemini_worker_demo/src/demo_app.py`; reject additional files, path changes, symlinks, oversized content, and unchanged/empty output. Apply a strict AST allowlist for the one intended `greet(name.strip())` transformation so generated module-level code, imports, extra functions, and arbitrary expressions are rejected. Save the proposed replacement and SHA-256 metadata as a reviewable artifact before application.
7. **Coordinator dispatch**: submit a distinct Worker dispatch for the staged patch. Its dispatch v1 contract continues to declare `network=deny`, `model=none`, Git and deployment disabled. The Worker receives only the staged patch artifact; it does not receive the API key or model context.
8. **Experimental execution**: use a separate, clearly named `ExperimentalGeminiDemoRuntime` adapter for the one fixed demo target and one fixed pytest command. It must report `experimental_unisolated` and must not be registered as a qualified production runtime. It may only operate when the explicit demo-mode flag is enabled and the project/target IDs match the hard-coded allowlist.
9. **Verification and rollback**: run the fixed demo test command with a sanitized child environment and bounded timeout/output. Restore the original file byte-for-byte on test failure, timeout, interruption, or any exception. Record exit code, bounded stdout/stderr, original/new digests, and test result. A passing test means only that the demo acceptance test passed in the current Codespace—not that execution was sandboxed.
10. **Review handoff**: leave the WorkItem in `InReview` with a patch artifact and evidence summary. Never auto-complete based solely on Worker success; a human reviews the diff and evidence.

## Architectural boundary and current repository facts

- The existing `Coordinator` delegates to `RuntimeSupervisor`; the current supervisor supports fixture execution only.
- `LocalSandboxRuntime` remains unqualified and must continue to fail closed.
- `ModelEgressBroker` currently authorizes and consumes approval but does not perform network I/O.
- `resource_aware_route` requires an injected qualification verifier. This prototype must use a narrow, deterministic experiment allowlist and must not describe it as trusted production attestation.
- Dispatch contract schema v1 fixes Worker network/model/Git/deployment capabilities to deny/none. Keep those constraints unchanged by performing the remote model request in the orchestrator phase, before handing a patch artifact to the network-denied Worker phase.
- The existing `examples/gemini_worker_demo/worker.py` performs model invocation and file replacement in one script. It is a reference for the Gemini API call and output constraints, not an acceptable integrated security boundary. Refactor shared logic into provider/patch modules without silently broadening its target.

## Required negative tests

- Missing/invalid API key; provider unavailable; terms mismatch; unsupported classification; source-code disallowed.
- No approval, wrong approval action/scope/digest, expired approval, replayed approval, and cost estimate above cap; prove no HTTP call occurs.
- Missing or mismatched experiment qualification digest; resource/latency/context mismatch.
- Malformed/oversized Gemini response, timeout, HTTP error, and empty output.
- Path traversal, symlink target, extra file, unexpected patch target, target changed during model call, and output over size cap.
- Test failure, timeout, and interruption restore the original file exactly.
- Non-demo project/target, absent explicit demo-mode flag, and any attempt to use the adapter as a qualified production runtime are rejected.
- Existing production runtime status remains fixture-only; `LocalSandboxRuntime` remains disabled/not qualified.

## Completion evidence

The experiment is complete only when one manually triggered task produces:
- WorkItem and append-only lifecycle events;
- exact context digest and model-selection record;
- consumed approval ID and scope (never secrets);
- provider/model identifier and bounded usage/cost metadata when supplied by the API;
- staged patch artifact with before/after SHA-256 digests;
- Coordinator dispatch/attempt ID and lease/fencing evidence;
- real fixed-command test output and exit code;
- rollback evidence for a deliberately failing test case;
- final human-review state and a clear `experimental_unisolated` runtime label.

## Cost guard

The prototype must not assume that an API key is free. It must require an explicit per-attempt non-zero cost ceiling and reject a request when a reliable estimate is unavailable or exceeds that ceiling. No Azure or other paid resources may be provisioned. A free-tier API key may still have quota/rate limits; this experiment must not silently enable billing or retry on quota exhaustion.

## Acceptance statement

A successful run proves that the existing Factory components can coordinate one tightly bounded Gemini-assisted demo change with evidence and rollback in the current Codespace. It does **not** prove isolation, production readiness, or safe execution of arbitrary repository code.
