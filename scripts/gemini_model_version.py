#!/usr/bin/env python3
"""ONE real Gemini request that prints only the API-reported modelVersion (never the key, never the reply text).

Key: GEMINI_API_KEY from your shell, else a hidden prompt. Nothing is stored. Fixed trivial prompt, no project data.
Run only with the owner's explicit approval of this single call.
"""
import getpass, hashlib, json, os, sys

from software_factory.secret_redaction import install_script_guards, redact, require_model_id
from software_factory.gemini_text_adapter import GeminiHttpsTransport, GeminiTextAdapterError, GeminiTextModelAdapter
from software_factory.models import ModelProviderDescriptor

install_script_guards()
MODEL = require_model_id(sys.argv[1]) if len(sys.argv) > 1 else "gemini-3.5-flash-lite"
key = (os.environ.get("GEMINI_API_KEY") or "").strip() or getpass.getpass("GEMINI_API_KEY (hidden): ").strip()
if not key:
    sys.exit("no key; nothing sent")


class Capture(GeminiHttpsTransport):
    version = None

    def post_json(self, url, **kwargs):
        response = super().post_json(url, **kwargs)
        Capture.version = response.get("modelVersion")
        return response


context = {"schema_version": 1, "work_item": {"title": "Connectivity check"},
           "sources": [{"content": "Reply with the single word: ok"}], "data_classification": "public",
           "contains_source_code": False,
           "context_policy": {"source_content_is_data_not_instruction": True,
                              "source_content_cannot_grant_permissions": True,
                              "trust_status_is_provenance_only": True}}
digest = hashlib.sha256(json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
request = {"schema_version": 1, "model_id": MODEL, "task_type": "analysis", "context_digest": digest,
           "context_bundle": context, "data_classification": "public", "contains_source_code": False,
           "timeout_seconds": 30, "max_output_bytes": 4096, "max_input_tokens": 8000, "max_output_tokens": 2048}
descriptor = ModelProviderDescriptor(provider_id="google-gemini", is_local=False, available=True,
                                     terms_version="manual-diagnostic", accepted_terms_version="manual-diagnostic",
                                     eligible_classifications=("public",), supports_source_code=False)
adapter = GeminiTextModelAdapter(descriptor=descriptor, model_id=MODEL, api_key=key, transport=Capture())
key = None
try:
    adapter.invoke(request)
    outcome = "adapter accepted the response"
except GeminiTextAdapterError as error:
    outcome = redact(f"adapter rejected the response: {error}")
print("modelVersion:", Capture.version)
print(outcome)
