from __future__ import annotations

import json

from software_factory.cli import main


def _scaffold(root):
    templates = root / ".specify" / "templates"
    templates.mkdir(parents=True)
    (templates / "spec-template.md").write_text("# Feature specification\n", encoding="utf-8")


def test_spec_kit_cli_inventories_and_verifies_without_execution(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "scaffold"
    root.mkdir()
    _scaffold(root)
    output = tmp_path / "inventory.json"

    assert main(["spec-kit", "inventory", "--root", "scaffold", "--output", "inventory.json"]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["file_count"] == 1
    assert report["adoption"] == "disabled_review_required"
    assert report["execution_performed"] is False
    assert report["network_requests_performed"] is False
    assert "inventory_file" in capsys.readouterr().out

    assert main(["spec-kit", "verify", "--root", "scaffold", "--manifest", "inventory.json"]) == 0
    assert json.loads(capsys.readouterr().out)["valid"] is True


def test_spec_kit_cli_verification_returns_nonzero_on_drift(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "scaffold"
    root.mkdir()
    _scaffold(root)

    assert main(["spec-kit", "inventory", "--root", "scaffold", "--output", "inventory.json"]) == 0
    capsys.readouterr()
    (root / ".specify" / "templates" / "spec-template.md").write_text("# Modified\n", encoding="utf-8")

    assert main(["spec-kit", "verify", "--root", "scaffold", "--manifest", "inventory.json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["valid"] is False
    assert result["execution_performed"] is False
