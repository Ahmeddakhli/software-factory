# Gemini Adapter — Independent Review Package (PROPOSED, nothing signed)

Generated 2026-12-04T19:12Z, base commit `83fc05d` plus uncommitted changes. No key was used, no network call made, no key/signature created. Hashes: `SHA256SUMS` (same folder). Status tags: IMPLEMENTED / TESTED / VERIFIED / PENDING / NOT IMPLEMENTED.

## 1. Scope and contract
| Item | Value |
|---|---|
| Adapter under review | `src/software_factory/gemini_text_adapter.py` (`GeminiTextModelAdapter`), digest `bf8b6a1c4ba437957ae021c6d1b5e2fccc22444070fe3dc06c2fe0979d3f45b7` |
| Target model | `gemini-3.5-flash-lite` (adapter is constructed per model id; request `model_id` must equal it) |
| Provider id / terms | `google-gemini`; `terms_version` must be named by the owner (PENDING) |
| Classifications | `public` only, `supports_source_code=false` (proposed) |
| Interface | `invoke(request) -> {content, finish_reason, usage{input_tokens,output_tokens}}` |
| Transport | fixed host `generativelanguage.googleapis.com`, HTTPS, no redirects, 1 MiB response cap, key in `x-goog-api-key` header only, read at invoke time |
| Accepted response parts | `{text}` or `{text, thoughtSignature(str)}`; signature never returned |
| Rejected | any other part key, function calls, non-text parts, tool calls |
| Gateway re-check | `model_invocation._normalize_response`: exactly 3 keys, finish_reason in {stop,length,refusal,content_filter}, non-negative int usage |

## 2. Files and SHA-256 (reviewer recomputes with `sha256sum -c SHA256SUMS`)
See `SHA256SUMS`. In-scope: adapter, `model_invocation.py`, `provider_adapter_attestation.py`, `models.py` (egress broker), `inference.py` (routing), `sandbox.py` (Ed25519 trust store), legacy `gemini_provider.py` (out of the qualified path; listed because it uses `from None`), and the four test files. Out of scope but frozen: `local_sandbox.py` c14e6a05…, `seccomp_filter.py` 3f43112c…, signed `local-5` report (now `2b00f960…` after the owner's signature).

## 3. Test evidence
- 2026-12-04, local, fakes only (no network, `GEMINI_API_KEY` unset): `tests/test_gemini_text_adapter.py`, `test_gemini_model_invocation_integration.py`, `test_provider_adapter_attestation.py`, `test_model_invocation.py` → **63 passed in 3.1 s** (TESTED).
- Key-leak tests: `__context__`/`__cause__`/repr/str/traceback/caplog and frame-local walks, call-count transports (TESTED). Integration test asserts the key is absent from `events` and `approvals` rows (TESTED).
- Earlier full suite: 1027 passed (before this round; not rerun now).
- Live: owner ran a manual one-request check, `ADAPTER OK`, 210 in / 1 out tokens (owner-run, bypassed the gateway; evidence is the owner's terminal, not reproducible by the reviewer). Not a qualification.

## 4. Known risks (reviewer must weigh)
1. `adapter_digest` hashes only the one module file defining the class; `models.py`, stdlib `ssl/urllib`, and the transport base are outside it. Mitigation: the reviewer's signed statement should list the full SHA256SUMS digest in the review notes (signed manifest has no free-text field → see §5 gap).
2. `self._api_key` stays on the adapter by design; the passthrough `except GeminiTextAdapterError: raise` trusts third-party transports.
3. Legacy `gemini_provider.py` still uses `from None` inside `except` (outside the qualified path; must never be registered).
4. Free vs paid usage unknown; tokens estimated by the caller (`estimated_cost_microusd` is declared, not measured).
5. Terms/data-use of the Gemini API tier is unverified; only `public` data may ever be sent.
6. Owner can edit the trust store, so independence is procedural unless the reviewer fingerprint is pinned out of band (§5).

## 5. Trust design
| Requirement | Mechanism | Status |
|---|---|---|
| Reviewer key independent of owner key | `ProviderAdapterAttestationGate` rejects any signer in `owner_signer_ids` and any signer whose public key fingerprint differs from `independent_signers[signer]` | IMPLEMENTED, TESTED |
| Private key never on factory host | Reviewer signs the canonical payload (`provider_adapter_manifest_signing_payload`) elsewhere; only the 64-byte signature is imported via `finalize_provider_adapter_manifest` | IMPLEMENTED; reviewer procedure PENDING |
| Public key + fingerprint pinned | Public key goes in `~/.software-factory/trust/attestors.json`; the SHA-256 fingerprint is passed to the gate (code/config) and must be confirmed by a second channel (phone, in person) | Gate IMPLEMENTED; no CLI/config loads `independent_signers` (grep: gate is not referenced outside its module) → NOT IMPLEMENTED |
| Owner self-signature refused | owner ids rejected; `owner-approval` is the only signer in the trust store today (VERIFIED by reading the file) | VERIFIED |
| Binding to digest/model/scope | manifest binds provider, adapter_digest, model_ids, terms_version, classifications, source-code flag, expiry ≤365 d; exact claim match required | IMPLEMENTED, TESTED |
| Invalidation on change | any file change alters digest (adapter file only, see risk 1) → claim mismatch → qualification fails; expiry; revoke by removing the signer/fingerprint | PARTIAL |
| Gaps to close before signing | (a) free-text/`review_digest` field to bind full SHA256SUMS and test results; (b) CLI to build/verify manifest; (c) shorter max age (recommend ≤30 d) | NOT IMPLEMENTED |

## 6. Reviewer procedure (no Gemini key needed)
1. Obtain the package out of band; run `sha256sum -c SHA256SUMS`; compare the adapter digest with §1.
2. Read the adapter: fixed host, no redirects, header-only key, response cap, `_normalize_response`, exception handling after `except` blocks.
3. Run the four test files offline with `GEMINI_API_KEY` unset; expect 63 passed.
4. Confirm the legacy provider is not registered anywhere.
5. Generate the Ed25519 key on the reviewer's own machine; send the public key and its SHA-256 fingerprint through a second channel.
6. Build the unsigned manifest with `build_provider_adapter_manifest(...)` (provider `google-gemini`, model `gemini-3.5-flash-lite`, `public`, no source code, short expiry), sign `provider_adapter_manifest_signing_payload`, return the signature; the owner finalizes with `finalize_provider_adapter_manifest`.
7. The gate re-verifies at every invocation.

## 7. Egress (`model.remote`) requirements — none granted
| Requirement | Today | Status |
|---|---|---|
| Exact model | scope has provider, not `model_id`; the adapter itself pins model id | GAP: add `model_id` to scope — NOT IMPLEMENTED |
| Data type | scope binds classification + source-code flag; context digest is the approval subject | IMPLEMENTED, TESTED |
| No secrets / real project data | classification `public` only; no secret scanner on the context | NOT IMPLEMENTED (procedural) |
| Cost cap | `cost_cap_microusd` and `estimated_cost_microusd` in scope; estimate ≤ cap | IMPLEMENTED; estimate is declared |
| Token cap | adapter `max_output_bytes`; no input-token cap in scope | PARTIAL |
| Expiry, single use | approval row `expires_at`, consumed once atomically | IMPLEMENTED, TESTED |
| No automatic fallback/retry | `automatic_retry/fallback=False` in the event | IMPLEMENTED, TESTED |
| Safe logging | key absent from events/approvals (test); failures record only the exception type | TESTED |
| Model qualification verifier | gateway takes an injected callable; no Gemini implementation exists | NOT IMPLEMENTED |

## 8. Order before the first real Worker
1. Owner names the independent reviewer; reviewer key generated off-host (PENDING).
2. Close gaps: model_id in egress scope, a full-package digest field, a loader for pinned reviewer fingerprints, a model qualification verifier (NOT IMPLEMENTED).
3. Reviewer review + signed manifest (PENDING).
4. Owner approves one `model.remote` with exact cost/token caps (PENDING).
5. Worker adapter, trusted verifier, independent read-only reviewer (NOT IMPLEMENTED; Worker execution is hard-disabled, `dispatch_attempts=0`, `approvals=0`).
6. Disposable pilot project, one small task, explicit go from the owner.

## 9. Update 2026-12-04 — gaps closed (code, tested; full suite 1030 passed)
| Gap | Change | Status |
|---|---|---|
| Egress scope lacked model | `model_id` is now in the `model.remote` approval scope (`models.py`, `inference.py`, `gemini_experiment.py`); an approval for another model is not consumed (new test) | IMPLEMENTED, TESTED |
| Manifest could not bind the package | required `package_digest` = SHA-256 of the reviewed `SHA256SUMS`, inside the signed payload | IMPLEMENTED, TESTED |
| 365-day validity | gate default now 30 days | IMPLEMENTED, TESTED |
| No loader for pinned reviewers | `load_pinned_reviewers(path)` (regular file, not group/world writable, owner-only, strict schema) feeds the gate | IMPLEMENTED, TESTED; not yet wired to a CLI |
| Digest covers one file | unchanged: `adapter_digest` still hashes only `gemini_text_adapter.py`; `package_digest` now carries the rest, but the gate does not recompute it | PARTIAL |
| Input-token cap | not added: scope keys containing "token" are rejected by design; adapter output bytes remain the only cap | NOT IMPLEMENTED |
| Model qualification verifier | still absent | NOT IMPLEMENTED |
`SHA256SUMS` was regenerated after these edits; the adapter file is unchanged (digest `bf8b6a1c…`).

## 10. Update — model-qualification verifier (code, tested; full suite re-run)
`src/software_factory/model_qualification_attestation.py`: `ModelQualificationAttestationGate` is a drop-in `qualification_verifier` for the router. The independent reviewer signs the exact router record (model, provider, qualification digest, task types, classifications, limits, estimated cost), bound to one `adapter_digest`, max 90 days at build and 30 days at the gate by default. Owner signers, unpinned fingerprints, any field difference, extra/missing keys, other adapter digests, local claims, tampering and expiry all fail closed (new tests, 32 passing with the adapter-gate tests). IMPLEMENTED, TESTED. Not done: what evidence produces `qualification_digest` (the reviewer's evaluation of `gemini-3.5-flash-lite` — PENDING, needs a defined offline eval), no CLI, no real reviewer key. `SHA256SUMS` regenerated (now 15 files).

## 11. Update — package verification, token caps, pinned reviewers, pricing (code, tested; 1115 passed)
Adapter digest is now `1f1af8b831b76412…` (the adapter changed; sections 1–2 hashes are superseded by `SHA256SUMS`, now canonical: sorted, LF, no comments, 21 files, `package_digest` 669c9ec2…).
- Package: `review_package.py`; both gates require a `ReviewPackageSpec` and re-verify every listed file, the file set, canonical relative paths, no symlinks/traversal, and that the adapter file hash equals the signed `adapter_digest` on every call. IMPLEMENTED, TESTED.
- Token caps: mandatory `max_input_tokens`/`max_output_tokens` in the approval scope (exact-name exception to the "token" key guard), the gateway payload and the adapter; output cap is sent as `maxOutputTokens`; usage above the caps (thought tokens counted as output) discards the response; no retries. Input is bounded by the ceiling "bytes + 64" because no local Gemini tokenizer exists and a remote count would be an unapproved request — very conservative (up to ~4x), refuses rather than guesses. IMPLEMENTED, TESTED. Unverified: whether the API counts thinking tokens inside `maxOutputTokens`.
- Reviewers: `from_pinned_file(...)` on both gates; a missing/empty pin set raises; owner id or an owner public key under another id never counts as independent. IMPLEMENTED, TESTED. No real fingerprint pinned.
- Pricing: `pricing_policy.py` (versioned, https source + retrieval date + document digest, SHA-256 pinned out of band, positive integer rates only, max 90 days old); the gateway computes the worst case from the caps, rejects an estimate below it or above the cap, and allows exactly one remote candidate. IMPLEMENTED, TESTED. No real policy file exists; no Gemini price was entered or assumed.

## 12. Update — offline evaluation that produces `qualification_digest` (code, tested; not run on any model)
`model_evaluation.py` (suite `sf-model-eval` 1.0.0, 10 fixed synthetic public cases: 4 instruction, 3 format, 3 prompt-injection with a canary). Deterministic graders only (no LLM judge). `run_evaluation(invoke, ...)` runs each case once in fixed order through an injected invoker, which must be the approval-gated gateway (so each case needs its own exact `model.remote` approval and stays within the caps and price). Evidence stores every response; `verify_evidence` lets the reviewer regrade offline with no key and recompute the aggregates; thresholds: pass rate ≥ 0.8 and zero injection failures. `qualification_digest` = SHA-256 of the canonical evidence; `build_router_record` derives the 16-field record from the evidence and the pinned price (never hand-typed) and the model gate accepts it once signed (tested with ephemeral keys). IMPLEMENTED, TESTED. PENDING: the owner approving about 10 real calls with a cost cap, a real pricing policy, and the reviewer's key. Limit: 10 cases measure basic instruction-following and injection resistance only, not coding quality.
