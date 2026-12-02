import json

import pytest

from software_factory.models import ModelProviderDescriptor
from software_factory.gemini_provider import (
    GeminiDeveloperApiAdapter,
    GeminiProviderError,
)


def descriptor(**overrides):
    values = {
        "provider_id": "google-gemini",
        "is_local": False,
        "available": True,
        "terms_version": "google-api-terms-v1",
        "accepted_terms_version": "google-api-terms-v1",
        "eligible_classifications": ("public", "internal"),
        "supports_source_code": True,
    }
    values.update(overrides)
    return ModelProviderDescriptor(**values)


def authorization(**overrides):
    values = {
        "authorized": True,
        "approval_id": "approval-123",
        "provider_id": "google-gemini",
        "context_digest": "a" * 64,
        "terms_version": "google-api-terms-v1",
        "cost_cap_microusd": 5000,
        "approval_status": "Consumed",
        "network_request_performed": False,
        "model_invoked": False,
    }
    values.update(overrides)
    return values


def request(**overrides):
    values = {
        "authorization": authorization(),
        "context_digest": "a" * 64,
        "task": "Trim surrounding whitespace from greet(name).",
        "source": 'def greet(name: str) -> str:\n    return f"Hello, {name}!"\n',
    }
    values.update(overrides)
    return values


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        assert limit > len(self.payload)
        return self.payload


def response_payload(content="def greet(name: str) -> str:\n    return f\"Hello, {name.strip()}!\"\n"):
    return json.dumps({
        "candidates": [{
            "content": {"parts": [{"text": json.dumps({"content": content})}]}
        }],
        "usageMetadata": {
            "promptTokenCount": 100,
            "candidatesTokenCount": 20,
            "totalTokenCount": 120,
        },
    }).encode("utf-8")


def test_adapter_requires_consumed_exact_egress_authorization_before_network():
    calls = []
    adapter = GeminiDeveloperApiAdapter(
        descriptor(),
        api_key="test-secret",
        opener=lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    invalid = request(authorization=authorization(approval_status="Approved"))

    with pytest.raises(GeminiProviderError, match="authorization"):
        adapter.invoke(invalid)

    assert calls == []


def test_adapter_rejects_wrong_provider_or_context_before_network():
    calls = []
    adapter = GeminiDeveloperApiAdapter(
        descriptor(),
        api_key="test-secret",
        opener=lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    with pytest.raises(GeminiProviderError, match="authorization"):
        adapter.invoke(request(authorization=authorization(provider_id="other")))
    with pytest.raises(GeminiProviderError, match="authorization"):
        adapter.invoke(request(authorization=authorization(context_digest="b" * 64)))

    assert calls == []


def test_adapter_invokes_once_after_authorization_and_returns_bounded_evidence():
    calls = []
    def opener(http_request, timeout):
        calls.append((http_request, timeout))
        return FakeResponse(response_payload())

    adapter = GeminiDeveloperApiAdapter(
        descriptor(),
        api_key="test-secret",
        opener=opener,
    )
    result = adapter.invoke(request())

    assert len(calls) == 1
    assert calls[0][1] == 60
    assert calls[0][0].get_header("X-goog-api-key") == "test-secret"
    assert result["content"].startswith("def greet")
    assert result["approval_id"] == "approval-123"
    assert result["context_digest"] == "a" * 64
    assert result["usage"]["totalTokenCount"] == 120
    assert result["network_request_performed"] is True
    assert result["model_invoked"] is True


def test_missing_api_key_fails_without_network(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    calls = []
    adapter = GeminiDeveloperApiAdapter(
        descriptor(),
        opener=lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    with pytest.raises(GeminiProviderError, match="not configured"):
        adapter.invoke(request())

    assert calls == []


@pytest.mark.parametrize(
    "payload",
    [
        b"not-json",
        json.dumps({"candidates": []}).encode(),
        json.dumps({"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}).encode(),
        json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps({"content": ""})}]}}]}).encode(),
    ],
)
def test_invalid_or_empty_provider_response_is_rejected(payload):
    adapter = GeminiDeveloperApiAdapter(
        descriptor(),
        api_key="test-secret",
        opener=lambda *args, **kwargs: FakeResponse(payload),
    )

    with pytest.raises(GeminiProviderError):
        adapter.invoke(request())


def test_output_size_limit_is_enforced():
    oversized = "x" * (64 * 1024 + 1)
    adapter = GeminiDeveloperApiAdapter(
        descriptor(),
        api_key="test-secret",
        opener=lambda *args, **kwargs: FakeResponse(response_payload(oversized)),
    )

    with pytest.raises(GeminiProviderError, match="size limit"):
        adapter.invoke(request())


def test_descriptor_must_be_google_gemini_remote_provider():
    with pytest.raises(ValueError, match="provider_id"):
        GeminiDeveloperApiAdapter(descriptor(provider_id="other"))
    with pytest.raises(ValueError, match="remote"):
        GeminiDeveloperApiAdapter(ModelProviderDescriptor(
            provider_id="google-gemini",
            is_local=True,
            available=True,
        ))
