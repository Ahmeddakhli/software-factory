import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from software_factory.pricing_policy import PricingPolicy, PricingPolicyError
from pricing_support import load_document


def P(document, _sha=None, **kw):
    return load_document(document, **kw)



def doc(**over):
    d = {"schema_version": 1, "policy_version": "p1", "provider_id": "google-gemini", "currency": "USD",
         "source": {"url": "https://example.invalid/p", "retrieved_at": datetime.now(timezone.utc).isoformat(),
                    "document_sha256": "a" * 64},
         "models": {"m": {"model_version": "v1", "input_microusd_per_million_tokens": 100_000,
                          "output_microusd_per_million_tokens": 400_000}}}
    d.update(over)
    return d


def worst(p, **over):
    kw = dict(provider_id="google-gemini", model_id="m", model_version="v1", policy_version="p1",
              max_input_tokens=1000, max_output_tokens=500)
    kw.update(over)
    return p.worst_case_microusd(**kw)


def test_worst_case_is_ceiling_of_token_caps_times_rates():
    assert worst(P(doc(), "b" * 64)) == 300  # 1000*0.1 + 500*0.4 micro-USD per token


@pytest.mark.parametrize("over", [{"model_id": "unknown"}, {"model_version": "v2"}, {"policy_version": "p0"},
                                  {"provider_id": "other"}, {"max_input_tokens": 0}])
def test_missing_or_mismatched_price_identity_is_rejected(over):
    with pytest.raises(PricingPolicyError):
        worst(P(doc(), "b" * 64), **over)


def test_zero_rates_free_assumption_and_stale_or_unsourced_policy_are_rejected():
    zero = doc(); zero["models"]["m"]["input_microusd_per_million_tokens"] = 0
    with pytest.raises(PricingPolicyError):
        P(zero, "b" * 64)
    old = doc(); old["source"]["retrieved_at"] = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
    with pytest.raises(PricingPolicyError):
        P(old, "b" * 64)
    nosrc = doc(); nosrc["source"]["url"] = "http://insecure"
    with pytest.raises(PricingPolicyError):
        P(nosrc, "b" * 64)
    with pytest.raises(PricingPolicyError):
        P(doc(models={}), "b" * 64)


def test_load_requires_the_pinned_digest_and_private_file(tmp_path):
    f = tmp_path / "p.json"; raw = json.dumps(doc()).encode(); f.write_bytes(raw); f.chmod(0o600)
    ok = PricingPolicy.load(f, expected_sha256=hashlib.sha256(raw).hexdigest())
    assert ok.policy_version == "p1"
    with pytest.raises(PricingPolicyError):
        PricingPolicy.load(f, expected_sha256="0" * 64)
    f.chmod(0o666)
    with pytest.raises(PricingPolicyError):
        PricingPolicy.load(f, expected_sha256=hashlib.sha256(raw).hexdigest())
    link = tmp_path / "l.json"; os.symlink(f, link)
    with pytest.raises(PricingPolicyError):
        PricingPolicy.load(link, expected_sha256=hashlib.sha256(raw).hexdigest())


def test_policy_cannot_be_constructed_without_the_pinned_loader_and_is_rechecked_per_lookup():
    with pytest.raises(PricingPolicyError, match="load"):
        PricingPolicy(doc(), "b" * 64)
    old = doc(); old["source"]["retrieved_at"] = (datetime.now(timezone.utc) - timedelta(days=89, hours=23)).isoformat()
    policy = P(old)
    assert worst(policy) > 0
    policy._retrieved = datetime.now(timezone.utc) - timedelta(days=200)  # time passes in a long-running process
    with pytest.raises(PricingPolicyError, match="stale"):
        worst(policy)


def free_entry(**over):
    e = {"tier": "free_declared", "model_version": "v1", "input_microusd_per_million_tokens": 0,
         "output_microusd_per_million_tokens": 0,
         "declaration": {"declared_by": "owner", "declared_at": "2026-12-05", "statement": "owner declares free tier"}}
    e.update(over)
    return e


def test_free_declared_needs_explicit_declaration_and_zero_rates():
    p = P(doc(models={"m": free_entry()}))
    assert p.tier_for("m") == "free_declared" and worst(p) == 0
    for bad in (free_entry(declaration=None), free_entry(input_microusd_per_million_tokens=1),
                free_entry(declaration={"declared_by": "owner"}), free_entry(tier="free")):
        with pytest.raises(PricingPolicyError):
            P(doc(models={"m": bad}))
    # zero rates without the declared tier are still refused
    with pytest.raises(PricingPolicyError):
        P(doc(models={"m": {"model_version": "v1", "input_microusd_per_million_tokens": 0,
                            "output_microusd_per_million_tokens": 0}}))
