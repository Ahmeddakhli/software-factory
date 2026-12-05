"""Phase 2A: an experimental attempt may only run if it is bound to its exact workforce delegation.

Offline: fake generator (no Gemini, no network), temp databases, test-only sandbox gate."""
import json
import sqlite3

import pytest

from test_experimental_full_flow import GOOD, opt_in, reply  # noqa: F401  (opt_in is an autouse fixture)
from test_local_sandbox_runtime import _OkGate, usable
from software_factory import dispatch_store, experimental_full_flow as ff, service
from software_factory.coordinator import Coordinator
from software_factory.runtime import LocalSandboxRuntime, RuntimeSupervisor
from software_factory.workforce_lifecycle import WorkforceLifecycleError, verify_dispatch_binding


def add_world(db, *, bind=True):
    prepared = ff.prepare_full_flow(db)
    approval = ff.request_worker_approval(db, prepared)
    service.decide_approval(db, approval_id=approval["approval_id"], decision="Approved", expected_version=0)
    contract = ff.build_dispatch_contract(db, prepared, approval_id=approval["approval_id"])
    if bind:
        ff.enqueue_attempt(db, contract, plan_id=prepared["plan_id"], delegation_id=prepared["delegation_id"])
    else:
        dispatch_store.create_dispatch_attempt(db, contract)
    return prepared, contract, approval


def coordinator(tmp_path, db):
    calls = []

    def generate(contract):
        calls.append(contract["attempt_id"])
        return reply(GOOD)

    sandbox = LocalSandboxRuntime(qualification_gate=_OkGate(), workspace_root=tmp_path / "ws")
    runtime = ff.FullFlowRuntime(database_path=db, sandbox=sandbox, generate=generate, enabled=True)
    return Coordinator(db, runtime), calls


def tamper(db, sql, params=(), triggers=()):
    """Test-only: the real tables are append-only, so the trigger is dropped to simulate a corrupted store."""
    with sqlite3.connect(db) as con:
        for name in triggers:
            con.execute(f"DROP TRIGGER IF EXISTS {name}")
        con.execute(sql, params)


def assert_rejected_cleanly(db, tmp_path, coord, calls, contract, result):
    assert result["status"] == "Failed" and result["binding_rejected"] is True
    assert result["execution_performed"] is False
    assert calls == [], "the model must not be reached when the binding is rejected"
    attempt = dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])
    assert attempt["status"] == "Failed"
    assert not any(attempt.get(k) for k in ("lease_token", "lease_expires_at")), "no live lease may remain"
    again = coord.run_next(worker_id=ff.WORKER_ID)  # replay: nothing is claimable, nothing runs
    assert again["claimed"] is False and calls == []
    with pytest.raises(ValueError):  # the consumed approval cannot authorize another attempt
        dispatch_store.create_dispatch_attempt(db, {**contract, "attempt_id": "00000000-0000-4000-8000-000000000001",
                                                    "dispatch_id": "00000000-0000-4000-8000-000000000002"})


@usable
def test_valid_bound_attempt_runs_once(tmp_path):
    db = tmp_path / "f.sqlite3"
    prepared, contract, _ = add_world(db)
    info = verify_dispatch_binding(db, attempt_id=contract["attempt_id"])
    assert info["delegation_id"] == prepared["delegation_id"] and info["task_digest"] == prepared["task_digest"]
    coord, calls = coordinator(tmp_path, db)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["status"] == "Succeeded" and calls == [contract["attempt_id"]]
    assert coord.run_next(worker_id=ff.WORKER_ID)["claimed"] is False  # replay never runs it again
    assert calls == [contract["attempt_id"]]


def test_task_digest_comes_from_the_delegation_contract_not_the_idea(tmp_path):
    import hashlib
    from software_factory.workforce_persistence import get_workforce_plan
    db = tmp_path / "f.sqlite3"
    prepared, contract, _ = add_world(db)
    delegation = get_workforce_plan(db, plan_id=prepared["plan_id"])["delegations"][0]
    canonical = json.dumps(delegation["task"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert contract["task_digest"] == hashlib.sha256(canonical.encode()).hexdigest() == delegation["task_digest"]
    assert contract["task_digest"] != hashlib.sha256(prepared["task"].idea.encode()).hexdigest()
    assert contract["role"] == "verifier" and contract["worker_id"] == delegation["executor_id"]


def test_missing_binding_is_rejected_before_any_model_call(tmp_path):
    db = tmp_path / "f.sqlite3"
    _, contract, _ = add_world(db, bind=False)
    coord, calls = coordinator(tmp_path, db)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert "no workforce dispatch binding" in result["error"]
    assert_rejected_cleanly(db, tmp_path, coord, calls, contract, result)


def test_binding_that_names_another_attempt_is_rejected(tmp_path):
    db = tmp_path / "f.sqlite3"
    _, contract, _ = add_world(db)
    other, other_contract, _ = add_world(db)
    tamper(db, "UPDATE workforce_delegation_events SET payload_json = json_set(payload_json, '$.attempt_id', ?) "
               "WHERE attempt_id = ?", (other_contract["attempt_id"], contract["attempt_id"]),
           triggers=("workforce_delegation_events_no_update",))
    coord, calls = coordinator(tmp_path, db)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["binding_rejected"] and calls == []
    assert dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])["status"] == "Failed"


def test_binding_to_a_different_delegation_is_rejected(tmp_path):
    db = tmp_path / "f.sqlite3"
    _, contract, _ = add_world(db)
    other, _, _ = add_world(db, bind=False)  # the store also enforces one binding per delegation (UNIQUE)
    tamper(db, "UPDATE workforce_delegation_events SET delegation_id = ? WHERE attempt_id = ?",
           (other["delegation_id"], contract["attempt_id"]), triggers=("workforce_delegation_events_no_update",))
    coord, calls = coordinator(tmp_path, db)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["binding_rejected"] and "does not match" in result["error"] and calls == []
    assert dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])["status"] == "Failed"
    second = coord.run_next(worker_id=ff.WORKER_ID)  # the other world's unbound attempt is rejected too
    assert second["binding_rejected"] and calls == []


def test_task_digest_mismatch_is_rejected(tmp_path):
    db = tmp_path / "f.sqlite3"
    prepared, contract, _ = add_world(db)
    tamper(db, "UPDATE workforce_delegations SET task_digest = ? WHERE delegation_id = ?",
           ("f" * 64, prepared["delegation_id"]), triggers=("workforce_delegations_no_update",))
    coord, calls = coordinator(tmp_path, db)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["binding_rejected"] and "task digest" in result["error"]
    assert_rejected_cleanly(db, tmp_path, coord, calls, contract, result)


def test_stale_binding_after_work_item_version_change_is_rejected(tmp_path):
    db = tmp_path / "f.sqlite3"
    prepared, contract, _ = add_world(db)
    service.transition_work_item(db, work_item_id=prepared["work_item"]["work_item_id"], target_status="Blocked",
                                 expected_version=4)
    coord, calls = coordinator(tmp_path, db)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["binding_rejected"] and "stale" in result["error"]
    assert_rejected_cleanly(db, tmp_path, coord, calls, contract, result)


def test_expired_contract_binding_is_rejected(tmp_path):
    db = tmp_path / "f.sqlite3"
    _, contract, _ = add_world(db)
    stored = dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])["contract"]
    stored["expires_at"] = "2000-01-01T00:00:00+00:00"
    tamper(db, "UPDATE dispatch_attempts SET contract_json = ? WHERE attempt_id = ?",
           (json.dumps(stored), contract["attempt_id"]),
           triggers=[r[0] for r in sqlite3.connect(db).execute(
               "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='dispatch_attempts'")])
    with pytest.raises(WorkforceLifecycleError):
        verify_dispatch_binding(db, attempt_id=contract["attempt_id"])


def test_enqueue_cancels_the_attempt_if_binding_fails(tmp_path):
    db = tmp_path / "f.sqlite3"
    prepared = ff.prepare_full_flow(db)
    other = ff.prepare_full_flow(db)
    approval = ff.request_worker_approval(db, prepared)
    service.decide_approval(db, approval_id=approval["approval_id"], decision="Approved", expected_version=0)
    contract = ff.build_dispatch_contract(db, prepared, approval_id=approval["approval_id"])
    with pytest.raises(WorkforceLifecycleError):
        ff.enqueue_attempt(db, contract, plan_id=other["plan_id"], delegation_id=other["delegation_id"])
    attempt = dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])
    assert attempt["status"] == "Cancelled"
    coord, calls = coordinator(tmp_path, db)
    assert coord.run_next(worker_id=ff.WORKER_ID)["claimed"] is False and calls == []


def test_enqueue_and_binding_are_idempotent(tmp_path):
    db = tmp_path / "f.sqlite3"
    prepared, contract, _ = add_world(db)
    first = dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])
    ff.enqueue_attempt(db, contract, plan_id=prepared["plan_id"], delegation_id=prepared["delegation_id"])
    assert dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])["contract_digest"] == first["contract_digest"]
    assert len(dispatch_store.list_dispatch_attempts(db, work_item_id=prepared["work_item"]["work_item_id"])) == 1
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT COUNT(*) FROM workforce_delegation_events").fetchone()[0] == 1


def test_the_binding_check_cannot_be_swapped_out_for_the_experimental_runtime(tmp_path):
    db = tmp_path / "f.sqlite3"
    add_world(db)
    sandbox = LocalSandboxRuntime(qualification_gate=_OkGate(), workspace_root=tmp_path / "ws")
    runtime = ff.FullFlowRuntime(database_path=db, sandbox=sandbox, generate=lambda c: reply(GOOD), enabled=True)
    supervisor = RuntimeSupervisor(db, runtime, binding_verifier=lambda *a, **k: None)
    assert supervisor.binding_verifier is verify_dispatch_binding


def test_wrong_dispatch_id_is_rejected(tmp_path):
    db = tmp_path / "f.sqlite3"
    _, contract, _ = add_world(db)
    tamper(db, "UPDATE workforce_delegation_events SET payload_json = json_set(payload_json, '$.dispatch_id', ?) "
               "WHERE attempt_id = ?", ("00000000-0000-4000-8000-0000000000aa", contract["attempt_id"]),
           triggers=("workforce_delegation_events_no_update",))
    coord, calls = coordinator(tmp_path, db)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert_rejected_cleanly(db, tmp_path, coord, calls, contract, result)


def test_wrong_work_item_id_is_rejected(tmp_path):
    db = tmp_path / "f.sqlite3"
    prepared, contract, _ = add_world(db)
    other, _, _ = add_world(db, bind=False)
    tamper(db, "UPDATE workforce_plans SET work_item_id = ? WHERE plan_id = ?",
           (other["work_item"]["work_item_id"], prepared["plan_id"]), triggers=("workforce_plans_no_update",))
    coord, calls = coordinator(tmp_path, db)
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["binding_rejected"] and calls == []
    assert dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])["status"] == "Failed"


def claim(db, contract):
    return dispatch_store.claim_dispatch_attempt(db, attempt_id=contract["attempt_id"], worker_id=ff.WORKER_ID,
                                                 lease_seconds=60)


def test_there_is_no_authorization_capability_to_call_or_forge(tmp_path):
    db = tmp_path / "f.sqlite3"
    _, contract, _ = add_world(db)
    coord, calls = coordinator(tmp_path, db)
    runtime = coord.runtime
    assert not hasattr(ff.FullFlowRuntime, "authorize_attempt") and not hasattr(runtime, "authorize_attempt")
    for name in ("_authorized_attempt", "authorized_attempt", "_verified_attempt", "binding_verified"):
        setattr(runtime, name, contract["attempt_id"])  # attribute forgery has nothing to unlock
    with pytest.raises(WorkforceLifecycleError):  # bound but never claimed (not Running): refused by the runtime itself
        runtime.execute(contract)
    assert calls == [] and runtime.model_calls == 0


def test_direct_execute_of_an_unbound_claimed_attempt_is_refused(tmp_path):
    db = tmp_path / "f.sqlite3"
    _, contract, _ = add_world(db, bind=False)
    claim(db, contract)
    coord, calls = coordinator(tmp_path, db)
    with pytest.raises(WorkforceLifecycleError):
        coord.runtime.execute(contract)
    assert calls == [] and coord.runtime.model_calls == 0


def test_a_forged_or_other_attempts_contract_is_refused(tmp_path):
    db = tmp_path / "f.sqlite3"
    _, contract, _ = add_world(db)
    _, other_contract, _ = add_world(db, bind=False)
    claim(db, contract)
    coord, calls = coordinator(tmp_path, db)
    forged = {**contract, "capabilities": {**contract["capabilities"], "network": "allow"}}
    with pytest.raises(ff.FullFlowError):  # same attempt id, different content
        coord.runtime.execute(forged)
    with pytest.raises((ff.FullFlowError, ValueError)):  # another attempt's (unbound) contract
        coord.runtime.execute(other_contract)
    with pytest.raises((ff.FullFlowError, ValueError)):  # bound attempt's id spliced into the other contract
        coord.runtime.execute({**other_contract, "attempt_id": contract["attempt_id"]})
    assert calls == [] and coord.runtime.model_calls == 0


def _swap_verifier(coord, mutate):
    real = coord.supervisor.binding_verifier

    def verifier(database_path, *, attempt_id):
        result = real(database_path, attempt_id=attempt_id)  # passes ...
        mutate()  # ... then the world changes before execute() starts
        return result

    coord.supervisor.binding_verifier = verifier


def _assert_failed_without_model(db, contract, result, calls):
    assert result["status"] == "Failed" and calls == []
    attempt = dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])
    assert attempt["status"] == "Failed" and not attempt.get("lease_token")


def test_work_item_version_change_after_supervisor_check_is_caught_by_the_runtime(tmp_path):
    db = tmp_path / "f.sqlite3"
    prepared, contract, _ = add_world(db)
    coord, calls = coordinator(tmp_path, db)
    _swap_verifier(coord, lambda: service.transition_work_item(
        db, work_item_id=prepared["work_item"]["work_item_id"], target_status="Blocked", expected_version=4))
    result = coord.run_next(worker_id=ff.WORKER_ID)
    assert result["error_type"] == "WorkforceLifecycleError"
    _assert_failed_without_model(db, contract, result, calls)


def test_delegation_mutation_after_supervisor_check_is_caught_by_the_runtime(tmp_path):
    db = tmp_path / "f.sqlite3"
    prepared, contract, _ = add_world(db)
    coord, calls = coordinator(tmp_path, db)
    _swap_verifier(coord, lambda: tamper(
        db, "UPDATE workforce_delegations SET task_digest = ? WHERE delegation_id = ?",
        ("e" * 64, prepared["delegation_id"]), triggers=("workforce_delegations_no_update",)))
    result = coord.run_next(worker_id=ff.WORKER_ID)
    _assert_failed_without_model(db, contract, result, calls)


def test_binding_mutation_after_supervisor_check_is_caught_by_the_runtime(tmp_path):
    db = tmp_path / "f.sqlite3"
    _, contract, _ = add_world(db)
    coord, calls = coordinator(tmp_path, db)
    _swap_verifier(coord, lambda: tamper(
        db, "UPDATE workforce_delegation_events SET payload_json = json_set(payload_json, '$.worker_id', 'x') "
            "WHERE attempt_id = ?", (contract["attempt_id"],), triggers=("workforce_delegation_events_no_update",)))
    result = coord.run_next(worker_id=ff.WORKER_ID)
    _assert_failed_without_model(db, contract, result, calls)


def test_state_change_during_the_model_call_discards_the_reply_and_runs_nothing(tmp_path, monkeypatch):
    db = tmp_path / "f.sqlite3"
    prepared, contract, _ = add_world(db)
    ran = []
    sandbox = LocalSandboxRuntime(qualification_gate=_OkGate(), workspace_root=tmp_path / "ws")
    monkeypatch.setattr(sandbox, "execute", lambda c: ran.append(c))
    calls = []

    def generate(c):
        calls.append(c["attempt_id"])  # the (fake) model is reached once ...
        service.transition_work_item(db, work_item_id=prepared["work_item"]["work_item_id"],
                                     target_status="Blocked", expected_version=4)  # ... and the world changes
        return reply(GOOD)

    runtime = ff.FullFlowRuntime(database_path=db, sandbox=sandbox, generate=generate, enabled=True)
    result = Coordinator(db, runtime).run_next(worker_id=ff.WORKER_ID)
    assert result["status"] == "Failed" and calls == [contract["attempt_id"]]
    assert ran == [] and "exit_code" not in runtime.reports[0], "generated code must not run after a stale binding"
    attempt = dispatch_store.get_dispatch_attempt(db, attempt_id=contract["attempt_id"])
    assert attempt["status"] == "Failed" and not attempt.get("lease_token")
