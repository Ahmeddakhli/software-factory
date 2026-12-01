import json

import pytest

from software_factory.policy import PolicyError, load_policy, normalize_policy, resolve_policy


def fully_granted(action="worker.execute"):
    return {
        "factory": {"allow": [action], "deny": []},
        "project": {"allow": [action], "deny": []},
        "role": {"allow": [action], "deny": []},
        "task": {"allow": [action], "deny": []},
        "environment": {"allow": [action], "deny": []},
        "skill": {"allow": [], "deny": []},
    }


def test_policy_all_required_layers_must_grant():
    result = resolve_policy(fully_granted(), "worker.execute")

    assert result["decision"] == "allow"
    assert result["reason_code"] == "all_required_layers_granted"
    assert result["missing_grants"] == []
    assert result["denied_by"] == []
    assert len(result["policy_digest"]) == 64


def test_missing_grant_in_any_layer_defaults_to_deny():
    policy = fully_granted()
    policy["task"]["allow"] = []

    result = resolve_policy(policy, "worker.execute")

    assert result["decision"] == "deny"
    assert result["reason_code"] == "missing_grant"
    assert result["missing_grants"] == ["task"]


def test_explicit_deny_wins_over_all_allow_grants():
    policy = fully_granted()
    policy["skill"]["deny"] = ["worker.execute"]

    result = resolve_policy(policy, "worker.execute")

    assert result["decision"] == "deny"
    assert result["reason_code"] == "explicit_deny"
    assert result["denied_by"] == ["skill"]


def test_skill_cannot_grant_permissions():
    policy = fully_granted()
    policy["skill"]["allow"] = ["worker.execute"]

    with pytest.raises(PolicyError, match="skills cannot grant"):
        resolve_policy(policy, "worker.execute")


def test_absent_layers_are_empty_and_fail_closed():
    result = resolve_policy({}, "worker.execute")

    assert result["decision"] == "deny"
    assert result["missing_grants"] == [
        "factory", "project", "role", "task", "environment"
    ]


def test_policy_rejects_unknown_layers_and_rules():
    with pytest.raises(PolicyError, match="unknown policy layers"):
        normalize_policy({"host": {"allow": ["worker.execute"]}})

    with pytest.raises(PolicyError, match="unknown rules"):
        normalize_policy({"factory": {"allow": ["worker.execute"], "maybe": []}})


def test_policy_rejects_wildcards_and_invalid_action_identifiers():
    policy = fully_granted()
    policy["project"]["allow"] = ["worker.*"]

    with pytest.raises(PolicyError, match="invalid exact action"):
        resolve_policy(policy, "worker.execute")

    with pytest.raises(PolicyError, match="valid exact action"):
        resolve_policy(fully_granted(), "*")


def test_policy_digest_is_stable_for_equivalent_documents():
    first = fully_granted()
    second = fully_granted()
    second["factory"]["allow"] = ["worker.execute", "worker.execute"]

    assert resolve_policy(first, "worker.execute")["policy_digest"] == resolve_policy(
        second, "worker.execute"
    )["policy_digest"]


def test_load_policy_reads_and_validates_json(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(fully_granted()), encoding="utf-8")

    loaded = load_policy(path)
    assert resolve_policy(loaded, "worker.execute")["decision"] == "allow"


def test_load_policy_rejects_invalid_json(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(PolicyError, match="invalid JSON"):
        load_policy(path)
