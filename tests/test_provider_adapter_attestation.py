import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from software_factory.sandbox import attestation_signing_payload
from software_factory.provider_adapter_attestation import (
    ProviderAdapterAttestationGate,
    build_provider_adapter_manifest,
    finalize_provider_adapter_manifest,
    provider_adapter_manifest_signing_payload,
)


from package_support import make_package
from software_factory.review_package import ReviewPackageSpec

FILES = {"src/adapter.py": b"gemini-adapter-v1", "docs/notes.md": b"notes"}


def spec_for(base):
    return ReviewPackageSpec(root=(base / "pkg").resolve(), sums_path="SHA256SUMS",
                             required_paths=frozenset(FILES), adapter_path="src/adapter.py")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def make_signed_manifest(tmp_path, *, signer_id="independent-reviewer", expires_delta=timedelta(days=30)):
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    now = datetime.now(timezone.utc)
    _spec, package_digest = make_package(tmp_path / "pkg", FILES)
    manifest = {
        "schema_version": 1,
        "provider_id": "google-gemini",
        "adapter_digest": hashlib.sha256(b"gemini-adapter-v1").hexdigest(),
        "package_digest": package_digest,
        "model_ids": ["gemini-3.5-flash-lite"],
        "is_local": False,
        "terms_version": "terms-v1",
        "eligible_classifications": ["internal"],
        "supports_source_code": True,
        "issued_at": now.isoformat(),
        "expires_at": (now + expires_delta).isoformat(),
        "attestation": {
            "status": "approved",
            "signer_id": signer_id,
            "algorithm": "Ed25519",
            "signature": "",
            "signature_digest": "",
        },
    }
    signature = private_key.sign(attestation_signing_payload(manifest))
    manifest["attestation"]["signature"] = base64.b64encode(signature).decode()
    manifest["attestation"]["signature_digest"] = hashlib.sha256(signature).hexdigest()
    manifest["report_digest"] = hashlib.sha256(canonical(manifest)).hexdigest()

    trust_store = tmp_path / "trust-store.json"
    trust_store.write_text(json.dumps({
        "schema_version": 1,
        "trusted_signers": {
            signer_id: {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(public_key).decode(),
            }
        },
    }), encoding="utf-8")
    trust_store.chmod(0o600)
    manifest_path = tmp_path / "provider-adapter.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_path.chmod(0o600)
    return manifest_path, trust_store, hashlib.sha256(public_key).hexdigest(), manifest


def claim(**overrides):
    values = {
        "provider_id": "google-gemini",
        "model_id": "gemini-3.5-flash-lite",
        "adapter_digest": hashlib.sha256(b"gemini-adapter-v1").hexdigest(),
        "is_local": False,
        "terms_version": "terms-v1",
        "eligible_classifications": ["internal"],
        "supports_source_code": True,
    }
    values.update(overrides)
    return values


def gate(manifest_path, trust_store, fingerprint, *, signer_id="independent-reviewer"):
    return ProviderAdapterAttestationGate(
        manifest_path=manifest_path,
        trust_store_path=trust_store,
        independent_signers={signer_id: fingerprint},
        owner_signer_ids={"owner-approval-key"},
        package=spec_for(manifest_path.parent),
    )


def test_independently_signed_provider_adapter_manifest_is_accepted(tmp_path):
    manifest_path, trust_store, fingerprint, _manifest = make_signed_manifest(tmp_path)

    verifier = gate(manifest_path, trust_store, fingerprint)

    assert verifier(claim()) is True


def test_provider_adapter_claim_must_match_exact_digest_and_model(tmp_path):
    manifest_path, trust_store, fingerprint, _manifest = make_signed_manifest(tmp_path)
    verifier = gate(manifest_path, trust_store, fingerprint)

    assert verifier(claim(adapter_digest="f" * 64)) is False
    assert verifier(claim(model_id="gemini-other")) is False
    assert verifier(claim(provider_id="another-provider")) is False


def test_owner_key_cannot_qualify_provider_adapter(tmp_path):
    manifest_path, trust_store, fingerprint, _manifest = make_signed_manifest(
        tmp_path, signer_id="owner-approval-key",
    )
    verifier = ProviderAdapterAttestationGate(
        manifest_path=manifest_path,
        trust_store_path=trust_store,
        independent_signers={"independent-reviewer": "a" * 64},
        owner_signer_ids={"owner-approval-key"},
        package=spec_for(manifest_path.parent),
    )

    assert verifier(claim()) is False


def test_expired_provider_adapter_attestation_is_rejected(tmp_path):
    manifest_path, trust_store, fingerprint, _manifest = make_signed_manifest(
        tmp_path, expires_delta=timedelta(days=-1),
    )
    verifier = gate(manifest_path, trust_store, fingerprint)

    assert verifier(claim()) is False


def test_tampered_manifest_digest_is_rejected(tmp_path):
    manifest_path, trust_store, fingerprint, manifest = make_signed_manifest(tmp_path)
    manifest["supports_source_code"] = False
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_path.chmod(0o600)
    verifier = gate(manifest_path, trust_store, fingerprint)

    assert verifier(claim()) is False


def test_trust_store_key_fingerprint_must_match_out_of_band_pin(tmp_path):
    manifest_path, trust_store, _fingerprint, _manifest = make_signed_manifest(tmp_path)
    verifier = gate(manifest_path, trust_store, "f" * 64)

    assert verifier(claim()) is False


def test_duplicate_manifest_keys_are_rejected(tmp_path):
    manifest_path, trust_store, fingerprint, _manifest = make_signed_manifest(tmp_path)
    manifest_path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
    manifest_path.chmod(0o600)
    verifier = gate(manifest_path, trust_store, fingerprint)

    assert verifier(claim()) is False


def test_manifest_symlink_is_rejected(tmp_path):
    manifest_path, trust_store, fingerprint, _manifest = make_signed_manifest(tmp_path)
    target = tmp_path / "target.json"
    target.write_bytes(manifest_path.read_bytes())
    target.chmod(0o600)
    manifest_path.unlink()
    manifest_path.symlink_to(target)
    verifier = gate(manifest_path, trust_store, fingerprint)

    assert verifier(claim()) is False


def test_missing_or_extra_claim_fields_fail_closed(tmp_path):
    manifest_path, trust_store, fingerprint, _manifest = make_signed_manifest(tmp_path)
    verifier = gate(manifest_path, trust_store, fingerprint)

    assert verifier({}) is False
    extra = claim(extra_field="not-allowed")
    assert verifier(extra) is False


def test_invalid_ed25519_signature_is_rejected_even_with_recomputed_manifest_digest(tmp_path):
    manifest_path, trust_store, fingerprint, manifest = make_signed_manifest(tmp_path)
    manifest["attestation"]["signature"] = base64.b64encode(b"x" * 64).decode()
    manifest["attestation"]["signature_digest"] = hashlib.sha256(b"x" * 64).hexdigest()
    unsigned = dict(manifest)
    unsigned.pop("report_digest")
    manifest["report_digest"] = hashlib.sha256(canonical(unsigned)).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_path.chmod(0o600)
    verifier = gate(manifest_path, trust_store, fingerprint)

    assert verifier(claim()) is False



def test_manifest_builder_and_external_signature_finalize_into_accepted_manifest(tmp_path):
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    now = datetime.now(timezone.utc)
    _spec, package_digest = make_package(tmp_path / "pkg", FILES)
    manifest = build_provider_adapter_manifest(
        provider_id="google-gemini",
        adapter_digest=hashlib.sha256(b"gemini-adapter-v1").hexdigest(),
        package_digest=package_digest,
        model_ids=["gemini-3.5-flash-lite"],
        is_local=False,
        terms_version="terms-v1",
        eligible_classifications=["internal"],
        supports_source_code=True,
        signer_id="independent-reviewer",
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(days=30)).isoformat(),
    )
    signature = private_key.sign(provider_adapter_manifest_signing_payload(manifest))
    finalized = finalize_provider_adapter_manifest(manifest, signature=signature)

    manifest_path = tmp_path / "provider-adapter.json"
    manifest_path.write_text(json.dumps(finalized), encoding="utf-8")
    manifest_path.chmod(0o600)
    trust_store = tmp_path / "trust-store.json"
    trust_store.write_text(json.dumps({
        "schema_version": 1,
        "trusted_signers": {
            "independent-reviewer": {
                "algorithm": "Ed25519",
                "public_key": base64.b64encode(public_key).decode(),
            }
        },
    }), encoding="utf-8")
    trust_store.chmod(0o600)

    verifier = gate(
        manifest_path,
        trust_store,
        hashlib.sha256(public_key).hexdigest(),
    )
    assert verifier(claim(adapter_digest=finalized["adapter_digest"])) is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"adapter_digest": "not-a-digest"},
        {"model_ids": []},
        {"is_local": "false"},
        {"terms_version": None},
        {"eligible_classifications": ["internal", "internal"]},
        {"signer_id": "../owner"},
    ],
)
def test_manifest_builder_rejects_invalid_qualification_metadata(overrides):
    values = {
        "provider_id": "google-gemini",
        "adapter_digest": hashlib.sha256(b"adapter-source").hexdigest(),
        "package_digest": hashlib.sha256(b"review-package").hexdigest(),
        "model_ids": ["gemini-3.5-flash-lite"],
        "is_local": False,
        "terms_version": "terms-v1",
        "eligible_classifications": ["internal"],
        "supports_source_code": True,
        "signer_id": "independent-reviewer",
        "issued_at": datetime.now(timezone.utc).isoformat(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
    }
    values.update(overrides)
    with pytest.raises(ValueError):
        build_provider_adapter_manifest(**values)


def test_builder_requires_package_digest_and_gate_defaults_to_30_days(tmp_path):
    with pytest.raises(ValueError):
        build_provider_adapter_manifest(
            provider_id="google-gemini", adapter_digest="a" * 64, package_digest="zz",
            model_ids=["gemini-3.5-flash-lite"], is_local=False, terms_version="t",
            eligible_classifications=["public"], supports_source_code=False,
            signer_id="r", issued_at="2026-01-01T00:00:00+00:00", expires_at="2026-02-01T00:00:00+00:00",
        )
    import inspect
    from software_factory.provider_adapter_attestation import ProviderAdapterAttestationGate
    default = inspect.signature(ProviderAdapterAttestationGate.__init__).parameters["maximum_manifest_age_days"].default
    assert default == 30


def test_pinned_reviewer_loader_validates_file(tmp_path):
    from software_factory.provider_adapter_attestation import (
        ProviderAdapterQualificationError, load_pinned_reviewers,
    )
    d = tmp_path / "pins"; d.mkdir(mode=0o700)
    good = d / "pins.json"
    good.write_text(json.dumps({"schema_version": 1, "independent_signers": {"rev": "b" * 64},
                                "owner_signer_ids": ["owner-approval"]}))
    good.chmod(0o600)
    assert load_pinned_reviewers(good) == ({"rev": "b" * 64}, {"owner-approval"})
    good.chmod(0o666)
    with pytest.raises(ProviderAdapterQualificationError):
        load_pinned_reviewers(good)
    good.chmod(0o600)
    good.write_text(json.dumps({"schema_version": 1, "independent_signers": {}, "owner_signer_ids": [], "x": 1}))
    with pytest.raises(ProviderAdapterQualificationError):
        load_pinned_reviewers(good)
    link = d / "link.json"; link.symlink_to(good)
    with pytest.raises(ProviderAdapterQualificationError):
        load_pinned_reviewers(link)


def test_owner_self_review_is_explicit_opt_in_and_labelled(tmp_path):
    from package_support import make_package
    spec, _ = make_package(tmp_path / "pkg", {"a.py": b"x"}, adapter_path="a.py")
    kw = dict(manifest_path=tmp_path / "m.json", trust_store_path=tmp_path / "t.json", package=spec)
    with pytest.raises(ValueError):
        ProviderAdapterAttestationGate(independent_signers={}, owner_signer_ids={"owner"}, **kw)
    gate = ProviderAdapterAttestationGate(independent_signers={}, owner_signer_ids={"owner"},
                                          allow_owner_self_review=True, **kw)
    assert gate.assurance == "owner-self-attested"
    default = ProviderAdapterAttestationGate(independent_signers={"r": "a" * 64}, owner_signer_ids={"owner"}, **kw)
    assert default.assurance == "independent-review"
