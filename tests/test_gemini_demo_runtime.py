import hashlib
import json
import sys
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.gemini_demo_runtime import (
    DEMO_PROJECT_ID,
    TARGET_RELATIVE,
    TESTS_RELATIVE,
    ExperimentalGeminiDemoRuntime,
)
from software_factory.runtime import RuntimeNotQualified


ORIGINAL = b'"""demo"""\n\ndef greet(name: str) -> str:\n    return f"Hello, {name}!"\n'
REPLACEMENT = '"""demo"""\n\ndef greet(name: str) -> str:\n    return f"Hello, {name.strip()}!"\n'


def make_runtime(tmp_path, *, enabled=True):
    root = tmp_path / "repo"
    target = root / TARGET_RELATIVE
    target.parent.mkdir(parents=True)
    target.write_bytes(ORIGINAL)
    (root / TESTS_RELATIVE).mkdir(parents=True)
    store = ArtifactStore(tmp_path / "artifacts")
    replacement_bytes = REPLACEMENT.encode("utf-8")
    patch = {
        "schema_version": 1,
        "target": TARGET_RELATIVE,
        "original_sha256": hashlib.sha256(ORIGINAL).hexdigest(),
        "replacement_sha256": hashlib.sha256(replacement_bytes).hexdigest(),
        "replacement_utf8": REPLACEMENT,
    }
    artifact = store.put_bytes(json.dumps(
        patch, sort_keys=True, separators=(",", ":")
    ).encode("utf-8"))
    runtime = ExperimentalGeminiDemoRuntime(
        store, enabled=enabled, demo_root=root
    )
    return runtime, target, artifact["digest"]


def make_contract(digest):
    return {
        "project_id": DEMO_PROJECT_ID,
        "work_item_id": "00000000-0000-4000-8000-000000000001",
        "worker_id": "gemini-demo-worker",
        "role": "implementer",
        "task_digest": digest,
        "capabilities": {
            "filesystem": {
                "read_paths": [TESTS_RELATIVE],
                "write_paths": [TARGET_RELATIVE],
            },
            "process": {
                "allowed_argv": [[sys.executable, "-m", "pytest", "-q", TESTS_RELATIVE]],
                "max_processes": 1,
            },
            "network": "deny",
            "model": "none",
            "git": "none",
            "deployment": "none",
        },
    }


def test_runtime_is_disabled_without_explicit_demo_mode(tmp_path):
    runtime, _, digest = make_runtime(tmp_path, enabled=False)

    with pytest.raises(RuntimeNotQualified, match="demo-mode flag"):
        runtime.execute(make_contract(digest))


def test_runtime_applies_only_staged_patch_and_runs_fixed_tests(tmp_path, monkeypatch):
    runtime, target, digest = make_runtime(tmp_path)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return CompletedProcess(argv, 0, stdout="2 passed\n", stderr="")

    monkeypatch.setattr("software_factory.gemini_demo_runtime.subprocess.run", fake_run)
    result = runtime.execute(make_contract(digest))

    assert result.exit_code == 0
    assert result.stdout == "2 passed\n"
    assert target.read_text(encoding="utf-8") == REPLACEMENT
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == [sys.executable, "-m", "pytest", "-q", TESTS_RELATIVE]
    assert kwargs["shell"] is False
    assert "GEMINI_API_KEY" not in kwargs["env"]
    assert result.artifacts == (digest,)
    assert runtime.runtime_name == "experimental_unisolated"


def test_test_failure_restores_original_bytes(tmp_path, monkeypatch):
    runtime, target, digest = make_runtime(tmp_path)
    monkeypatch.setattr(
        "software_factory.gemini_demo_runtime.subprocess.run",
        lambda argv, **kwargs: CompletedProcess(argv, 1, stdout="", stderr="failed"),
    )

    result = runtime.execute(make_contract(digest))

    assert result.exit_code == 1
    assert target.read_bytes() == ORIGINAL


def test_test_timeout_restores_original_bytes(tmp_path, monkeypatch):
    runtime, target, digest = make_runtime(tmp_path)

    def timeout(argv, **kwargs):
        raise TimeoutExpired(argv, 90, output=b"partial output")

    monkeypatch.setattr("software_factory.gemini_demo_runtime.subprocess.run", timeout)
    result = runtime.execute(make_contract(digest))

    assert result.exit_code == 124
    assert "timed out" in result.stderr
    assert target.read_bytes() == ORIGINAL


@pytest.mark.parametrize(
    "override, message",
    [
        ({"project_id": "production"}, "gemini-demo"),
        ({"capabilities": {"network": "allow"}}, "capabilities"),
    ],
)
def test_runtime_rejects_wrong_project_or_missing_policy(tmp_path, override, message):
    runtime, _, digest = make_runtime(tmp_path)
    contract = make_contract(digest)
    contract.update(override)

    with pytest.raises(ValueError, match=message):
        runtime.execute(contract)


def test_runtime_rejects_dispatch_with_extra_write_paths(tmp_path):
    runtime, _, digest = make_runtime(tmp_path)
    contract = make_contract(digest)
    contract["capabilities"]["filesystem"]["write_paths"] = [
        TARGET_RELATIVE, "src/software_factory"
    ]

    with pytest.raises(ValueError, match="exactly the demo target"):
        runtime.execute(contract)


def test_runtime_rejects_changed_target_before_apply(tmp_path):
    runtime, target, digest = make_runtime(tmp_path)
    target.write_bytes(b"changed after patch staging")

    with pytest.raises(ValueError, match="changed after patch staging"):
        runtime.execute(make_contract(digest))


def test_runtime_rejects_symlink_target(tmp_path):
    runtime, target, digest = make_runtime(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_bytes(ORIGINAL)
    target.unlink()
    target.symlink_to(outside)

    with pytest.raises(ValueError, match="symlink"):
        runtime.execute(make_contract(digest))



def test_runtime_rejects_artifact_with_import_or_extra_code(tmp_path):
    runtime, target, _ = make_runtime(tmp_path)
    malicious = "import os\n\ndef greet(name: str) -> str:\n    return f\"Hello, {name.strip()}!\"\n"
    malicious_bytes = malicious.encode("utf-8")
    patch = {
        "schema_version": 1,
        "target": TARGET_RELATIVE,
        "original_sha256": hashlib.sha256(ORIGINAL).hexdigest(),
        "replacement_sha256": hashlib.sha256(malicious_bytes).hexdigest(),
        "replacement_utf8": malicious,
    }
    artifact = runtime.artifact_store.put_bytes(json.dumps(
        patch, sort_keys=True, separators=(",", ":")
    ).encode("utf-8"))

    with pytest.raises(ValueError, match="only the greet function"):
        runtime.execute(make_contract(artifact["digest"]))

    assert target.read_bytes() == ORIGINAL
