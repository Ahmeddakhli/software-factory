import json
import uuid

import pytest

from software_factory.dispatch import (
    DispatchContractError,
    load_dispatch_contract,
    validate_dispatch_contract,
)


def valid_contract():
    return {
        "schema_version": 1,
        "dispatch_id": "11111111-1111-4111-8111-111111111111",
        "attempt_id": "22222222-2222-4222-8222-222222222222",
        "project_id": "transitx",
        "work_item_id": "33333333-3333-4333-8333-333333333333",
        "work_item_version": 4,
        "worker_id": "implementer-01",
        "role": "implementer",
        "task_digest": "a" * 64,
        "policy_digest": "b" * 64,
        "approval_ids": ["44444444-4444-4444-8444-444444444444"],
        "created_at": "2026-12-01T10:00:00+00:00",
        "expires_at": "2026-12-01T10:10:00+00:00",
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


def test_valid_contract_is_normalized_and_digest_bound():
    result = validate_dispatch_contract(valid_contract())

    assert result["project_id"] == "transitx"
    assert result["capabilities"]["network"] == "deny"
    assert result["capabilities"]["git"] == "none"
    assert len(result["contract_digest"]) == 64


def test_contract_rejects_unknown_fields():
    data = valid_contract()
    data["environment"] = {"TOKEN": "secret"}

    with pytest.raises(DispatchContractError, match="unknown dispatch contract fields"):
        validate_dispatch_contract(data)


@pytest.mark.parametrize("path", ["/etc/passwd", "../outside", "src/../../outside", "C:/workspace", "."])
def test_contract_rejects_unsafe_filesystem_paths(path):
    data = valid_contract()
    data["capabilities"]["filesystem"]["write_paths"] = [path]

    with pytest.raises(DispatchContractError, match="unsafe relative path"):
        validate_dispatch_contract(data)


@pytest.mark.parametrize(
    "argv",
    [
        ["bash", "-c", "echo unsafe"],
        ["sh", "-c", "echo unsafe"],
        ["python", "-c", "print('unsafe')"],
        ["node", "-e", "process.exit(0)"],
    ],
)
def test_contract_rejects_shells_and_inline_code_execution(argv):
    data = valid_contract()
    data["capabilities"]["process"]["allowed_argv"] = [argv]

    with pytest.raises(DispatchContractError, match="not allowed"):
        validate_dispatch_contract(data)


@pytest.mark.parametrize(
    "field,value",
    [
        ("network", "allow"),
        ("model", "remote"),
        ("git", "push"),
        ("deployment", "production"),
    ],
)
def test_contract_rejects_external_capabilities(field, value):
    data = valid_contract()
    data["capabilities"][field] = value

    with pytest.raises(DispatchContractError, match=f"capabilities.{field}"):
        validate_dispatch_contract(data)


def test_contract_requires_a_digest_bound_approval():
    data = valid_contract()
    data["approval_ids"] = []

    with pytest.raises(DispatchContractError, match="approval_ids"):
        validate_dispatch_contract(data)


def test_contract_rejects_expired_or_timezone_free_timestamps():
    data = valid_contract()
    data["expires_at"] = "2026-12-01T09:59:00+00:00"
    with pytest.raises(DispatchContractError, match="later than"):
        validate_dispatch_contract(data)

    data = valid_contract()
    data["created_at"] = "2026-12-01T10:00:00"
    with pytest.raises(DispatchContractError, match="timezone"):
        validate_dispatch_contract(data)


def test_contract_rejects_invalid_resource_limits():
    data = valid_contract()
    data["limits"]["memory_mb"] = 0

    with pytest.raises(DispatchContractError, match="positive integer"):
        validate_dispatch_contract(data)


def test_contract_rejects_duplicate_approval_ids():
    data = valid_contract()
    data["approval_ids"].append(data["approval_ids"][0])

    with pytest.raises(DispatchContractError, match="unique"):
        validate_dispatch_contract(data)


def test_contract_digest_is_deterministic_for_equivalent_path_order():
    first = valid_contract()
    second = valid_contract()
    second["capabilities"]["filesystem"]["read_paths"] = ["tests", "src"]

    assert validate_dispatch_contract(first)["contract_digest"] == validate_dispatch_contract(second)["contract_digest"]


def test_load_contract_reads_and_validates_json(tmp_path):
    path = tmp_path / "dispatch.json"
    path.write_text(json.dumps(valid_contract()), encoding="utf-8")

    loaded = load_dispatch_contract(path)
    assert loaded["attempt_id"] == valid_contract()["attempt_id"]


def test_load_contract_reports_invalid_json(tmp_path):
    path = tmp_path / "dispatch.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(DispatchContractError, match="invalid JSON"):
        load_dispatch_contract(path)



def test_contract_rejects_nul_bytes_in_process_arguments():
    data = valid_contract()
    data["capabilities"]["process"]["allowed_argv"] = [["python", "bad\x00argument"]]

    with pytest.raises(DispatchContractError, match="non-empty strings"):
        validate_dispatch_contract(data)



def test_contract_revalidation_accepts_only_matching_supplied_digest():
    first = validate_dispatch_contract(valid_contract())
    second = validate_dispatch_contract(first)
    assert first["contract_digest"] == second["contract_digest"]

    tampered = dict(first)
    tampered["contract_digest"] = "f" * 64
    with pytest.raises(DispatchContractError, match="does not match"):
        validate_dispatch_contract(tampered)


def test_contract_accepts_workspace_snapshot_and_binds_it_into_contract_digest():
    data = valid_contract()
    data["workspace"] = {
        "artifact_digest": "c" * 64,
        "manifest_digest": "d" * 64,
        "archive_size_bytes": 4096,
        "file_count": 3,
        "uncompressed_size_bytes": 2048,
        "source_revision": "a" * 40,
        "source_repository": "Ahmeddakhli/TransitX",
    }

    normalized = validate_dispatch_contract(data)
    assert normalized["workspace"] == data["workspace"]

    changed = valid_contract()
    changed["workspace"] = dict(data["workspace"], artifact_digest="e" * 64)
    assert validate_dispatch_contract(changed)["contract_digest"] != normalized["contract_digest"]


@pytest.mark.parametrize(
    "workspace,message",
    [
        (None, "workspace must be an object"),
        (
            {
                "artifact_digest": "c" * 64,
                "manifest_digest": "d" * 64,
                "archive_size_bytes": 4096,
                "file_count": 3,
                "uncompressed_size_bytes": 2048,
                "source_repository": "../TransitX",
            },
            "source_repository",
        ),
        ({}, "workspace must define"),
        (
            {
                "artifact_digest": "z" * 64,
                "manifest_digest": "d" * 64,
                "archive_size_bytes": 4096,
                "file_count": 3,
                "uncompressed_size_bytes": 2048,
            },
            "workspace.artifact_digest",
        ),
        (
            {
                "artifact_digest": "c" * 64,
                "manifest_digest": "d" * 64,
                "archive_size_bytes": True,
                "file_count": 3,
                "uncompressed_size_bytes": 2048,
            },
            "archive_size_bytes",
        ),
        (
            {
                "artifact_digest": "c" * 64,
                "manifest_digest": "d" * 64,
                "archive_size_bytes": 4096,
                "file_count": 20001,
                "uncompressed_size_bytes": 2048,
            },
            "file_count",
        ),
        (
            {
                "artifact_digest": "c" * 64,
                "manifest_digest": "d" * 64,
                "archive_size_bytes": 4096,
                "file_count": 3,
                "uncompressed_size_bytes": 100 * 1024 * 1024 + 1,
            },
            "uncompressed_size_bytes",
        ),
        (
            {
                "artifact_digest": "c" * 64,
                "manifest_digest": "d" * 64,
                "archive_size_bytes": 4096,
                "file_count": 3,
                "uncompressed_size_bytes": 2048,
                "unexpected": "field",
            },
            "unknown workspace descriptor fields",
        ),

        (
            {
                "artifact_digest": "c" * 64,
                "manifest_digest": "d" * 64,
                "archive_size_bytes": 4096,
                "file_count": 3,
                "uncompressed_size_bytes": 2048,
                "source_revision": "not-a-commit",
            },
            "source_revision",
        ),
    ],
)
def test_contract_rejects_invalid_workspace_descriptor(workspace, message):
    data = valid_contract()
    data["workspace"] = workspace
    with pytest.raises(DispatchContractError, match=message):
        validate_dispatch_contract(data)
