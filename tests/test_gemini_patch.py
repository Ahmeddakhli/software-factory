import hashlib
import json

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.gemini_demo_runtime import TARGET_RELATIVE
from software_factory.gemini_patch import GeminiPatchError, stage_demo_patch


ORIGINAL = b'def greet(name: str) -> str:\n    return f"Hello, {name}!"\n'
REPLACEMENT = 'def greet(name: str) -> str:\n    return f"Hello, {name.strip()}!"\n'


def test_stage_demo_patch_writes_content_addressed_review_artifact(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts")

    result = stage_demo_patch(
        store,
        original=ORIGINAL,
        replacement=REPLACEMENT,
    )

    artifact = store.get_bytes(result["artifact_digest"])
    patch = json.loads(artifact.decode("utf-8"))
    assert result["target"] == TARGET_RELATIVE
    assert patch["target"] == TARGET_RELATIVE
    assert patch["original_sha256"] == hashlib.sha256(ORIGINAL).hexdigest()
    assert patch["replacement_sha256"] == hashlib.sha256(REPLACEMENT.encode()).hexdigest()
    assert patch["replacement_utf8"] == REPLACEMENT


@pytest.mark.parametrize(
    "original, replacement, message",
    [
        (b"", REPLACEMENT, "original demo source"),
        (ORIGINAL, "", "non-empty"),
        (ORIGINAL, ORIGINAL.decode(), "does not change"),
        (ORIGINAL, "def broken(:\n", "valid Python syntax"),
        (ORIGINAL, "x" * (64 * 1024 + 1), "size limit"),
    ],
)
def test_stage_demo_patch_rejects_invalid_replacements(
    tmp_path, original, replacement, message
):
    store = ArtifactStore(tmp_path / "artifacts")
    with pytest.raises(GeminiPatchError, match=message):
        stage_demo_patch(
            store,
            original=original,
            replacement=replacement,
        )



def test_stage_demo_patch_rejects_imports_and_extra_functions(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts")
    malicious = "import os\n\ndef greet(name: str) -> str:\n    return f\"Hello, {name.strip()}!\"\n"
    extra_function = (
        "def greet(name: str) -> str:\n"
        "    return f\"Hello, {name.strip()}!\"\n\n"
        "def run_payload():\n"
        "    return None\n"
    )

    with pytest.raises(GeminiPatchError, match="only the greet function"):
        stage_demo_patch(store, original=ORIGINAL, replacement=malicious)
    with pytest.raises(GeminiPatchError, match="only the greet function"):
        stage_demo_patch(store, original=ORIGINAL, replacement=extra_function)
