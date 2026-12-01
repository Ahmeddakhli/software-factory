import json

import pytest

from software_factory.github_checks import GitHubActionsChecksRuntime, GitHubChecksError
from software_factory.github_source import GitHubHttpResponse


COMMIT = "a" * 40
TOKEN = "ghs_checks_read_token_123456789"


class FakeTokenProvider:
    def __init__(self):
        self.repositories = []

    def get_token(self, repository):
        self.repositories.append(repository)
        return TOKEN


class FakeChecksTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def get(self, url, *, headers, timeout):
        self.requests.append((url, headers, timeout))
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return response


def check(name, *, status="completed", conclusion="success", run_id=1, sha=COMMIT, app="github-actions"):
    return {
        "id": run_id,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "head_sha": sha,
        "app": {"slug": app},
    }


def response(*checks):
    return GitHubHttpResponse(
        200,
        {},
        json.dumps({"total_count": len(checks), "check_runs": list(checks)}).encode(),
    )


def contract(**overrides):
    value = {
        "repository": "Ahmeddakhli/TransitX",
        "source_revision": COMMIT,
        "required_checks": ["CI", "PHPUnit"],
        "timeout_seconds": 10,
        "poll_interval_seconds": 2,
    }
    value.update(overrides)
    return value


def make_runtime(responses, *, now=None, timeout=10):
    tokens = FakeTokenProvider()
    transport = FakeChecksTransport(responses)
    clock_value = [0.0 if now is None else now]

    def clock():
        return clock_value[0]

    def sleep(seconds):
        clock_value[0] += seconds

    runtime = GitHubActionsChecksRuntime(
        tokens,
        allowed_repositories={"Ahmeddakhli/TransitX"},
        transport=transport,
        timeout_seconds=timeout,
        poll_interval_seconds=2,
        clock=clock,
        sleep=sleep,
    )
    return runtime, tokens, transport, clock_value


def test_github_actions_checks_runtime_waits_for_all_required_checks():
    runtime, tokens, transport, _ = make_runtime([
        response(check("CI", status="in_progress", conclusion=None)),
        response(check("CI"), check("PHPUnit")),
    ])
    result = runtime.execute(contract())

    assert result.exit_code == 0
    assert "all_required_github_actions_checks_succeeded" in result.stdout
    assert tokens.repositories == ["Ahmeddakhli/TransitX"]
    assert len(transport.requests) == 2
    url, headers, timeout = transport.requests[0]
    assert f"/commits/{COMMIT}/check-runs?per_page=100" in url
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert timeout == 15
    assert TOKEN not in result.stdout


def test_github_actions_checks_runtime_fails_immediately_on_failed_check():
    runtime, _, _, _ = make_runtime([
        response(check("CI"), check("PHPUnit", conclusion="failure")),
    ])
    result = runtime.execute(contract())
    assert result.exit_code == 1
    assert "PHPUnit" in result.stderr
    assert "failure" in result.stderr


def test_github_actions_checks_runtime_times_out_when_required_check_is_missing():
    runtime, _, transport, clock_value = make_runtime(
        [response()],
        timeout=3,
    )
    result = runtime.execute(contract(timeout_seconds=3))
    assert result.exit_code == 124
    assert "timed_out_waiting_for_github_actions" in result.stderr
    assert clock_value[0] == 3
    assert len(transport.requests) == 3


def test_github_actions_checks_runtime_requires_github_actions_app_and_exact_commit():
    runtime, _, _, _ = make_runtime([
        response(
            check("CI", app="third-party-app"),
            check("PHPUnit", sha="b" * 40),
        ),
    ], timeout=1)
    result = runtime.execute(contract(timeout_seconds=1))
    assert result.exit_code == 124
    assert "CI" in result.stderr
    assert "PHPUnit" in result.stderr


def test_github_actions_checks_runtime_rejects_repository_outside_allowlist():
    runtime, tokens, _, _ = make_runtime([response()])
    with pytest.raises(GitHubChecksError, match="allowlist"):
        runtime.execute(contract(repository="other-owner/repo"))
    assert tokens.repositories == []


@pytest.mark.parametrize(
    "changes",
    [
        {"source_revision": "main"},
        {"required_checks": []},
        {"required_checks": ["CI", "CI"]},
        {"timeout_seconds": True},
        {"poll_interval_seconds": 0},
        {"unexpected": "field"},
    ],
)
def test_github_actions_checks_runtime_rejects_invalid_contract(changes):
    runtime, _, _, _ = make_runtime([response()])
    with pytest.raises(GitHubChecksError):
        runtime.execute(contract(**changes))


def test_github_actions_checks_runtime_rejects_partial_check_run_pages():
    payload = {"total_count": 101, "check_runs": []}
    runtime, _, _, _ = make_runtime([
        GitHubHttpResponse(200, {}, json.dumps(payload).encode())
    ])
    with pytest.raises(GitHubChecksError, match="more than 100"):
        runtime.execute(contract())


def test_github_actions_checks_runtime_rejects_non_200_api_responses():
    runtime, _, _, _ = make_runtime([
        GitHubHttpResponse(403, {}, b"forbidden")
    ])
    with pytest.raises(GitHubChecksError, match="HTTP 403"):
        runtime.execute(contract())


def test_github_checks_cli_uses_checks_only_token_and_returns_verification_result(
    monkeypatch, capsys
):
    from software_factory import cli
    from software_factory.runtime import ExecutionResult

    seen = {}
    def fake_from_environment(cls, **kwargs):
        seen["permissions"] = kwargs["requested_permissions"]
        return object()

    monkeypatch.setattr(
        cli.GitHubAppInstallationTokenProvider,
        "from_environment",
        classmethod(fake_from_environment),
    )

    class FakeRuntime:
        def __init__(self, token_provider, *, allowed_repositories, timeout_seconds, poll_interval_seconds):
            seen["allowlist"] = allowed_repositories
            seen["timeout"] = timeout_seconds
            seen["interval"] = poll_interval_seconds

        def execute(self, contract):
            seen["contract"] = contract
            return ExecutionResult(0, stdout="checks passed", stderr="")

    monkeypatch.setattr(cli, "GitHubActionsChecksRuntime", FakeRuntime)
    result = cli.main([
        "github", "checks",
        "--repository", "Ahmeddakhli/TransitX",
        "--commit", COMMIT,
        "--required-check", "CI",
        "--required-check", "PHPUnit",
        "--allowed-repository", "Ahmeddakhli/TransitX",
    ])

    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["exit_code"] == 0
    assert output["project_code_executed_by_factory"] is False
    assert seen["permissions"] == {"checks": "read"}
    assert seen["allowlist"] == {"Ahmeddakhli/TransitX"}
    assert seen["contract"]["required_checks"] == ["CI", "PHPUnit"]
