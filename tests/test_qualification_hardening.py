import base64
import hashlib
import json
import os

import pytest

from package_support import sha, sums_text
from software_factory.provider_adapter_attestation import (
    ProviderAdapterAttestationGate, ProviderAdapterQualificationError,
)
from test_provider_adapter_attestation import FILES, claim, gate, make_signed_manifest, spec_for


def fresh(tmp_path):
    path, trust, fp, _ = make_signed_manifest(tmp_path)
    return path, trust, fp, gate(path, trust, fp), tmp_path / "pkg"


def test_baseline_accepts(tmp_path):
    assert fresh(tmp_path)[3](claim()) is True


@pytest.mark.parametrize("action", ["modify", "delete", "extra", "symlink", "sums_swapped"])
def test_package_changes_after_signing_fail_closed(tmp_path, action):
    path, trust, fp, verifier, pkg = fresh(tmp_path)
    if action == "modify":
        (pkg / "docs/notes.md").write_bytes(b"changed")
    elif action == "delete":
        (pkg / "docs/notes.md").unlink()
    elif action == "extra":
        (pkg / "src/new.py").write_bytes(b"x")
        files = {**FILES, "src/new.py": b"x"}
        (pkg / "SHA256SUMS").write_text(sums_text(files))
    elif action == "symlink":
        outside = tmp_path / "o"; outside.write_bytes(b"gemini-adapter-v1")
        (pkg / "src/adapter.py").unlink(); os.symlink(outside, pkg / "src/adapter.py")
    else:
        (pkg / "SHA256SUMS").write_text(sums_text({**FILES, "docs/notes.md": b"other"}))
    assert verifier(claim()) is False


def test_gate_requires_a_package_spec(tmp_path):
    path, trust, fp, _, _ = fresh(tmp_path)
    with pytest.raises(TypeError):
        ProviderAdapterAttestationGate(manifest_path=path, trust_store_path=trust,
                                       independent_signers={"independent-reviewer": fp},
                                       owner_signer_ids={"owner"})
    with pytest.raises(ValueError):
        ProviderAdapterAttestationGate(manifest_path=path, trust_store_path=trust,
                                       independent_signers={"independent-reviewer": fp},
                                       owner_signer_ids={"owner"}, package=None)


def write_pins(tmp_path, signers, owners):
    d = tmp_path / "pins"; d.mkdir(mode=0o700, exist_ok=True)
    f = d / "pins.json"
    f.write_text(json.dumps({"schema_version": 1, "independent_signers": signers, "owner_signer_ids": owners}))
    f.chmod(0o600)
    return f


def test_gate_from_pinned_file_accepts_the_pinned_reviewer_only(tmp_path):
    path, trust, fp, _, _ = fresh(tmp_path)
    pins = write_pins(tmp_path, {"independent-reviewer": fp}, ["owner-approval-key"])
    g = ProviderAdapterAttestationGate.from_pinned_file(
        pins, manifest_path=path, trust_store_path=trust, package=spec_for(tmp_path))
    assert g(claim()) is True
    wrong = write_pins(tmp_path, {"independent-reviewer": "0" * 64}, ["owner-approval-key"])
    g2 = ProviderAdapterAttestationGate.from_pinned_file(
        wrong, manifest_path=path, trust_store_path=trust, package=spec_for(tmp_path))
    assert g2(claim()) is False


def test_missing_or_empty_pins_refuse_to_build_a_gate(tmp_path):
    path, trust, fp, _, _ = fresh(tmp_path)
    for pins in (tmp_path / "absent.json", write_pins(tmp_path, {}, ["owner"])):
        with pytest.raises((ProviderAdapterQualificationError, ValueError)):
            ProviderAdapterAttestationGate.from_pinned_file(
                pins, manifest_path=path, trust_store_path=trust, package=spec_for(tmp_path))


def test_reviewer_cannot_be_an_owner_id_or_an_owner_key_under_another_name(tmp_path):
    path, trust, fp, _, _ = fresh(tmp_path)
    with pytest.raises(ValueError):  # same id on both lists
        ProviderAdapterAttestationGate.from_pinned_file(
            write_pins(tmp_path, {"independent-reviewer": fp}, ["independent-reviewer"]),
            manifest_path=path, trust_store_path=trust, package=spec_for(tmp_path))
    # the owner's key registered under a second id: the same public key must not count as independent
    store = json.loads(trust.read_text())
    store["trusted_signers"]["owner-approval-key"] = dict(store["trusted_signers"]["independent-reviewer"])
    trust.write_text(json.dumps(store))
    g = ProviderAdapterAttestationGate.from_pinned_file(
        write_pins(tmp_path, {"independent-reviewer": fp}, ["owner-approval-key"]),
        manifest_path=path, trust_store_path=trust, package=spec_for(tmp_path))
    assert g(claim()) is False


def test_file_permissions_alone_are_not_independence(tmp_path):
    # a private, correctly-owned pins file whose reviewer is the owner's own key is still rejected above;
    # here: a pins file naming a reviewer absent from the trust store never qualifies.
    path, trust, fp, _, _ = fresh(tmp_path)
    g = ProviderAdapterAttestationGate.from_pinned_file(
        write_pins(tmp_path, {"someone-else": fp}, ["owner-approval-key"]),
        manifest_path=path, trust_store_path=trust, package=spec_for(tmp_path))
    assert g(claim()) is False


def test_reviewer_key_registered_under_any_other_trust_store_id_is_not_independent(tmp_path):
    path, trust, fp, _, _ = fresh(tmp_path)
    store = json.loads(trust.read_text())
    store["trusted_signers"]["some-unlisted-id"] = dict(store["trusted_signers"]["independent-reviewer"])
    trust.write_text(json.dumps(store))
    # pins file deliberately omits every owner id besides a dummy: independence must not depend on it
    g = ProviderAdapterAttestationGate.from_pinned_file(
        write_pins(tmp_path, {"independent-reviewer": fp}, ["dummy-owner"]),
        manifest_path=path, trust_store_path=trust, package=spec_for(tmp_path))
    assert g(claim()) is False
