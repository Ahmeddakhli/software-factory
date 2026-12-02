import hashlib
import json
import uuid

from software_factory import service
from software_factory.cli import main
from software_factory.workforce import ExecutorCandidate, plan_workforce
from software_factory.workforce_persistence import get_workforce_plan, persist_workforce_plan


def test_dispatch_contract_cli_prepares_contract_without_dispatching(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    db = tmp_path / "factory.sqlite3"
    service.initialize(db)
    service.register_project(db, project_id="pilot", name="Pilot", repository="owner/repo")
    item = service.create_work_item(
        db, project_id="pilot", title="Fix booking validation",
        description="Reject invalid input.",
        acceptance_criteria=["Invalid input is rejected"],
    )
    current = item
    for target in ("Clarifying", "Specified", "Planned"):
        current = service.transition_work_item(
            db, work_item_id=item["work_item_id"],
            target_status=target, expected_version=current["version"],
        )
    item = service.list_work_items(db, project_id="pilot")[0]
    candidates = [
        ExecutorCandidate("analyst", "worker", ("product_analyst",), ("analysis",), hashlib.sha256(b"a").hexdigest()),
        ExecutorCandidate("developer", "worker", ("developer",), ("code_change",), hashlib.sha256(b"d").hexdigest()),
        ExecutorCandidate("qa", "worker", ("qa_engineer",), ("verification",), hashlib.sha256(b"q").hexdigest()),
        ExecutorCandidate("reviewer", "worker", ("code_reviewer",), ("review",), hashlib.sha256(b"r").hexdigest()),
    ]
    plan = plan_workforce(
        {
            "work_item_id": item["work_item_id"],
            "project_id": item["project_id"],
            "title": item["title"],
            "description": item["description"],
            "acceptance_criteria": item["acceptance_criteria"],
        },
        task_type="bugfix",
        risk="low",
        candidates=candidates,
        qualification_verifier=lambda _claim: True,
    )
    saved = persist_workforce_plan(db, plan, qualification_verifier=lambda _claim: True)
    record = get_workforce_plan(db, plan_id=saved["plan_id"])
    delegation = record["delegations"][0]

    request = {
        "plan_id": saved["plan_id"],
        "delegation_id": delegation["delegation_id"],
        "worker_id": "analyst",
        "dispatch_id": str(uuid.uuid4()),
        "attempt_id": str(uuid.uuid4()),
        "policy_digest": hashlib.sha256(b"policy").hexdigest(),
        "approval_ids": [str(uuid.uuid4())],
        "created_at": "2026-12-02T12:00:00+00:00",
        "expires_at": "2026-12-02T13:00:00+00:00",
        "capabilities": {
            "filesystem": {"read_paths": ["src"], "write_paths": ["src"]},
            "process": {"allowed_argv": [], "max_processes": 0},
            "network": "deny", "model": "none", "git": "none", "deployment": "none",
        },
        "limits": {
            "wall_seconds": 30, "cpu_seconds": 20,
            "memory_mb": 256, "max_output_bytes": 4096,
        },
    }
    (tmp_path / "dispatch.json").write_text(json.dumps(request), encoding="utf-8")

    assert main([
        "--db", str(db), "workforce", "dispatch-contract",
        "--file", "dispatch.json",
    ]) == 0
    contract = json.loads(capsys.readouterr().out)

    assert contract["role"] == "planner"
    assert contract["worker_id"] == "analyst"
    from software_factory.dispatch_store import list_dispatch_attempts
    assert list_dispatch_attempts(db, work_item_id=item["work_item_id"]) == []
