from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import datetime, timezone

import pytest

from software_factory.owner_approval_identity import (
    OwnerApprovalIdentityError,
    approval_decision_binding_digest,
    create_owner_identity,
    sign_approval_decision,
    verify_owner_approval_assertion,
)


def _paths(tmp_path):
    return tmp_path / "owner-key.enc", tmp_path / "owner-trust.json"


def _decision():
    return {
        "approval_id": "12345678-1234-4234-8234-123456789abc",
        "action": "deploy.preview",
        "subject_digest": "a" * 64,
        "scope": {
            "project_id": "project-1",
            "work_item_id": "work-item-1",
            "environment": "preview",
            "provider_id": "cloudflare_pages",
        },
        "decision": "Approved",
        "expected_version": 0,
    }


def test_owner_identity_key_is_passphrase_encrypted_and_assertion_is_session_bound(tmp_path):
    private_path, trust_path = _paths(tmp_path)
    created = create_owner_identity(
        owner_id="owner-ahmed",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="very-long-test-passphrase",
    )
    assert created["signer_id"] == "local-owner:owner-ahmed"
    assert private_path.stat().st_size > 64
    if os.name == "posix":
        assert stat.S_IMODE(private_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(trust_path.stat().st_mode) == 0o600

    decision = _decision()
    assertion = sign_approval_decision(
        owner_id="owner-ahmed",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="very-long-test-passphrase",
        **decision,
    )
    binding = approval_decision_binding_digest(**decision)
    verified = verify_owner_approval_assertion(
        assertion,
        owner_id="owner-ahmed",
        trust_store_path=trust_path,
        expected_binding_digest=binding,
    )
    assert verified["identity_kind"] == "local_owner_attested"
    assert verified["subject_id"] == "owner-ahmed"
    assert verified["roles"] == ["approver"]


def test_owner_assertion_rejects_wrong_decision_binding_and_tampered_claims(tmp_path):
    private_path, trust_path = _paths(tmp_path)
    create_owner_identity(
        owner_id="owner-ahmed",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="very-long-test-passphrase",
    )
    decision = _decision()
    assertion = sign_approval_decision(
        owner_id="owner-ahmed",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="very-long-test-passphrase",
        **decision,
    )
    wrong_binding = approval_decision_binding_digest(
        **{**decision, "decision": "Denied"}
    )
    with pytest.raises(OwnerApprovalIdentityError, match="claims do not match"):
        verify_owner_approval_assertion(
            assertion,
            owner_id="owner-ahmed",
            trust_store_path=trust_path,
            expected_binding_digest=wrong_binding,
        )

    tampered = json.loads(json.dumps(assertion))
    tampered["roles"] = ["admin"]
    with pytest.raises(OwnerApprovalIdentityError):
        verify_owner_approval_assertion(
            tampered,
            owner_id="owner-ahmed",
            trust_store_path=trust_path,
            expected_binding_digest=approval_decision_binding_digest(**decision),
        )


def test_owner_identity_rejects_wrong_passphrase_and_refuses_overwrite(tmp_path):
    private_path, trust_path = _paths(tmp_path)
    create_owner_identity(
        owner_id="owner-ahmed",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="very-long-test-passphrase",
    )
    decision = _decision()
    with pytest.raises(OwnerApprovalIdentityError, match="could not be unlocked"):
        sign_approval_decision(
            owner_id="owner-ahmed",
            private_key_path=private_path,
            trust_store_path=trust_path,
            passphrase="wrong-passphrase",
            **decision,
        )
    with pytest.raises(OwnerApprovalIdentityError, match="refusing to overwrite"):
        create_owner_identity(
            owner_id="owner-ahmed",
            private_key_path=private_path,
            trust_store_path=trust_path,
            passphrase="another-long-test-passphrase",
        )


def test_owner_assertion_expiry_is_enforced(tmp_path):
    private_path, trust_path = _paths(tmp_path)
    fixed = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)
    create_owner_identity(
        owner_id="owner-ahmed",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="very-long-test-passphrase",
        now=fixed,
    )
    decision = _decision()
    assertion = sign_approval_decision(
        owner_id="owner-ahmed",
        private_key_path=private_path,
        trust_store_path=trust_path,
        passphrase="very-long-test-passphrase",
        now=fixed,
        **decision,
    )
    with pytest.raises(OwnerApprovalIdentityError, match="not currently valid"):
        verify_owner_approval_assertion(
            assertion,
            owner_id="owner-ahmed",
            trust_store_path=trust_path,
            expected_binding_digest=approval_decision_binding_digest(**decision),
            now=fixed.replace(hour=11),
        )
