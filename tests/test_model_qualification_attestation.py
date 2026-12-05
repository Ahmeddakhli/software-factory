import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from software_factory.model_qualification_attestation import (
    ModelQualificationAttestationGate,
    build_model_qualification_manifest,
    finalize_model_qualification_manifest,
    model_qualification_signing_payload,
)

from package_support import make_package
from software_factory.review_package import ReviewPackageSpec

FILES = {"src/adapter.py": b"adapter", "docs/notes.md": b"notes"}
ADAPTER = hashlib.sha256(b"adapter").hexdigest()


def spec_for(base):
    return ReviewPackageSpec(root=(base / "pkg").resolve(), sums_path="SHA256SUMS",
                             required_paths=frozenset(FILES), adapter_path="src/adapter.py")


def record(**over):
    values = {
        "model_id": "gemini-3.5-flash-lite", "provider_id": "google-gemini", "is_local": False,
        "qualification_digest": hashlib.sha256(b"eval-evidence").hexdigest(), "host_fingerprint": None,
        "supported_task_types": ("analysis",), "quality_score": 0.7, "max_context_tokens": 32000,
        "min_cpu_cores": 0, "min_ram_mb": 0, "min_vram_mb": 0, "required_accelerator": None,
        "estimated_latency_ms": 3000, "eligible_classifications": ("public",),
        "supports_source_code": False, "estimated_cost_microusd": 100,
    }
    values.update(over)
    return values


def setup(tmp_path, *, signer="independent-reviewer", days=30, adapter=ADAPTER, claim=None, tamper=None):
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    now = datetime.now(timezone.utc)
    _spec, package_digest = make_package(tmp_path / "pkg", FILES)
    manifest = build_model_qualification_manifest(
        adapter_digest=adapter, package_digest=package_digest, model_version="v1", claim=claim or record(), signer_id=signer,
        issued_at=now.isoformat(), expires_at=(now + timedelta(days=days)).isoformat(),
    ) if days <= 90 else None
    signature = key.sign(model_qualification_signing_payload(manifest))
    final = finalize_model_qualification_manifest(manifest, signature=signature)
    if tamper:
        tamper(final)
    path = tmp_path / "model.json"
    path.write_text(json.dumps(final)); path.chmod(0o600)
    trust = tmp_path / "trust.json"
    trust.write_text(json.dumps({"schema_version": 1, "trusted_signers": {
        signer: {"algorithm": "Ed25519", "public_key": base64.b64encode(pub).decode()}}}))
    trust.chmod(0o600)
    return path, trust, hashlib.sha256(pub).hexdigest()


def gate(path, trust, fp, *, signer="independent-reviewer", adapter=ADAPTER):
    return ModelQualificationAttestationGate(
        adapter_digest=adapter, model_version="v1", manifest_path=path, trust_store_path=trust,
        independent_signers={signer: fp}, owner_signer_ids={"owner-approval"}, package=spec_for(path.parent),
    )


def test_exact_independently_signed_record_is_accepted(tmp_path):
    assert gate(*setup(tmp_path))(record()) is True


@pytest.mark.parametrize("over", [
    {"model_id": "gemini-other"}, {"estimated_cost_microusd": 101}, {"quality_score": 0.9},
    {"eligible_classifications": ("public", "internal")}, {"supports_source_code": True},
    {"qualification_digest": "f" * 64}, {"max_context_tokens": 64000},
])
def test_any_field_difference_is_rejected(tmp_path, over):
    assert gate(*setup(tmp_path))(record(**over)) is False


def test_missing_or_extra_record_keys_rejected(tmp_path):
    g = gate(*setup(tmp_path))
    r = record(); r.pop("quality_score")
    assert g(r) is False
    assert g({**record(), "extra": 1}) is False


def test_owner_signer_and_wrong_fingerprint_are_rejected(tmp_path):
    path, trust, fp = setup(tmp_path, signer="owner-approval")
    assert ModelQualificationAttestationGate(
        adapter_digest=ADAPTER, model_version="v1", manifest_path=path, trust_store_path=trust,
        independent_signers={"independent-reviewer": fp}, owner_signer_ids={"owner-approval"},
        package=spec_for(path.parent))(record()) is False
    path, trust, fp = setup(tmp_path / ".." / tmp_path.name)
    assert gate(path, trust, "0" * 64)(record()) is False


def test_other_adapter_digest_is_rejected(tmp_path):
    path, trust, fp = setup(tmp_path)
    assert gate(path, trust, fp, adapter=hashlib.sha256(b"other").hexdigest())(record()) is False


def test_tampered_manifest_and_long_validity_are_rejected(tmp_path):
    def tamper(m):
        m["claim"]["estimated_cost_microusd"] = 1
    path, trust, fp = setup(tmp_path, tamper=tamper)
    assert gate(path, trust, fp)(record(estimated_cost_microusd=1)) is False
    with pytest.raises(ValueError):
        setup(tmp_path, days=91)
    path, trust, fp = setup(tmp_path, days=60)  # builder allows 90, gate default is 30
    assert gate(path, trust, fp)(record()) is False


def test_local_claims_and_garbage_input_fail_closed(tmp_path):
    g = gate(*setup(tmp_path))
    assert g(record(is_local=True, host_fingerprint="a" * 64)) is False
    assert g("not a dict") is False
