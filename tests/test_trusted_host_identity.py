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


def _host_identity(tmp_path, subject, role, *, audience="software-factory"):
    binding = {"audience": audience, "session_binding_digest": "a" * 64}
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
        tmp_path,
        subject="host-reviewer",
        role="reviewer",
        audience=f"software-factory:sdd-approval:{approval['approval_id']}:Approved:1",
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

    with pytest.raises(ValueError, match="required owner role missing"):
        host.authorize_deployment(action="deploy.production", subject_digest=digest)



def test_operation_approval_decision_uses_session_bound_owner_identity(tmp_path):
    from software_factory.db import connect

    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(database, project_id="p", name="Project", repository="owner/project")
    item = service.create_work_item(
        database, project_id="p", title="Deploy", description="Bounded operation",
        acceptance_criteria=["Owner approval is authenticated"],
    )
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest="a" * 64,
        scope={"project_id": "p", "work_item_id": item["work_item_id"], "attempt_id": "attempt-1"},
    )
    binding = {
        "audience": f"software-factory:approval:{approval['approval_id']}:Approved:1",
        "session_binding_digest": "d" * 64,
    }
    gate, assertion = _identity(
        tmp_path, subject="trusted-owner", role="owner", session_binding=binding,
    )
    host = TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, binding),
        gate=gate,
    )

    result = host.decide_operation_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )

    assert result["status"] == "Approved"
    assert result["decision_identity_kind"] == "externally_attested"
    assert result["decision_subject_id"] == "trusted-owner"
    with connect(database) as connection:
        principal = connection.execute(
            "SELECT * FROM approval_decision_principal_bindings WHERE approval_id = ?",
            (approval["approval_id"],),
        ).fetchone()
        consumption = connection.execute(
            "SELECT operation_kind, operation_id FROM principal_assertion_consumptions"
        ).fetchone()
    assert principal["decision_status"] == "Approved"
    assert principal["subject_id"] == "trusted-owner"
    listed = service.list_approvals(database, work_item_id=item["work_item_id"])[0]
    assert listed["decision_identity_kind"] == "externally_attested"
    assert listed["decision_subject_id"] == "trusted-owner"
    assert listed["decision_signer_id"] == "idp"
    assert len(listed["decision_claims_digest"]) == 64
    assert consumption["operation_kind"] == "approval.operation.decide"
    assert consumption["operation_id"] == f"{approval['approval_id']}:1"


def test_operation_approval_decision_rejects_wrong_role_and_wrong_audience(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(database, project_id="p", name="Project", repository="owner/project")
    item = service.create_work_item(
        database, project_id="p", title="Deploy", description="Bounded operation",
        acceptance_criteria=["Only the trusted owner may decide"],
    )
    approval = service.request_approval(
        database, work_item_id=item["work_item_id"], action="worker.execute",
        subject_digest="b" * 64,
        scope={"project_id": "p", "work_item_id": item["work_item_id"], "attempt_id": "attempt-2"},
    )
    binding = {
        "audience": f"software-factory:approval:{approval['approval_id']}:Approved:1",
        "session_binding_digest": "e" * 64,
    }
    gate, assertion = _identity(
        tmp_path, subject="not-owner", role="reviewer", session_binding=binding,
    )
    host = TrustedHostIdentity(assertion_source=_RequestPrincipal(assertion, binding), gate=gate)
    with pytest.raises(ValueError, match="required owner role missing"):
        host.decide_operation_approval(
            database, approval_id=approval["approval_id"], decision="Approved", expected_version=0,
        )
    assert service.list_approvals(database, work_item_id=item["work_item_id"])[0]["status"] == "Pending"

    other_binding = {**binding, "audience": "software-factory:approval:other:Approved:1"}
    gate2, assertion2 = _identity(
        tmp_path, subject="trusted-owner", role="owner", session_binding=other_binding,
    )
    host2 = TrustedHostIdentity(assertion_source=_RequestPrincipal(assertion2, other_binding), gate=gate2)
    with pytest.raises(ValueError, match="does not bind the exact approval"):
        host2.decide_operation_approval(
            database, approval_id=approval["approval_id"], decision="Approved", expected_version=0,
        )
    assert service.list_approvals(database, work_item_id=item["work_item_id"])[0]["status"] == "Pending"


def test_operation_approval_identity_assertion_cannot_be_replayed(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(database, project_id="p", name="Project", repository="owner/project")
    item = service.create_work_item(
        database, project_id="p", title="Run", description="Replay protection",
        acceptance_criteria=["Assertion is single use"],
    )
    approval = service.request_approval(
        database, work_item_id=item["work_item_id"], action="worker.execute",
        subject_digest="c" * 64,
        scope={"project_id": "p", "work_item_id": item["work_item_id"], "attempt_id": "attempt-3"},
    )
    binding = {
        "audience": f"software-factory:approval:{approval['approval_id']}:Approved:1",
        "session_binding_digest": "f" * 64,
    }
    gate, assertion = _identity(
        tmp_path, subject="trusted-owner", role="owner", session_binding=binding,
    )
    source = _RequestPrincipal(assertion, binding)
    host = TrustedHostIdentity(assertion_source=source, gate=gate)
    host.decide_operation_approval(
        database, approval_id=approval["approval_id"], decision="Approved", expected_version=0,
    )
    from software_factory.db import connect
    from software_factory.principal_assertion_replay import consume_principal_assertion

    verified = gate.verify(
        assertion,
        expected_subject_id="trusted-owner",
        required_role="owner",
        expected_audience=binding["audience"],
        expected_session_binding_digest=binding["session_binding_digest"],
    )
    with connect(database) as connection:
        with pytest.raises(ValueError, match="already been consumed"):
            consume_principal_assertion(
                connection,
                verified,
                operation_kind="approval.operation.decide",
                operation_id=f"{approval['approval_id']}:1",
                consumed_at="2026-12-03T12:00:00+00:00",
            )



def test_operation_approval_identity_history_is_append_only(tmp_path):
    from software_factory.db import connect

    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(database, project_id="p", name="Project", repository="owner/project")
    item = service.create_work_item(
        database, project_id="p", title="Run", description="Append-only history",
        acceptance_criteria=["Identity history cannot be rewritten"],
    )
    approval = service.request_approval(
        database, work_item_id=item["work_item_id"], action="worker.execute",
        subject_digest="9" * 64,
        scope={"project_id": "p", "work_item_id": item["work_item_id"], "attempt_id": "attempt-9"},
    )
    binding = {
        "audience": f"software-factory:approval:{approval['approval_id']}:Approved:1",
        "session_binding_digest": "9" * 64,
    }
    gate, assertion = _identity(tmp_path, subject="trusted-owner", role="owner", session_binding=binding)
    TrustedHostIdentity(
        assertion_source=_RequestPrincipal(assertion, binding), gate=gate,
    ).decide_operation_approval(
        database, approval_id=approval["approval_id"], decision="Approved", expected_version=0,
    )

    with connect(database) as connection:
        with pytest.raises(Exception, match="append-only"):
            connection.execute(
                "UPDATE approval_decision_principal_bindings SET subject_id = 'forged' WHERE approval_id = ?",
                (approval["approval_id"],),
            )
        with pytest.raises(Exception, match="append-only"):
            connection.execute(
                "DELETE FROM approval_decision_principal_bindings WHERE approval_id = ?",
                (approval["approval_id"],),
            )


def test_host_boundary_rejects_sdd_reviewer_assertion_for_another_approval(tmp_path):
    database, work_item_id = _setup(tmp_path)
    author_gate, author_assertion = _identity(
        tmp_path, subject="host-author-audience", role="product_owner",
    )
    revision = register_sdd_revision(
        database,
        _artifact(work_item_id),
        actor_id="host-author-audience",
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
    gate, assertion, binding = _host_identity(
        tmp_path,
        subject="host-reviewer-wrong-audience",
        role="reviewer",
        audience="software-factory:sdd-approval:another-approval:Approved:1",
    )
    source = _RequestPrincipal(assertion, binding)
    host = TrustedHostIdentity(assertion_source=source, gate=gate)

    with pytest.raises(ValueError, match="does not bind the exact approval"):
        host.decide_sdd_approval(
            database,
            approval_id=approval["approval_id"],
            decision="Approved",
            expected_version=0,
        )
    assert service.list_approvals(database, work_item_id=work_item_id)[0]["status"] == "Pending"
    assert source.calls == 1
