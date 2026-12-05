import pytest

from software_factory import gemini_provider
from software_factory.gemini_provider import GeminiDeveloperApiAdapter, GeminiProviderError
from software_factory.models import ModelProviderDescriptor


def descriptor():
    return ModelProviderDescriptor(
        provider_id="google-gemini", is_local=False, available=True, terms_version="t",
        accepted_terms_version="t", eligible_classifications=("public",), supports_source_code=False)


def test_legacy_provider_can_no_longer_be_constructed_so_a_forged_authorization_cannot_reach_the_network():
    opened = []
    with pytest.raises(GeminiProviderError, match="disabled"):
        GeminiDeveloperApiAdapter(descriptor(), api_key="test-key", opener=lambda *a, **k: opened.append(a))
    assert opened == []


def test_legacy_provider_is_not_importable_by_the_gateway_path():
    import inspect
    from software_factory import model_invocation, workforce_agent_invocation
    for module in (model_invocation, workforce_agent_invocation):
        assert "gemini_provider" not in inspect.getsource(module)
    assert hasattr(gemini_provider, "GeminiDeveloperApiAdapter")
