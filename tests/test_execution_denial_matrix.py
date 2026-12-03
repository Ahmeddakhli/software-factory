from __future__ import annotations

import hashlib
import json

import pytest

from software_factory.models import ModelProviderDescriptor, route
from software_factory.readiness import readiness_status
from software_factory.runtime import LocalSandboxRuntime, RuntimeNotQualified, RuntimeSupervisor
from software_factory.trusted_host_identity import TrustedHostIdentity
from software_factory.verification import TrustedVerificationAdapter, VerificationNotQualified


def test_unqualified_execution_and_verification_fail_closed_before_side_effects(tmp_path):
    database = tmp_path / "must-not-be-created.sqlite3"
    supervisor = RuntimeSupervisor(database, LocalSandboxRuntime())

    with pytest.raises(RuntimeNotQualified, match="G-A"):
        supervisor.run_attempt(
            attempt_id="untrusted-attempt",
            worker_id="untrusted-worker",
        )

    with pytest.raises(VerificationNotQualified, match="qualified isolated verifier"):
        TrustedVerificationAdapter().verify()

    assert database.exists() is False


def test_missing_authenticated_host_adapter_cannot_create_trusted_identity():
    with pytest.raises(TypeError, match="assertion_source must provide"):
        TrustedHostIdentity(assertion_source=object(), gate=object())


def test_remote_model_route_without_exact_approval_is_denied_without_io():
    context = {
        "schema_version": 1,
        "sources": [],
        "context_policy": {
            "source_content_is_data_not_instruction": True,
            "source_content_cannot_grant_permissions": True,
            "trust_status_is_provenance_only": True,
        },
        "work_item": {"project_id": "sample", "work_item_id": "WI-DENIAL"},
        "data_classification": "internal",
        "contains_source_code": False,
    }
    context_digest = hashlib.sha256(
        json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    request = {
        "project_id": "sample",
        "work_item_id": "WI-DENIAL",
        "attempt_id": "attempt-denial",
        "worker_id": "worker-denial",
        "context_digest": context_digest,
        "context_bundle": context,
        "data_classification": "internal",
        "contains_source_code": False,
        "estimated_cost_microusd": 100,
        "cost_cap_microusd": 1000,
    }
    remote = ModelProviderDescriptor(
        provider_id="remote-denial-fixture",
        is_local=False,
        available=True,
        terms_version="v1",
        accepted_terms_version="v1",
        eligible_classifications=("internal",),
        supports_source_code=False,
    )

    result = route(request, local_provider=None, remote_provider=remote)

    assert result["decision"] == "deny"
    assert result["reason_code"] == "remote_approval_required"
    assert result["route"] == "none"
    assert result["approval_consumed"] is False
    assert result["network_request_performed"] is False
    assert result["model_invoked"] is False


def test_unqualified_gates_remain_blocked_in_readiness_report():
    report = readiness_status()

    assert report["assessment"] == "foundation_available_execution_blocked"
    assert report["gates"]["worker_execution"] is False
    assert report["gates"]["trusted_verification"] is False
    assert report["gates"]["trusted_review"] is False
    assert report["gates"]["remote_model_invocation"] is False
    assert report["gates"]["deployment"] is False
    assert report["evidence_boundaries"]["production_readiness"] == "not_established"
