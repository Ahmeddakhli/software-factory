# Resource-Aware Inference Layer

The Resource-Aware Inference Layer is a provider-neutral selection layer between the Coordinator and model adapters. It is separate from the Model Egress Broker: this module decides which qualified candidate fits the task and current host; the broker continues to authorize any remote data egress.

## Selection inputs

- A host resource snapshot: stable host fingerprint, CPU cores, available RAM/VRAM, and accelerator.
- Task requirements: task type, minimum quality, context tokens, data classification, source-code flag, latency budget, and cost cap.
- Model candidates: provider descriptor, task capabilities, quality score, context window, minimum resource requirements, accelerator requirement, latency/cost estimates, privacy eligibility, and qualification digest.

Local model qualifications are bound to the host fingerprint on which they were measured. A local qualification from another host is rejected.

## Trust requirement

Every candidate must pass an injected `qualification_verifier` callback that checks its qualification digest against a trusted registry or attestation source. If the verifier is missing, errors, or does not return literal `True`, the candidate is rejected. The Factory does not trust a JSON boolean such as `qualified: true`.

A production qualification registry and signature-verification trust root are not yet implemented. Therefore this module is currently an API and deterministic selection engine for tests/integration; it does not make any model automatically eligible in production.

## Selection policy

1. Filter candidates by qualification, provider availability, task type, quality threshold, context window, CPU/RAM/VRAM, accelerator, latency, privacy classification, source-code eligibility, and cost cap.
2. Prefer any eligible local candidate over all remote candidates.
3. Rank eligible candidates deterministically by quality (descending), estimated latency (ascending), RAM/VRAM requirement (ascending), then model ID.
4. If no local candidate fits, a remote candidate remains denied unless the caller supplies the exact context bundle, Model Egress Broker, database, and one-time approval ID.
5. The remote broker rechecks provider terms, data eligibility, source-code permission, context digest, cost cap, and exact approval scope.

## Current boundaries

- No model provider is invoked.
- No network request is performed by this module.
- Remote approval consumption authorizes only a future provider call; it does not make that call.
- No automatic remote fallback occurs.
- No automatic model download, installation, or qualification is performed.
- No vector database or external retrieval is required.

## CLI status

`sf model status` now includes the Resource-Aware Inference Layer status. Candidate selection is exposed as a Python API until a trusted qualification registry and provider invocation adapter are implemented.
