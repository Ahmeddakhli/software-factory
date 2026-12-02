# Qualified Model Invocation Gateway v1

The Factory now has a generic `invoke_resource_aware_model` entry point in `software_factory.model_invocation`.

## Invocation sequence

1. Validate every candidate's provider adapter descriptor against the candidate's exact provider descriptor.
2. Validate each provider adapter's SHA-256 code/artifact digest through an injected trusted adapter-qualification verifier. Only literal `True` accepts.
3. Run the existing Resource-Aware Inference selection and model qualification checks.
4. For remote providers, require and consume the existing exact per-attempt `model.remote` approval through Model Egress Broker.
5. Invoke exactly one selected provider adapter. No automatic retry, provider fallback, or model tool calls are permitted.
6. Normalize the response to bounded UTF-8 content, finish reason, and token usage; reject malformed, oversized, or tool-call responses.
7. Append an audit event containing provider/model identity, route, context digest, adapter digest, response digest, usage, and approval ID. Prompt and response contents are not persisted in the event.

## Provider adapter contract

Adapters implement the existing `ModelProviderAdapter.invoke(request)` protocol and return exactly:

```json
{
  "content": "bounded text",
  "finish_reason": "stop",
  "usage": {
    "input_tokens": 120,
    "output_tokens": 40
  }
}
```

The gateway passes only the exact Context Builder bundle and digest, selected model ID, task type, classification, source-code flag, timeout, and output limit. The adapter is responsible for enforcing the supplied timeout and provider-specific request limits. It must not perform retries or fallback.

## Safety and current limitation

- Model qualification and adapter qualification are separate injected trust checks.
- Remote egress is denied unless the existing one-time approval is consumed for the exact context/provider/terms/cost scope.
- The cost ceiling is a local preflight check, not a provider-enforced billing cap.
- Output is capped at 256 KiB by default; tool calls are rejected.
- Audit events contain digests and metadata only.
- CI uses fake adapters only. No live provider request, network call, or paid model usage is performed.
- No concrete production provider adapter is registered by this PR. Agent invocation therefore remains disabled until a separately reviewed provider adapter and trust binding are configured.
