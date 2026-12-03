"""Provider-neutral boundary for host-authenticated principal assertions.

The host application supplies a request-scoped assertion source. The Factory
verifies its signature and policy before deriving author/reviewer identifiers;
it never accepts identity strings from CLI arguments through this boundary.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

from software_factory.principal_attestation import TrustedPrincipalAttestationGate
from software_factory.sdd_revision_registry import register_sdd_revision
from software_factory.service import decide_approval


class PrincipalAssertionSource(Protocol):
    """Request-scoped host adapter backed by the host's authenticated session."""

    def current_principal_assertion(self) -> Mapping[str, Any]:
        """Return a signed assertion for the currently authenticated principal."""
        ...


class TrustedHostIdentity:
    """Bind Factory author/reviewer operations to a host-provided signed identity.

    This class is an integration boundary, not an identity provider. Production
    hosts must inject a request-scoped source that obtains assertions from their
    authenticated session and a gate configured with independently pinned keys.
    """

    def __init__(
        self,
        *,
        assertion_source: PrincipalAssertionSource,
        gate: TrustedPrincipalAttestationGate,
    ) -> None:
        if not callable(getattr(assertion_source, "current_principal_assertion", None)):
            raise TypeError("assertion_source must provide current_principal_assertion()")
        if not isinstance(gate, TrustedPrincipalAttestationGate):
            raise TypeError("gate must be a TrustedPrincipalAttestationGate")
        self._source = assertion_source
        self._gate = gate

    def _verified_assertion(self, *, required_role: str) -> tuple[dict[str, Any], dict[str, Any]]:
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
        )
        return assertion, verified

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
        assertion, principal = self._verified_assertion(required_role=actor_role)
        return register_sdd_revision(
            database_path,
            artifact,
            actor_id=principal["subject_id"],
            actor_role=actor_role,
            principal_attestation=assertion,
            principal_gate=self._gate,
            **registration_options,
        )

    def decide_sdd_approval(
        self,
        database_path: str | Path,
        *,
        approval_id: str,
        decision: str,
        expected_version: int,
    ) -> dict[str, Any]:
        """Record an SDD decision using the host-authenticated reviewer."""
        assertion, principal = self._verified_assertion(required_role="reviewer")
        return decide_approval(
            database_path,
            approval_id=approval_id,
            decision=decision,
            expected_version=expected_version,
            reviewer_id=principal["subject_id"],
            reviewer_attestation=assertion,
            reviewer_gate=self._gate,
        )
