from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from software_factory import service
from test_sdd_revision_author_identity import _identity


def approve_worker_execution(
    database: str | Path,
    approval_id: str,
    *,
    expected_version: int = 0,
) -> dict:
    """Approve one worker.execute request with a fresh ephemeral signed owner identity."""
    subject_id = f"test-owner-{uuid.uuid4()}"
    audience = (
        f"software-factory:approval:{approval_id}:Approved:{expected_version + 1}"
    )
    session_digest = hashlib.sha256(
        f"{approval_id}:{expected_version}:{uuid.uuid4()}".encode()
    ).hexdigest()
    binding = {
        "audience": audience,
        "session_binding_digest": session_digest,
    }
    gate, assertion = _identity(
        Path(database).parent,
        subject=subject_id,
        role="owner",
        session_binding=binding,
    )
    return service.decide_approval(
        database,
        approval_id=approval_id,
        decision="Approved",
        expected_version=expected_version,
        decision_principal_id=subject_id,
        decision_attestation=assertion,
        decision_gate=gate,
        decision_expected_audience=audience,
        decision_session_binding_digest=session_digest,
    )
