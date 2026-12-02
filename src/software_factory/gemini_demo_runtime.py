"""Explicitly unisolated runtime for the fixed Gemini toy demo only.

This adapter is experimental execution, not a qualified sandbox. It must never
be registered as LocalSandboxRuntime or used for real projects.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

from software_factory.artifacts import ArtifactStore, ArtifactError
from software_factory.runtime import ExecutionResult, RuntimeNotQualified

DEMO_PROJECT_ID = "gemini-demo"
DEMO_WORKER_ID = "gemini-demo-worker"
TARGET_RELATIVE = "examples/gemini_worker_demo/src/demo_app.py"
TESTS_RELATIVE = "examples/gemini_worker_demo/tests"
MAX_PATCH_BYTES = 64 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
TEST_TIMEOUT_SECONDS = 90


class ExperimentalGeminiDemoRuntime:
    """Apply one digest-bound patch and run only the fixed demo pytest suite."""

    runtime_name = "experimental_unisolated"

    def __init__(
        self,
        artifact_store: ArtifactStore,
        *,
        enabled: bool = False,
        demo_root: str | Path | None = None,
    ) -> None:
        if not isinstance(artifact_store, ArtifactStore):
            raise ValueError("artifact_store must be an ArtifactStore")
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        self.artifact_store = artifact_store
        self.enabled = enabled
        # demo_root injection exists for deterministic tests; production defaults
        # to this repository checkout containing the fixed demo paths.
        self.demo_root = (
            Path(demo_root).expanduser().resolve()
            if demo_root is not None
            else Path(__file__).resolve().parents[2]
        )

    def assert_qualified(self) -> None:
        """Assert explicit demo-mode opt-in; this is not G-A qualification."""
        if not self.enabled:
            raise RuntimeNotQualified(
                "ExperimentalGeminiDemoRuntime is disabled; set the explicit "
                "demo-mode flag. This runtime remains experimental_unisolated."
            )
        if not self.demo_root.is_dir():
            raise RuntimeNotQualified("Gemini demo repository root is unavailable")

    def execute(
        self,
        contract: dict[str, Any],
        *,
        fixture_id: str | None = None,
    ) -> ExecutionResult:
        self.assert_qualified()
        if fixture_id is not None:
            raise ValueError("experimental Gemini runtime does not accept fixture IDs")
        if not isinstance(contract, dict) or contract.get("project_id") != DEMO_PROJECT_ID:
            raise ValueError("runtime accepts only the fixed gemini-demo project")
        if (
            contract.get("role") != "implementer"
            or contract.get("worker_id") != DEMO_WORKER_ID
            or not isinstance(contract.get("work_item_id"), str)
            or "workspace" in contract
        ):
            raise ValueError("dispatch identity or workspace is outside the demo allowlist")
        capabilities = contract.get("capabilities")
        if not isinstance(capabilities, dict):
            raise ValueError("dispatch capabilities are required")
        if (
            capabilities.get("network") != "deny"
            or capabilities.get("model") != "none"
            or capabilities.get("git") != "none"
            or capabilities.get("deployment") != "none"
        ):
            raise ValueError("dispatch capabilities exceed the demo Worker policy")
        filesystem = capabilities.get("filesystem")
        if not isinstance(filesystem, dict) or filesystem.get("write_paths") != [TARGET_RELATIVE]:
            raise ValueError("dispatch must allow writes to exactly the demo target")
        process = capabilities.get("process")
        if not isinstance(process, dict):
            raise ValueError("dispatch process capabilities are required")
        expected_argv = [sys.executable, "-m", "pytest", "-q", TESTS_RELATIVE]
        if (
            process.get("allowed_argv") != [expected_argv]
            or process.get("max_processes") != 1
        ):
            raise ValueError("dispatch must allow only the fixed demo pytest command")

        patch_digest = contract.get("task_digest")
        if not isinstance(patch_digest, str) or len(patch_digest) != 64:
            raise ValueError("task_digest must identify the staged patch artifact")
        try:
            artifact = self.artifact_store.get_bytes(patch_digest)
        except ArtifactError as error:
            raise ValueError("staged Gemini patch artifact is unavailable") from error
        try:
            patch = json.loads(artifact.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("staged Gemini patch artifact is invalid JSON") from None
        if not isinstance(patch, dict) or set(patch) != {
            "schema_version", "target", "original_sha256",
            "replacement_sha256", "replacement_utf8",
        }:
            raise ValueError("staged Gemini patch artifact has an invalid schema")
        if patch["schema_version"] != 1 or patch["target"] != TARGET_RELATIVE:
            raise ValueError("staged patch target is not the fixed demo source")
        replacement = patch["replacement_utf8"]
        if not isinstance(replacement, str) or not replacement.strip():
            raise ValueError("staged replacement must be non-empty UTF-8 text")
        replacement_bytes = replacement.encode("utf-8")
        if len(replacement_bytes) > MAX_PATCH_BYTES:
            raise ValueError("staged replacement exceeds the size limit")
        if hashlib.sha256(replacement_bytes).hexdigest() != patch["replacement_sha256"]:
            raise ValueError("staged replacement digest mismatch")
        try:
            ast.parse(replacement)
        except SyntaxError:
            raise ValueError("staged replacement is not valid Python syntax") from None

        target = self.demo_root / TARGET_RELATIVE
        parent = target.parent
        if parent.is_symlink() or not parent.is_dir() or not parent.resolve().is_relative_to(self.demo_root):
            raise ValueError("demo target directory is unsafe")
        if target.is_symlink() or not target.is_file():
            raise ValueError("demo target must be a regular, non-symlink file")
        original = target.read_bytes()
        if hashlib.sha256(original).hexdigest() != patch["original_sha256"]:
            raise ValueError("demo target changed after patch staging")
        if original == replacement_bytes:
            raise ValueError("staged replacement does not change the demo target")

        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=".demo_app.", suffix=".tmp",
                dir=parent, delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(replacement_bytes)
                temporary.flush()
                os.fsync(temporary.fileno())
            if target.is_symlink() or parent.is_symlink():
                raise ValueError("demo target changed to a symlink before replacement")
            os.replace(temporary_path, target)
            temporary_path = None
            try:
                allowed_env = {
                    key: value for key, value in os.environ.items()
                    if key in {"PATH", "HOME", "TMP", "TEMP", "SYSTEMROOT", "WINDIR"}
                }
                result = subprocess.run(
                    expected_argv,
                    cwd=self.demo_root,
                    env=allowed_env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=TEST_TIMEOUT_SECONDS,
                    check=False,
                    shell=False,
                )
                stdout = result.stdout[-MAX_OUTPUT_BYTES:]
                stderr = result.stderr[-MAX_OUTPUT_BYTES:]
                if result.returncode != 0:
                    target.write_bytes(original)
                return ExecutionResult(
                    exit_code=result.returncode,
                    stdout=stdout,
                    stderr=stderr,
                    artifacts=(patch_digest,),
                )
            except subprocess.TimeoutExpired as error:
                target.write_bytes(original)
                stdout = _bounded_text(error.stdout)
                stderr = _bounded_text(error.stderr)
                return ExecutionResult(
                    exit_code=124,
                    stdout=stdout,
                    stderr=(stderr + "\nDemo tests timed out; original source restored.")[-MAX_OUTPUT_BYTES:],
                    artifacts=(patch_digest,),
                )
            except BaseException:
                target.write_bytes(original)
                raise
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)


def _bounded_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return ""
    return value[-MAX_OUTPUT_BYTES:]
