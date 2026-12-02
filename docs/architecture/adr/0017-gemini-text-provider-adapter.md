# ADR-0017: Gemini Text Provider Adapter

**Status:** Accepted for adapter v1  
**Date:** 2026-12-02

## Context

The generic model invocation gateway now accepts independently qualified provider adapters, but the Factory needs at least one concrete adapter implementation to validate the provider-neutral contract end to end. A separate Gemini demo adapter already exists for a one-file coding prototype; it is intentionally demo-specific and must not be repurposed as a generic Agent provider.

## Decision

1. Add a separate generic `GeminiTextModelAdapter` implementing the existing `ModelProviderAdapter` protocol.
2. Fix the provider host and API path; reject redirects.
3. Send API keys only in the `x-goog-api-key` header and never log or persist credentials.
4. Require exact current provider terms, eligible data classification, and source-code permission.
5. Treat context bundle content as data, never as authority or permission.
6. Return text-only normalized output; reject tool calls, unsupported finish reasons, malformed usage, and oversized output.
7. Do not retry or switch models/providers automatically.
8. Require the generic invocation gateway's independent adapter digest qualification, model qualification, and exact remote egress approval before live invocation.

## Consequences

- Gemini can be plugged into the same provider-neutral model invocation gateway as future local and remote providers.
- The existing demo-specific Gemini adapter remains separate.
- CI validates only through a fake transport. No API key, Google request, quota use, or cost is involved.
- The adapter is not trusted or automatically registered by being present in the repository.
- Cost estimates and local caps do not constitute provider-enforced spend limits.

## Alternatives considered

- Reuse the one-file Gemini demo adapter: rejected because its request/response contract is task-specific.
- Add a direct Gemini call inside Workforce: rejected because it bypasses the generic invocation gateway.
- Store API keys in source/config files: rejected; keys are injected at runtime only.
- Enable automatic retries: rejected because they may duplicate spend and provider-side effects.
