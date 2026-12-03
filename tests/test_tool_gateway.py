from datetime import datetime, timedelta, timezone
import time
import sqlite3
import json
import uuid

import pytest

from software_factory import dispatch_store, service, tool_gateway as gateway_module
from software_factory.db import session
from software_factory.cli import main
from software_factory.tool_gateway import (
    ToolGatewayError,
    authorize_tool_call,
    issue_capability,
    list_capabilities,
    resource_for_argv,
    tool_gateway_status,
    verify_active_lease,
)
from software_factory.tool_execution import (
    ToolExecutionResult,
    ToolRuntimeNotQualified,
    execute_tool_call,
)


def make_running_attempt(database, *, lease_seconds=60):
    service.initialize(database)
    service.register_project(
        database,
        project_id="transitx",
        name="TransitX",
        repository="Ahmeddakhli/TransitX",
    )
    item = service.create_work_item(
        database,
        project_id="transitx",
        title="Tool Gateway test",
        description="Exercise capability tokens without executing tools",
        acceptance_criteria=["Every tool call needs an exact one-time capability"],
    )
    for version, target in enumerate(["Clarifying", "Specified", "Planned", "Ready"]):
        service.transition_work_item(
            database,
            work_item_id=item["work_item_id"],
            target_status=target,
            expected_version=version,
        )
    dispatch_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    task_digest = "a" * 64
    policy_digest = "b" * 64
    approval = service.request_approval(
        database,
        work_item_id=item["work_item_id"],
        action="worker.execute",
        subject_digest=task_digest,
        scope={
            "project_id": "transitx",
            "work_item_id": item["work_item_id"],
            "dispatch_id": dispatch_id,
            "attempt_id": attempt_id,
            "policy_digest": policy_digest,
        },
    )
    service.decide_approval(
        database,
        approval_id=approval["approval_id"],
        decision="Approved",
        expected_version=0,
    )
    now = datetime.now(timezone.utc)
    contract = {
        "schema_version": 1,
        "dispatch_id": dispatch_id,
        "attempt_id": attempt_id,
        "project_id": "transitx",
        "work_item_id": item["work_item_id"],
        "work_item_version": 4,
        "worker_id": "implementer-01",
        "role": "implementer",
        "task_digest": task_digest,
        "policy_digest": policy_digest,
        "approval_ids": [approval["approval_id"]],
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
        "capabilities": {
            "filesystem": {"read_paths": ["src", "tests"], "write_paths": ["src"]},
            "process": {"allowed_argv": [["python", "-m", "pytest"]], "max_processes": 1},
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
        "limits": {
            "wall_seconds": 600,
            "cpu_seconds": 300,
            "memory_mb": 2048,
            "max_output_bytes": 1048576,
        },
    }
    attempt = dispatch_store.create_dispatch_attempt(database, contract)
    lease = dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=attempt_id,
        worker_id="implementer-01",
        lease_seconds=lease_seconds,
    )
    return item, attempt, lease


def test_filesystem_capability_is_bound_to_attempt_and_consumed_once(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database)

    issued = issue_capability(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
    )
    authorized = authorize_tool_call(
        database,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        operation="filesystem.read",
        resource="src/routes.py",
    )

    assert authorized["authorized"] is True
    assert authorized["tool_executed"] is False
    assert authorized["resource"] == "src/routes.py"
    replay = authorize_tool_call(
        database,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        operation="filesystem.read",
        resource="src/routes.py",
    )
    assert replay["authorized"] is False
    assert replay["reason"] == "capability_consumed"

    records = list_capabilities(database, attempt_id=attempt["attempt_id"])
    assert records[0]["status"] == "Consumed"
    assert "token_hash" not in records[0]
    assert "capability_token" not in records[0]
    with session(database) as connection:
        stored = connection.execute(
            "SELECT token_hash FROM capability_tokens WHERE token_id = ?",
            (issued["token_id"],),
        ).fetchone()
    assert len(stored["token_hash"]) == 64
    assert stored["token_hash"] != issued["capability_token"]


def test_filesystem_write_requires_allowed_path_and_protects_factory_policy(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database)

    issued = issue_capability(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.write",
        resource="src/routes.py",
    )
    assert issued["resource"] == "src/routes.py"

    with pytest.raises(ToolGatewayError, match="outside contract write_paths"):
        issue_capability(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.write",
            resource="tests/test_routes.py",
        )
    with pytest.raises(ToolGatewayError, match="Factory-protected"):
        issue_capability(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.write",
            resource="src/software_factory/policy.py",
        )


@pytest.mark.parametrize("path", ["../secrets.env", "/etc/passwd", "src/../.env", "src\\\\routes.py", "src//routes.py"])
def test_filesystem_capability_rejects_unsafe_paths(tmp_path, path):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database)
    with pytest.raises(ToolGatewayError, match="safe relative POSIX path"):
        issue_capability(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.read",
            resource=path,
        )


def test_process_capability_requires_exact_approved_argv(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database)
    argv = ["python", "-m", "pytest"]
    issued = issue_capability(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="process.exec",
        resource=resource_for_argv(argv),
    )
    assert json.loads(issued["resource"]) == argv

    with pytest.raises(ToolGatewayError, match="not exactly allowed"):
        issue_capability(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="process.exec",
            resource=resource_for_argv(["python", "-c", "print('no')"]),
        )


@pytest.mark.parametrize("operation", ["network.request", "model.invoke", "git.push", "deployment.apply"])
def test_dispatch_v1_denies_network_model_git_and_deployment_operations(tmp_path, operation):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database)
    with pytest.raises(ToolGatewayError, match="not permitted"):
        issue_capability(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation=operation,
            resource="*",
        )


def test_capability_expiry_is_bounded_by_dispatch_lease(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database, lease_seconds=10)
    issued = issue_capability(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
        ttl_seconds=300,
    )
    assert issued["expires_at"] == lease["lease_expires_at"]


def test_cancelled_attempt_automatically_revokes_issued_capabilities(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database)
    issued = issue_capability(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
    )

    dispatch_store.cancel_dispatch_attempt(
        database,
        attempt_id=attempt["attempt_id"],
        reason="owner cancelled",
    )
    record = list_capabilities(database, attempt_id=attempt["attempt_id"])[0]
    assert record["status"] == "Revoked"
    denied = authorize_tool_call(
        database,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        operation="filesystem.read",
        resource="src/routes.py",
    )
    assert denied["authorized"] is False
    assert denied["reason"] == "capability_revoked"


def test_reclaimed_lease_fences_and_revokes_previous_capabilities(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database, lease_seconds=10)
    issued = issue_capability(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
    )
    base = datetime.fromisoformat(lease["lease_expires_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(dispatch_store, "_now", lambda: base.isoformat())
    reclaimed = dispatch_store.claim_dispatch_attempt(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_seconds=30,
    )

    assert reclaimed["fencing_token"] == lease["fencing_token"] + 1
    record = list_capabilities(database, attempt_id=attempt["attempt_id"])[0]
    assert record["status"] == "Revoked"
    denied = authorize_tool_call(
        database,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        operation="filesystem.read",
        resource="src/routes.py",
    )
    assert denied["authorized"] is False
    assert denied["reason"] == "capability_revoked"


def test_tool_gateway_rejects_wrong_lease_token_worker_and_fencing(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database)
    with pytest.raises(ToolGatewayError, match="lease token mismatch"):
        issue_capability(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token="x" * 40,
            fencing_token=lease["fencing_token"],
            operation="filesystem.read",
            resource="src/routes.py",
        )
    with pytest.raises(ToolGatewayError, match="does not own"):
        issue_capability(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="reviewer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.read",
            resource="src/routes.py",
        )
    with pytest.raises(ToolGatewayError, match="stale dispatch fencing"):
        issue_capability(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"] + 1,
            operation="filesystem.read",
            resource="src/routes.py",
        )


def test_capability_scope_cannot_be_mutated_or_deleted(tmp_path):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database)
    issued = issue_capability(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
    )

    with session(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="scope is immutable"):
            connection.execute(
                "UPDATE capability_tokens SET resource = 'src/other.py' WHERE token_id = ?",
                (issued["token_id"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            connection.execute(
                "DELETE FROM capability_tokens WHERE token_id = ?",
                (issued["token_id"],),
            )


def test_tool_gateway_status_is_authorization_only():
    status = tool_gateway_status()
    assert status["token_storage"] == "sha256_hash_only"
    assert status["token_replay"] == "denied_single_use"
    assert status["fencing_revocation"] == "automatic"
    assert status["execution_handoff_contract"] == "available"
    assert status["tool_execution"] == "disabled_until_independent_runtime_qualification"
    assert status["sandbox_runtime_adapter"] == "aca_sandbox_tool_runtime_implemented_unqualified"
    assert status["network_proxy"] == "not_implemented_direct_egress_denied"
    assert status["worker_execution_enabled"] is False



def test_capability_token_expiry_is_enforced_before_lease_expiry(tmp_path, monkeypatch):
    database = tmp_path / "factory.sqlite3"
    item, attempt, lease = make_running_attempt(database, lease_seconds=60)
    issued = issue_capability(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
        ttl_seconds=1,
    )
    expired_at = datetime.fromisoformat(issued["expires_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(gateway_module, "_now", lambda: expired_at.isoformat())

    denied = authorize_tool_call(
        database,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        operation="filesystem.read",
        resource="src/routes.py",
    )
    assert denied["authorized"] is False
    assert denied["reason"] == "capability_expired"
    assert list_capabilities(database, attempt_id=attempt["attempt_id"])[0]["status"] == "Expired"



def test_tool_gateway_status_cli_is_authorization_only(capsys):
    assert main(["tool", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["execution_handoff_contract"] == "available"
    assert status["tool_execution"] == "disabled_until_independent_runtime_qualification"
    assert status["worker_execution_enabled"] is False


class FakeQualifiedToolRuntime:
    runtime_id = "fake-isolated-runtime"

    def __init__(self, *, qualified=True, result=None):
        self.qualified = qualified
        self.result = result
        self.calls = []

    def assert_qualified(self):
        if not self.qualified:
            raise ToolRuntimeNotQualified("runtime is not independently qualified")

    def execute_tool(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


def _issue_for_execution(database, attempt, lease, operation, resource, *, ttl_seconds=60):
    return issue_capability(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation=operation,
        resource=resource,
        ttl_seconds=ttl_seconds,
    )


def test_unqualified_runtime_fails_before_consuming_capability(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)
    issued = _issue_for_execution(database, attempt, lease, "filesystem.read", "src/routes.py")
    runtime = FakeQualifiedToolRuntime(qualified=False)

    with pytest.raises(ToolRuntimeNotQualified, match="not independently qualified"):
        execute_tool_call(
            database,
            runtime=runtime,
            capability_token=issued["capability_token"],
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.read",
            resource="src/routes.py",
        )

    assert runtime.calls == []
    assert list_capabilities(database, attempt_id=attempt["attempt_id"])[0]["status"] == "Issued"


def test_authorized_read_is_handed_to_qualified_runtime_and_audited(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)
    issued = _issue_for_execution(database, attempt, lease, "filesystem.read", "src/routes.py")
    runtime = FakeQualifiedToolRuntime(
        result=ToolExecutionResult(
            operation="filesystem.read", resource="src/routes.py",
            exit_code=0, read_bytes=b"route contents",
        )
    )

    result = execute_tool_call(
        database,
        runtime=runtime,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
    )

    assert result["authorized"] is True
    assert result["executed"] is True
    assert result["read_bytes"] == b"route contents"
    assert len(runtime.calls) == 1
    assert runtime.calls[0]["lease_token"] == lease["lease_token"]
    assert runtime.calls[0]["fencing_token"] == lease["fencing_token"]
    assert runtime.calls[0]["max_output_bytes"] == 1024 * 1024
    assert list_capabilities(database, attempt_id=attempt["attempt_id"])[0]["status"] == "Consumed"
    with session(database) as connection:
        event = connection.execute(
            "SELECT event_type, payload_json FROM events WHERE aggregate_type = 'ToolExecution' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert event["event_type"] == "ToolExecutionCompleted"
    assert "lease_token" not in event["payload_json"]
    assert "route contents" not in event["payload_json"]


def test_write_payload_is_digest_bound_and_never_logged(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)
    payload = b"approved source bytes"
    issued = _issue_for_execution(database, attempt, lease, "filesystem.write", "src/new_file.py")
    runtime = FakeQualifiedToolRuntime(
        result=ToolExecutionResult(
            operation="filesystem.write",
            resource="src/new_file.py",
            exit_code=0,
            written_digest=__import__("hashlib").sha256(payload).hexdigest(),
        )
    )

    result = execute_tool_call(
        database,
        runtime=runtime,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.write",
        resource="src/new_file.py",
        payload=payload,
    )

    assert result["status"] == "Succeeded"
    assert runtime.calls[0]["payload"] == payload
    with session(database) as connection:
        event = connection.execute(
            "SELECT payload_json FROM events WHERE aggregate_type = 'ToolExecution' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert payload.decode() not in event["payload_json"]
    assert __import__("hashlib").sha256(payload).hexdigest() in event["payload_json"]


def test_runtime_result_scope_mismatch_fails_closed_after_consumption(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)
    issued = _issue_for_execution(database, attempt, lease, "filesystem.read", "src/routes.py")
    runtime = FakeQualifiedToolRuntime(
        result=ToolExecutionResult(
            operation="filesystem.read", resource="src/other.py",
            exit_code=0, read_bytes=b"unexpected",
        )
    )

    with pytest.raises(ValueError, match="does not match"):
        execute_tool_call(
            database,
            runtime=runtime,
            capability_token=issued["capability_token"],
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.read",
            resource="src/routes.py",
        )

    assert list_capabilities(database, attempt_id=attempt["attempt_id"])[0]["status"] == "Consumed"


def test_execution_adapter_rejects_unbounded_payload_before_runtime(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)
    issued = _issue_for_execution(database, attempt, lease, "filesystem.write", "src/new_file.py")
    runtime = FakeQualifiedToolRuntime()

    with pytest.raises(ValueError, match="1 MiB"):
        execute_tool_call(
            database,
            runtime=runtime,
            capability_token=issued["capability_token"],
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.write",
            resource="src/new_file.py",
            payload=b"x" * (1024 * 1024 + 1),
        )

    assert runtime.calls == []
    assert list_capabilities(database, attempt_id=attempt["attempt_id"])[0]["status"] == "Issued"


def test_replayed_capability_never_reaches_runtime(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)
    issued = _issue_for_execution(database, attempt, lease, "filesystem.read", "src/routes.py")
    runtime = FakeQualifiedToolRuntime(
        result=ToolExecutionResult(operation="filesystem.read", resource="src/routes.py", exit_code=0)
    )
    args = dict(
        database_path=database,
        runtime=runtime,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
    )
    assert execute_tool_call(**args)["executed"] is True
    replay = execute_tool_call(**args)
    assert replay["authorized"] is False
    assert replay["executed"] is False
    assert runtime.calls.__len__() == 1


def test_process_exec_handoff_is_exactly_scoped_and_bounded(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)
    argv = ["python", "-m", "pytest"]
    resource = resource_for_argv(argv)
    issued = _issue_for_execution(database, attempt, lease, "process.exec", resource)
    runtime = FakeQualifiedToolRuntime(
        result=ToolExecutionResult(
            operation="process.exec", resource=resource,
            exit_code=0, stdout=b"2 passed",
        )
    )

    result = execute_tool_call(
        database,
        runtime=runtime,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="process.exec",
        resource=resource,
    )

    assert result["status"] == "Succeeded"
    assert result["stdout"] == b"2 passed"
    assert runtime.calls[0]["resource"] == resource
    assert runtime.calls[0]["payload"] is None


def test_execution_handoff_requires_the_current_lease_bearer(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)
    issued = _issue_for_execution(database, attempt, lease, "filesystem.read", "src/routes.py")
    runtime = FakeQualifiedToolRuntime(
        result=ToolExecutionResult(
            operation="filesystem.read", resource="src/routes.py",
            exit_code=0, read_bytes=b"must not be read",
        )
    )

    result = execute_tool_call(
        database,
        runtime=runtime,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token="x" * 40,
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
    )

    assert result["authorized"] is False
    assert result["executed"] is False
    assert result["reason"] == "dispatch_lease_token_mismatch"
    assert runtime.calls == []
    assert list_capabilities(database, attempt_id=attempt["attempt_id"])[0]["status"] == "Issued"


def test_runtime_exception_message_is_not_persisted_in_tool_audit(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)
    issued = _issue_for_execution(database, attempt, lease, "filesystem.read", "src/routes.py")

    class RaisingRuntime(FakeQualifiedToolRuntime):
        def execute_tool(self, **kwargs):
            self.calls.append(kwargs)
            raise RuntimeError("secret workspace path and bearer-token-value")

    runtime = RaisingRuntime()
    with pytest.raises(RuntimeError, match="secret workspace path"):
        execute_tool_call(
            database,
            runtime=runtime,
            capability_token=issued["capability_token"],
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"],
            operation="filesystem.read",
            resource="src/routes.py",
        )

    with session(database) as connection:
        event = connection.execute(
            "SELECT event_type, payload_json FROM events WHERE aggregate_type = 'ToolExecution'"
        ).fetchone()
    assert event["event_type"] == "ToolExecutionFailed"
    assert "RuntimeError" in event["payload_json"]
    assert "secret workspace path" not in event["payload_json"]
    assert "bearer-token-value" not in event["payload_json"]



def test_expired_capability_never_reaches_qualified_runtime(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database, lease_seconds=60)
    issued = _issue_for_execution(
        database, attempt, lease, "filesystem.read", "src/routes.py", ttl_seconds=1
    )
    time.sleep(1.1)
    runtime = FakeQualifiedToolRuntime(
        result=ToolExecutionResult(
            operation="filesystem.read",
            resource="src/routes.py",
            exit_code=0,
            read_bytes=b"must not be exposed",
        )
    )

    result = execute_tool_call(
        database,
        runtime=runtime,
        capability_token=issued["capability_token"],
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
        operation="filesystem.read",
        resource="src/routes.py",
    )

    assert result["authorized"] is False
    assert result["executed"] is False
    assert result["reason"] == "capability_expired"
    assert runtime.calls == []
    assert list_capabilities(database, attempt_id=attempt["attempt_id"])[0]["status"] == "Expired"



def test_runtime_can_revalidate_exact_active_lease_before_each_operation(tmp_path):
    database = tmp_path / "factory.sqlite3"
    _item, attempt, lease = make_running_attempt(database)

    result = verify_active_lease(
        database,
        attempt_id=attempt["attempt_id"],
        worker_id="implementer-01",
        lease_token=lease["lease_token"],
        fencing_token=lease["fencing_token"],
    )
    assert result["active"] is True
    assert result["attempt_id"] == attempt["attempt_id"]
    assert result["worker_id"] == "implementer-01"

    with pytest.raises(ToolGatewayError, match="stale dispatch fencing token"):
        verify_active_lease(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token=lease["lease_token"],
            fencing_token=lease["fencing_token"] + 1,
        )
    with pytest.raises(ToolGatewayError, match="dispatch lease token mismatch"):
        verify_active_lease(
            database,
            attempt_id=attempt["attempt_id"],
            worker_id="implementer-01",
            lease_token="z" * 64,
            fencing_token=lease["fencing_token"],
        )
