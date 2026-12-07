# Experimental full-flow profile (`experimental-full-flow`)

Opt-in, not in the CLI, not enabled by default. Code: `src/software_factory/experimental_full_flow.py`. Tests: `tests/test_experimental_full_flow.py` (offline, fake Gemini transport, test-only ephemeral keys).

## Flow
idea -> WorkItem (`service.create_work_item`) -> specification (`validate_specification`) -> workforce plan + task DAG (`plan_workforce`, `persist_workforce_plan`) -> PENDING `worker.execute` approval (owner approves) -> dispatch attempt -> Coordinator -> `FullFlowRuntime` -> **one** `invoke_resource_aware_model` call (exact `model.remote` approval, token caps, pinned pricing, qualification gates) -> strict JSON/file parser (only `slugify.py`) -> workspace in `LocalSandboxRuntime` (signed `local-5` proof re-verified each run, network denied, env cleared) -> Factory-authored `unittest` suite -> evidence report (digests, exit code, test result).

## Boundaries
Enabled only with the constructor flag AND `SF_EXPERIMENTAL_FULL_FLOW=1`. One model call per runtime, no retry. Tests are written by the Factory, not the model. Generated code never runs on the host. Reports hold digests only; `[REDACTED]` replaces key-shaped strings. The legacy `gemini_provider.py` adapter now refuses to construct. Synthetic project `fullflow-demo` only.

## Not done / still blocking a live run
1. Pricing policy file (source URL, retrieval date, rates, pinned SHA-256) - owner input needed.
2. Human reviewer: key, pinned fingerprint, signed adapter manifest and model-qualification manifest.
3. Model qualification evidence: the evaluation suite is 10 calls; a live run needs a signed qualification (owner decides: full suite or a reduced, documented one).
4. Gemini terms/data-use assessment (owner decision, recorded).
5. A live-run script wiring the real gates (pins, manifests, pricing, signed local-5, approvals). It does not exist yet.
6. Delegation binding (`workforce_lifecycle.bind_dispatch_attempt`) is not used by this profile; the attempt is created directly.

## Owner-approved limits and pricing (2026-12-05)

- Token caps for the live run: `max_input_tokens` = 1,000,000, `max_output_tokens` = 65,536. The caps stay mandatory and enforced (sent as `maxOutputTokens`, response discarded on overrun, bound into the approval scope); they are merely set very high. The model's real limits may be lower and the API may reject or truncate.
- Pricing: owner-declared free tier (`tier: free_declared`, zero rates, signed declaration pinned by SHA). Unverified: that the key's project is not billed, free-tier data-use terms, rate limits.
- One model call per run. Not yet authorized: any live call (needs the separate exact-run approval).

## Implementation audit correction (2026-12-07)

The source now calls `bind_dispatch_attempt` when enqueueing the attempt, and the runtime declares `requires_dispatch_binding = True`; the supervisor installs `verify_dispatch_binding` and the runtime rechecks that binding before and after the model call. The older statement above that the binding is not used is therefore stale and should not be relied on.

This does **not** close the lease/fencing gap. The supervisor validates the lease before calling `runtime.execute`, but the runtime method receives only the dispatch contract, not the claimed lease token and fencing generation. Its intrinsic binding check confirms the attempt is `Running` but does not prove that the caller still owns the current lease. A lease can expire or be reclaimed after the supervisor's check and before/during runtime work. The post-model binding recheck can discard a response after the request has already been sent; it cannot undo that external request.

Until the runtime receives and validates an immutable lease-bound execution context at the relevant boundaries, treat this profile as experimental and do not enable live execution. No change to the sandbox qualification evidence or live-provider authorization is implied by this documentation correction.

The current implementation now passes a lease context from `RuntimeSupervisor` to `FullFlowRuntime`. The context includes attempt ID, dispatch ID, worker ID, contract digest, lease token, and fencing generation. `FullFlowRuntime` independently checks the persisted contract and Workforce binding, then validates the current lease against the authoritative dispatch store before the model call, after the model response, and immediately before generated-code sandbox execution. Direct runtime calls without a valid context fail closed once the attempt is otherwise eligible.

This closes the previously missing supervisor-to-runtime lease-context handoff. It does **not** eliminate the external-call TOCTOU race: the lease can still change after the final pre-request validation and before the provider receives the request. A one-shot external invocation reservation and an indeterminate/reconciliation state remain required before any live call. The change also does not qualify the local sandbox or prove that generated code ran under the historical local-5 evidence.
