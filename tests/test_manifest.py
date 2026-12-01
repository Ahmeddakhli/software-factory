import json

import pytest

from software_factory.manifest import ManifestError, load_manifest, validate_manifest


def valid_manifest():
    return {
        "schema_version": 1,
        "project_id": "transitx",
        "name": "TransitX",
        "repository": {
            "provider": "github",
            "owner": "Ahmeddakhli",
            "name": "TransitX",
            "default_branch": "main",
            "visibility": "public",
        },
        "workspace": {"root": None},
        "stack": {"language": None, "runtime": None},
        "commands": {"build": [], "test": [], "lint": []},
        "policy": {"network": "deny", "secrets": "none", "protected_paths": [".git", ".github/workflows"]},
        "discovery": {"source_state": "empty", "notes": "Repository has no commits or files; stack and commands are unknown."},
    }


def test_valid_empty_repository_manifest_preserves_unknowns():
    result = validate_manifest(valid_manifest())

    assert result["repository"]["default_branch"] == "main"
    assert result["workspace"]["root"] is None
    assert result["stack"] == {"language": None, "runtime": None}
    assert result["commands"] == {"build": [], "lint": [], "test": []}
    assert result["discovery"]["source_state"] == "empty"


def test_manifest_rejects_boolean_schema_version():
    data = valid_manifest()
    data["schema_version"] = True

    with pytest.raises(ManifestError, match="unsupported schema_version"):
        validate_manifest(data)


def test_manifest_rejects_non_string_enum_values():
    data = valid_manifest()
    data["repository"]["visibility"] = []

    with pytest.raises(ManifestError, match="visibility must be"):
        validate_manifest(data)


def test_manifest_rejects_windows_drive_paths():
    data = valid_manifest()
    data["workspace"]["root"] = "C:/workspace"

    with pytest.raises(ManifestError, match="relative POSIX path"):
        validate_manifest(data)


def test_manifest_rejects_unknown_fields():
    data = valid_manifest()
    data["run_this"] = "echo unsafe"

    with pytest.raises(ManifestError, match="unknown manifest fields"):
        validate_manifest(data)


@pytest.mark.parametrize("path", ["/etc/passwd", "../outside", "src/../../outside", "."])
def test_manifest_rejects_unsafe_workspace_paths(path):
    data = valid_manifest()
    data["workspace"]["root"] = path

    with pytest.raises(ManifestError, match="relative path"):
        validate_manifest(data)


def test_manifest_requires_network_deny_and_no_secrets():
    data = valid_manifest()
    data["policy"]["network"] = "allow"

    with pytest.raises(ManifestError, match="network must be 'deny'"):
        validate_manifest(data)


def test_manifest_commands_are_argv_arrays_not_shell_strings():
    data = valid_manifest()
    data["commands"]["test"] = ["pytest && curl example.invalid"]

    with pytest.raises(ManifestError, match="non-empty argv array"):
        validate_manifest(data)


def test_manifest_rejects_empty_command_and_nul_bytes():
    data = valid_manifest()
    data["commands"]["test"] = [[]]
    with pytest.raises(ManifestError, match="non-empty argv array"):
        validate_manifest(data)

    data["commands"]["test"] = [["python", "test.py\x00"]]
    with pytest.raises(ManifestError, match="NUL byte"):
        validate_manifest(data)


def test_manifest_rejects_invalid_project_identifier():
    data = valid_manifest()
    data["project_id"] = "../transitx"

    with pytest.raises(ManifestError, match="lowercase slug"):
        validate_manifest(data)


def test_load_manifest_reads_and_validates_json(tmp_path):
    path = tmp_path / "project.json"
    path.write_text(json.dumps(valid_manifest()), encoding="utf-8")

    assert load_manifest(path)["project_id"] == "transitx"


def test_load_manifest_reports_invalid_json(tmp_path):
    path = tmp_path / "project.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(ManifestError, match="invalid JSON"):
        load_manifest(path)
