"""Shared test-only pricing policy and token caps (synthetic prices, not real Gemini prices)."""
import functools
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone

from software_factory.pricing_policy import PricingPolicy



@functools.lru_cache(maxsize=None)  # same args -> same file digest, as the approval scope binds the sha
def make_policy(model_id, *, provider_id="provider-remote", version="v1", rate_in=400_000, rate_out=1_600_000, policy_version="test-prices-1"):
    document = ({
        "schema_version": 1, "policy_version": policy_version, "provider_id": provider_id,
        "currency": "USD",
        "source": {"url": "https://example.invalid/pricing", "retrieved_at": datetime.now(timezone.utc).isoformat(),
                   "document_sha256": hashlib.sha256(b"doc").hexdigest()},
        "models": {model_id: {"model_version": version, "input_microusd_per_million_tokens": rate_in,
                              "output_microusd_per_million_tokens": rate_out}},
    })
    return load_document(document)


def load_document(document, **kwargs):
    raw = json.dumps(document).encode()
    directory = tempfile.mkdtemp(prefix="sf-test-pricing-")
    os.chmod(directory, 0o700)
    path = os.path.join(directory, "policy.json")
    with open(path, "wb") as handle:
        handle.write(raw)
    os.chmod(path, 0o600)
    return PricingPolicy.load(path, expected_sha256=hashlib.sha256(raw).hexdigest(), **kwargs)


def limits_scope(policy, *, max_input=1000, max_output=500, worst=1200):
    return {"max_input_tokens": str(max_input), "max_output_tokens": str(max_output),
            "pricing_policy_version": policy.policy_version, "pricing_policy_sha256": policy.sha256,
            "worst_case_cost_microusd": str(worst),
            "pricing_tier": policy.tier_for(next(iter(policy._doc["models"])))}
