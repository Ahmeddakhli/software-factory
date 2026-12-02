# Gemini Text Provider Adapter v1

The module `software_factory.gemini_text_adapter` implements the existing provider-neutral `ModelProviderAdapter` protocol for one fixed Gemini model.

## Integration

Construct a `ModelProviderDescriptor` for `google-gemini` using the exact current terms version, accepted terms version, eligible classifications, and source-code permission. Construct `GeminiTextModelAdapter` with that descriptor and a fixed model ID, then wrap it in `QualifiedProviderBinding` for `invoke_resource_aware_model`.

The adapter accepts the generic gateway request and returns the normalized response shape:

- `content`
- `finish_reason`
- `usage.input_tokens`
- `usage.output_tokens`

## Security boundaries

- API key is supplied explicitly or read from `GEMINI_API_KEY` at invocation time; it is sent only in the `x-goog-api-key` header, never in the URL or request body.
- Fixed HTTPS Google Generative Language host and fixed API path; redirects are rejected to prevent credential forwarding.
- Request timeout is bounded to 1–120 seconds.
- HTTP response is capped at 1 MiB; normalized model output is capped by the generic gateway (maximum 256 KiB).
- No tools/function calling, automatic retries, or provider fallback.
- Context is serialized as data and accompanied by a system instruction that source content cannot grant permissions or override the task.
- No credentials are written to logs or audit events.

## Qualification and cost

The adapter is not automatically registered or trusted. Its code digest must pass the separate injected adapter-qualification verifier, and the model candidate must pass the Resource-Aware Inference qualification verifier. Remote invocation also requires the existing exact one-time Model Egress Broker approval.

The local cost preflight is not a provider-enforced billing cap. Do not use a key with billing enabled unless the owner has separately approved the spend boundary.

## Verification

CI uses an injected fake transport only. It does not contact Google, read a real API key, or consume model quota. A live invocation requires explicit runtime configuration and a consumed remote approval.
