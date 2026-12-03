from __future__ import annotations

import pytest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from software_factory.trusted_host_identity import TrustedHostIdentity
from software_factory.sdd_revision_registry import get_sdd_revision, register_sdd_revision
from software_factory import service
from test_sdd_revision_author_identity import _artifact, _identity, _setup


class _RequestPrincipal:
    def __init__(self, assertion, binding):
        self.assertion = assertion
        self.binding = binding
        self.calls = 0

    def current_session_binding(self):
        return self.binding

    def current_principal_assertion(self):
        self.calls += 1
        return self.assertion


def _host_identity(tmp_path, subject, role):
    binding = {"audience": "software-factory", "session_binding_digest": "a" * 64}
    gate, assertion = _identity(tmp_path, subject=subject, role=role, session_binding=binding)
    return gate, assertion, binding


def test_host_boundary_derives_revision_author_from_signed_subject(tmp_path):
    database, work_item_id = _setup(tmp_path)
    gate, assertion, binding = _host_identity(tmp_path, subject="host-author", role="product_owner")
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, binding),
        gate=gate,
    )

    result = host.register_sdd_revision(
        database,
        _artifact(work_item_id),
        actor_role="product_owner",
    )

    stored = get_sdd_revision(database, revision_id=result["revision_id"])
    assert stored["actor_id"] == "host-author"
    assert stored["actor_identity_kind"] == "externally_attested"


def test_host_boundary_rejects_caller_supplied_identity_fields(tmp_path):
    database, work_item_id = _setup(tmp_path)
    gate, assertion, binding = _host_identity(tmp_path, subject="host-author", role="product_owner")
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, binding),
        gate=gate,
    )

    with pytest.raises(ValueError, match="identity fields are supplied"):
        host.register_sdd_revision(
            database,
            _artifact(work_item_id),
            actor_role="product_owner",
            actor_id="forged-author",
        )


def test_host_boundary_requires_signed_reviewer_role_and_derives_reviewer(tmp_path):
    database, work_item_id = _setup(tmp_path)
    author_gate, author_assertion = _identity(
        tmp_path, subject="host-author", role="product_owner",
    )
    revision = register_sdd_revision(
        database,
        _artifact(work_item_id),
        actor_id="host-author",
        actor_role="product_owner",
        principal_attestation=author_assertion,
        principal_gate=author_gate,
    )
    approval = service.request_approval(
        database,
        work_item_id=work_item_id,
        action="sdd.artifact.approve",
        subject_digest=revision["artifact_digest"],
        scope={
            "project_id": "p",
            "work_item_id": work_item_id,
            "revision_id": revision["revision_id"],
            "artifact_type": "specification",
            "artifact_id": "spec",
            "revision_number": "1",
        },
        sdd_revision_id=revision["revision_id"],
    )
    reviewer_gate, reviewer_assertion, reviewer_binding = _host_identity(
        tmp_path, subject="host-reviewer", role="reviewer",
    )
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(reviewer_assertion, reviewer_binding),
        gate=reviewer_gate,
    )

    result = host.decide_sdd_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )

    assert result["reviewer_identity_kind"] == "externally_attested"
    assert result["trusted_review"] is True
    stored = service.list_approvals(database, work_item_id=work_item_id)[0]
    assert stored["reviewer_subject_id"] == "host-reviewer"


def test_host_boundary_fails_closed_for_wrong_role(tmp_path):
    database, work_item_id = _setup(tmp_path)
    gate, assertion, binding = _host_identity(tmp_path, subject="not-a-reviewer", role="product_owner")
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, binding),
        gate=gate,
    )

    with pytest.raises(ValueError, match="required reviewer role missing"):
        host.decide_sdd_approval(
            database,
            approval_id="missing",
            decision="Approved",
            expected_version=0,
        )


def test_host_identity_context_is_single_use_per_request(tmp_path):
    database, work_item_id = _setup(tmp_path)
    gate, assertion, binding = _host_identity(tmp_path, subject="single-use-author", role="product_owner")
    source = _RequestPrincipal(assertion, binding)
    host = TrustedHostIdentity(assertion_source=source, gate=gate)

    host.register_sdd_revision(
        database,
        _artifact(work_item_id),
        actor_role="product_owner",
    )

    with pytest.raises(ValueError, match="already been consumed"):
        host.register_sdd_revision(
            database,
            _artifact(work_item_id),
            actor_role="product_owner",
        )

    assert source.calls == 1


def test_host_identity_context_is_consumed_even_when_assertion_is_invalid(tmp_path):
    database, work_item_id = _setup(tmp_path)
    gate, assertion, binding = _host_identity(tmp_path, subject="invalid-once", role="product_owner")
    source = _RequestPrincipal({**assertion, "subject_id": "tampered-subject"}, binding)
    host = TrustedHostIdentity(assertion_source=source, gate=gate)

    with pytest.raises(ValueError, match="report digest mismatch"):
        host.register_sdd_revision(
            database,
            _artifact(work_item_id),
            actor_role="product_owner",
        )

    with pytest.raises(ValueError, match="already been consumed"):
        host.register_sdd_revision(
            database,
            _artifact(work_item_id),
            actor_role="product_owner",
        )

    assert source.calls == 1



def test_host_identity_context_is_single_use_under_concurrent_calls(tmp_path):
    database, work_item_id = _setup(tmp_path)
    gate, assertion, binding = _host_identity(tmp_path, subject="concurrent-author", role="product_owner")
    source = _RequestPrincipal(assertion, binding)
    host = TrustedHostIdentity(assertion_source=source, gate=gate)
    barrier = Barrier(2)

    def register():
        barrier.wait()
        try:
            return host.register_sdd_revision(
                database,
                _artifact(work_item_id),
                actor_role="product_owner",
            )
        except ValueError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: register(), range(2)))

    assert sum(isinstance(result, ValueError) for result in results) == 1
    assert sum(isinstance(result, dict) for result in results) == 1
    assert source.calls == 1



def test_host_boundary_rejects_assertion_bound_to_another_session(tmp_path):
    gate, assertion, binding = _host_identity(tmp_path, subject="cross-session", role="product_owner")
    other_session = {**binding, "session_binding_digest": "b" * 64}
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, other_session),
        gate=gate,
    )

    with pytest.raises(ValueError, match="session binding mismatch"):
        host.register_sdd_revision(
            tmp_path / "unused.sqlite3",
            {},
            actor_role="product_owner",
        )


def test_host_boundary_rejects_wrong_audience(tmp_path):
    gate, assertion, binding = _host_identity(tmp_path, subject="wrong-audience", role="product_owner")
    other_audience = {**binding, "audience": "another-application"}
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, other_audience),
        gate=gate,
    )

    with pytest.raises(ValueError, match="audience mismatch"):
        host.register_sdd_revision(
            tmp_path / "unused.sqlite3",
            {},
            actor_role="product_owner",
        )


def test_host_boundary_rejects_legacy_unbound_assertion(tmp_path):
    gate, assertion = _identity(tmp_path, subject="legacy-host", role="product_owner")
    binding = {"audience": "software-factory", "session_binding_digest": "a" * 64}
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, binding),
        gate=gate,
    )

    with pytest.raises(ValueError, match="session-bound principal assertion required"):
        host.register_sdd_revision(
            tmp_path / "unused.sqlite3",
            {},
            actor_role="product_owner",
        )


def test_host_boundary_authorizes_only_one_exact_owner_deployment_plan(tmp_path):
    digest = "d" * 64
    action = "deploy.preview"
    binding = {
        "audience": f"software-factory:deployment:{action}:{digest}",
        "session_binding_digest": "a" * 64,
    }
    gate, assertion = _identity(
        tmp_path, subject="deployment-owner", role="owner", session_binding=binding,
    )
    source = _RequestPrincipal(assertion, binding)
    host = TrustedHostIdentity(assertion_source=source, gate=gate)

    assert host.authorize_deployment(action=action, subject_digest=digest) is True
    with pytest.raises(ValueError, match="already been consumed"):
        host.authorize_deployment(action=action, subject_digest=digest)
    assert source.calls == 1


def test_host_boundary_rejects_deployment_identity_not_bound_to_exact_plan(tmp_path):
    digest = "e" * 64
    binding = {
        "audience": "software-factory:deployment:deploy.preview:" + "f" * 64,
        "session_binding_digest": "b" * 64,
    }
    gate, assertion = _identity(
        tmp_path, subject="wrong-plan-owner", role="owner", session_binding=binding,
    )
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, binding),
        gate=gate,
    )

    with pytest.raises(ValueError, match="does not bind the exact action and plan digest"):
        host.authorize_deployment(action="deploy.preview", subject_digest=digest)


def test_host_boundary_requires_owner_role_for_deployment(tmp_path):
    digest = "1" * 64
    binding = {
        "audience": f"software-factory:deployment:deploy.production:{digest}",
        "session_binding_digest": "c" * 64,
    }
    gate, assertion = _identity(
        tmp_path, subject="not-an-owner", role="reviewer", session_binding=binding,
    )
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, binding),
        gate=gate,
    )

    with pytest.raises(ValueError, match="required reviewer role missing"):
        host.authorize_deployment(action="deploy.production", subject_digest=digest)
