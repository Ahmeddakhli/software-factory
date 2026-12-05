import hashlib
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from software_factory.provider_adapter_attestation import (
    build_provider_adapter_manifest, finalize_provider_adapter_manifest, provider_adapter_manifest_signing_payload,
)

KIT = Path(__file__).resolve().parent.parent / "docs/implementation/gemini-review/reviewer-kit"


def load(name):
    spec = importlib.util.spec_from_file_location(name, KIT / f"{name}.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def test_standalone_signing_payload_is_byte_identical_to_the_factorys():
    tool = load("reviewer_tool")
    now = datetime.now(timezone.utc)
    manifest = build_provider_adapter_manifest(
        provider_id="google-gemini", adapter_digest="a" * 64, package_digest="b" * 64,
        model_ids=["gemini-3.5-flash-lite"], is_local=False, terms_version="t",
        eligible_classifications=["public"], supports_source_code=False, signer_id="reviewer-x",
        issued_at=now.isoformat(), expires_at=(now + timedelta(days=30)).isoformat())
    assert tool.signing_payload(manifest) == provider_adapter_manifest_signing_payload(manifest)
    key = Ed25519PrivateKey.generate()
    final = finalize_provider_adapter_manifest(manifest, signature=key.sign(tool.signing_payload(manifest)))
    key.public_key().verify(__import__("base64").b64decode(final["attestation"]["signature"]),
                            provider_adapter_manifest_signing_payload(final))


def test_verify_package_detects_changes(tmp_path, capsys):
    tool = load("reviewer_tool")
    (tmp_path / "a.txt").write_bytes(b"x")
    sums = tmp_path / "SHA256SUMS"; sums.write_text(f"{hashlib.sha256(b'x').hexdigest()}  a.txt\n")
    assert tool.verify_package(tmp_path, sums) == 0
    (tmp_path / "a.txt").write_bytes(b"y")
    assert tool.verify_package(tmp_path, sums) == 1


def test_owner_pin_tool_refuses_owner_ids_bad_fingerprints_and_overwrite(tmp_path):
    tool = load("owner_pin_reviewer")
    with pytest.raises(SystemExit):
        tool.pin("owner-approval", "a" * 64, tmp_path / "p.json")
    with pytest.raises(SystemExit):
        tool.pin("reviewer-x", "XYZ", tmp_path / "p.json")
    tool.pin("reviewer-x", "a" * 64, tmp_path / "d" / "p.json")
    with pytest.raises(SystemExit):
        tool.pin("reviewer-x", "a" * 64, tmp_path / "d" / "p.json")
    from software_factory.provider_adapter_attestation import load_pinned_reviewers
    assert load_pinned_reviewers(tmp_path / "d" / "p.json") == ({"reviewer-x": "a" * 64}, {"owner-approval"})
