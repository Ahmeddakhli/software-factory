"""Provider-neutral boundary for host-authenticated principal assertions.

The host application supplies a request-scoped assertion source. The Factory
verifies its signature and policy before deriving author/reviewer identifiers;
it never accepts identity strings from CLI arguments through this boundary.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from threading import Lock
from typing import Any, Protocol

from software_factory.principal_attestation import TrustedPrincipalAttestationGate
from software_factory.sdd_revision_registry import register_sdd_revision
from software_factory.service import decide_approval


class PrincipalAssertionSource(Protocol):
    """Request-scoped host adapter backed by the host's authenticated session."""

    def current_session_binding(self) -> Mapping[str, Any]:
        """Return the trusted audience and digest of the current authenticated session."""
        ...

    def current_principal_assertion(self) -> Mapping[str, Any]:
        """Return a signed assertion for the currently authenticated principal."""
        ...


class TrustedHostIdentity:
    """Bind one Factory identity operation to a host-provided signed identity.

    This class is an integration boundary, not an identity provider. Production
    hosts must create one instance per authenticated request, using an assertion
    source scoped to that request and a gate with independently pinned keys.
    Each instance accepts at most one identity assertion attempt.
    """

    def __init__(
        self,
        *,
        assertion_source: PrincipalAssertionSource,
        gate: TrustedPrincipalAttestationGate,
    ) -> None:
        if not callable(getattr(assertion_source, "current_principal_assertion", None)) or not callable(getattr(assertion_source, "current_session_binding", None)):
            raise TypeError("assertion_source must provide current_session_binding() and current_principal_assertion()")
        if not isinstance(gate, TrustedPrincipalAttestationGate):
            raise TypeError("gate must be a TrustedPrincipalAttestationGate")
        self._source = assertion_source
        self._gate = gate
        self._assertion_consumed = False
        self._assertion_lock = Lock()

    def _verified_assertion(self, *, required_role: str) -> tuple[dict[str, Any], dict[str, Any], str, str]:
        # Make the one-attempt transition atomic for concurrent callers.
        with self._assertion_lock:
            if self._assertion_consumed:
                raise ValueError("request-scoped identity context has already been consumed")
            # Consume before reading or verifying so failures cannot be retried
            # with a different payload inside the same request context.
            self._assertion_consumed = True
        binding = self._source.current_session_binding()
        if not isinstance(binding, Mapping):
            raise ValueError("host session binding must be an object")
        audience = binding.get("audience")
        session_digest = binding.get("session_binding_digest")
        if not isinstance(audience, str) or not audience.strip():
            raise ValueError("host session binding has no audience")
        if not isinstance(session_digest, str) or len(session_digest) != 64 or any(c not in "0123456789abcdef" for c in session_digest):
            raise ValueError("host session binding digest is invalid")
        raw = self._source.current_principal_assertion()
        if not isinstance(raw, Mapping):
            raise ValueError("host principal assertion must be an object")
        assertion = dict(raw)
        subject_id = assertion.get("subject_id")
        if not isinstance(subject_id, str) or not subject_id.strip():
            raise ValueError("host principal assertion has no subject")
        verified = self._gate.verify(
            assertion,
            expected_subject_id=subject_id,
            required_role=required_role,
            expected_audience=audience,
            expected_session_binding_digest=session_digest,
        )
        return assertion, verified, audience, session_digest

    def authorize_deployment(
        self,
        *,
        action: str,
        subject_digest: str,
    ) -> bool:
        """Authorize one exact deployment plan using the request's signed owner identity.

        The host must bind its assertion audience to
        ``software-factory:deployment:<action>:<subject_digest>``. The request-scoped
        assertion is consumed once and cannot authorize a different plan.
        """
        allowed_actions = {"deploy.preview", "deploy.staging", "deploy.production"}
        if action not in allowed_actions:
            raise ValueError("deployment action is not supported")
        if (
            not isinstance(subject_digest, str)
            or len(subject_digest) != 64
            or any(char not in "0123456789abcdef" for char in subject_digest)
        ):
            raise ValueError("deployment subject_digest must be a lowercase SHA-256 digest")
        _assertion, _principal, audience, _session_digest = self._verified_assertion(
            required_role="owner"
        )
        expected_audience = f"software-factory:deployment:{action}:{subject_digest}"
        if audience != expected_audience:
            raise ValueError("deployment identity audience does not bind the exact action and plan digest")
        return True

    def register_sdd_revision(
        self,
        database_path: str | Path,
        artifact: Mapping[str, Any],
        *,
        actor_role: str,
        **registration_options: Any,
    ) -> dict[str, Any]:
        """Register an immutable revision using the host-authenticated author."""
        forbidden = {"actor_id", "principal_attestation", "principal_gate"}
        if forbidden.intersection(registration_options):
            raise ValueError("identity fields are supplied by TrustedHostIdentity, not callers")
        assertion, principal, audience, session_digest = self._verified_assertion(required_role=actor_role)
        return register_sdd_revision(
            database_path,
            artifact,
            actor_id=principal["subject_id"],
            actor_role=actor_role,
            principal_attestation=assertion,
            principal_gate=self._gate,
            principal_expected_audience=audience,
            principal_session_binding_digest=session_digest,
            **registration_options,
        )

    def decide_operation_approval(
        self,
        database_path: str | Path,
        *,
        approval_id: str,
        decision: str,
        expected_version: int,
    ) -> dict[str, Any]:
        """Record a generic operation decision using a session-bound owner assertion.

        The assertion audience is bound to the approval ID, requested decision,
        and resulting version. SDD artifact approvals must use decide_sdd_approval.
        """
        if not isinstance(approval_id, str) or not approval_id.strip():
            raise ValueError("approval_id must be a non-empty string")
        if decision not in {"Approved", "Denied", "Revoked"}:
            raise ValueError("decision must be Approved, Denied, or Revoked")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer")
        assertion, principal, audience, session_digest = self._verified_assertion(
            required_role="owner"
        )
        expected_audience = (
            f"software-factory:approval:{approval_id}:{decision}:{expected_version + 1}"
        )
        if audience != expected_audience:
            raise ValueError("operation approval identity audience does not bind the exact approval, decision, and version")
        return decide_approval(
            database_path,
            approval_id=approval_id,
            decision=decision,
            expected_version=expected_version,
            decision_principal_id=principal["subject_id"],
            decision_attestation=assertion,
            decision_gate=self._gate,
            decision_expected_audience=audience,
            decision_session_binding_digest=session_digest,
        )

    def decide_sdd_approval(
        self,
        database_path: str | Path,
        *,
        approval_id: str,
        decision: str,
        expected_version: int,
    ) -> dict[str, Any]:
        """Record an SDD decision using a reviewer assertion bound to one exact decision."""
        if not isinstance(approval_id, str) or not approval_id.strip():
            raise ValueError("approval_id must be a non-empty string")
        if decision not in {"Approved", "Denied", "Revoked"}:
            raise ValueError("decision must be Approved, Denied, or Revoked")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer")
        assertion, principal, audience, session_digest = self._verified_assertion(required_role="reviewer")
        expected_audience = (
            f"software-factory:sdd-approval:{approval_id}:{decision}:{expected_version + 1}"
        )
        if audience != expected_audience:
            raise ValueError(
                "SDD reviewer identity audience does not bind the exact approval, decision, and version"
            )
        return decide_approval(
            database_path,
            approval_id=approval_id,
            decision=decision,
            expected_version=expected_version,
            reviewer_id=principal["subject_id"],
            reviewer_attestation=assertion,
            reviewer_gate=self._gate,
            reviewer_expected_audience=audience,
            reviewer_session_binding_digest=session_digest,
        )
