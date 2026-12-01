"""Read-only GitHub Actions check-run verifier for trusted project repositories.

This adapter observes repository-owned CI; it does not trigger workflows or
execute project code in the Factory process. It is verification, not a sandbox.
"""
from __future__ import annotations

import json
import re
import time
from typing import Callable

from software_factory.github_source import (
    GitHubApiTransport,
    GitHubInstallationTokenProvider,
    UrllibGitHubApiTransport,
    normalize_github_repository,
)
from software_factory.runtime import ExecutionResult, RuntimeNotQualified

_COMMIT_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_CHECK_NAME = re.compile(r"^[A-Za-z0-9 _./:@+()\[\]-]{1,120}$")
_MAX_CHECK_RESPONSE_BYTES = 1024 * 1024


class GitHubChecksError(RuntimeError):
    """Raised when GitHub CI evidence cannot be safely retrieved or interpreted."""


class GitHubActionsChecksRuntime:
    """Wait for an explicit set of successful GitHub Actions checks on one commit."""

    runtime_name = "github-actions-checks"

    def __init__(
        self,
        token_provider: GitHubInstallationTokenProvider,
        *,
        allowed_repositories: set[str] | tuple[str, ...] | list[str],
        transport: GitHubApiTransport | None = None,
        timeout_seconds: int = 900,
        poll_interval_seconds: int = 5,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if token_provider is None or not hasattr(token_provider, "get_token"):
            raise ValueError("a read-only GitHub App token provider is required")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 1800:
            raise ValueError("timeout_seconds must be between 1 and 1800")
        if type(poll_interval_seconds) is not int or not 1 <= poll_interval_seconds <= 30:
            raise ValueError("poll_interval_seconds must be between 1 and 30")
        self.allowed_repositories = {
            normalize_github_repository(item).lower() for item in allowed_repositories
        }
        if not self.allowed_repositories:
            raise ValueError("allowed_repositories must not be empty")
        self.token_provider = token_provider
        self.transport = transport or UrllibGitHubApiTransport()
        self.timeout_seconds = timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.clock = clock
        self.sleep = sleep

    def assert_qualified(self) -> None:
        if not callable(getattr(self.transport, "get", None)):
            raise RuntimeNotQualified("GitHub checks runtime requires a no-redirect GET transport")
        if not callable(getattr(self.token_provider, "get_token", None)):
            raise RuntimeNotQualified("GitHub checks runtime requires an installation token provider")
        if not self.allowed_repositories:
            raise RuntimeNotQualified("GitHub checks runtime has no repository allowlist")

    def execute(
        self,
        contract: dict,
        *,
        fixture_id: str | None = None,
    ) -> ExecutionResult:
        self.assert_qualified()
        if fixture_id is not None:
            raise GitHubChecksError("fixture_id is not supported by GitHub checks verification")
        if not isinstance(contract, dict) or set(contract) != {
            "repository", "source_revision", "required_checks",
            "timeout_seconds", "poll_interval_seconds",
        }:
            raise GitHubChecksError("GitHub checks contract has missing or unknown fields")

        repository = normalize_github_repository(contract["repository"])
        if repository.lower() not in self.allowed_repositories:
            raise GitHubChecksError("repository is not in the configured GitHub checks allowlist")
        commit_sha = contract["source_revision"]
        if not isinstance(commit_sha, str) or not _COMMIT_SHA.fullmatch(commit_sha):
            raise GitHubChecksError("source_revision must be an immutable lowercase Git commit SHA")
        required = contract["required_checks"]
        if (
            not isinstance(required, list)
            or not 1 <= len(required) <= 20
            or any(not isinstance(name, str) or not _CHECK_NAME.fullmatch(name) for name in required)
            or len(set(required)) != len(required)
        ):
            raise GitHubChecksError("required_checks must contain 1-20 unique safe check names")
        timeout = contract["timeout_seconds"]
        interval = contract["poll_interval_seconds"]
        if type(timeout) is not int or not 1 <= timeout <= min(1800, self.timeout_seconds):
            raise GitHubChecksError("timeout_seconds exceeds the configured verification limit")
        if type(interval) is not int or not 1 <= interval <= min(30, self.poll_interval_seconds):
            raise GitHubChecksError("poll_interval_seconds exceeds the configured limit")

        token = self.token_provider.get_token(repository)
        if not isinstance(token, str) or not token:
            raise GitHubChecksError("GitHub App token provider returned an empty token")
        owner, repo_name = repository.split("/", 1)
        url = (
            f"https://api.github.com/repos/{owner}/{repo_name}/commits/{commit_sha}"
            "/check-runs?per_page=100"
        )
        deadline = self.clock() + timeout
        last_state: dict[str, dict] = {}

        while True:
            response = self.transport.get(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "software-factory",
                },
                timeout=15,
            )
            if response.status != 200:
                raise GitHubChecksError(
                    f"GitHub check-runs API returned HTTP {response.status}"
                )
            if len(response.body) > _MAX_CHECK_RESPONSE_BYTES:
                raise GitHubChecksError("GitHub check-runs response exceeds 1 MiB")
            try:
                payload = json.loads(response.body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise GitHubChecksError("GitHub check-runs response is invalid JSON") from error
            if (
                not isinstance(payload, dict)
                or type(payload.get("total_count")) is not int
                or not isinstance(payload.get("check_runs"), list)
            ):
                raise GitHubChecksError("GitHub check-runs response has an invalid shape")
            if payload["total_count"] > 100:
                raise GitHubChecksError("commit has more than 100 check runs; refusing partial verification")

            failed: dict[str, dict] = {}
            pending: list[str] = []
            last_state = {}
            for name in required:
                matching = [
                    item for item in payload["check_runs"]
                    if isinstance(item, dict)
                    and item.get("name") == name
                    and item.get("head_sha") == commit_sha
                    and isinstance(item.get("app"), dict)
                    and item["app"].get("slug") == "github-actions"
                ]
                if not matching:
                    pending.append(name)
                    continue
                latest = max(
                    matching,
                    key=lambda item: item.get("id", 0) if type(item.get("id")) is int else 0,
                )
                last_state[name] = {
                    "status": latest.get("status"),
                    "conclusion": latest.get("conclusion"),
                    "check_run_id": latest.get("id"),
                }
                if latest.get("status") != "completed":
                    pending.append(name)
                elif latest.get("conclusion") != "success":
                    failed[name] = last_state[name]

            if failed:
                return ExecutionResult(
                    exit_code=1,
                    stderr=json.dumps(
                        {"repository": repository, "source_revision": commit_sha, "failed_checks": failed},
                        sort_keys=True,
                    ),
                )
            if not pending:
                return ExecutionResult(
                    exit_code=0,
                    stdout=json.dumps(
                        {
                            "repository": repository,
                            "source_revision": commit_sha,
                            "required_checks": last_state,
                            "verification": "all_required_github_actions_checks_succeeded",
                            "project_code_executed_by_factory": False,
                        },
                        sort_keys=True,
                    ),
                )

            remaining = deadline - self.clock()
            if remaining <= 0:
                return ExecutionResult(
                    exit_code=124,
                    stderr=json.dumps(
                        {
                            "repository": repository,
                            "source_revision": commit_sha,
                            "pending_checks": pending,
                            "last_observed": last_state,
                            "verification": "timed_out_waiting_for_github_actions",
                        },
                        sort_keys=True,
                    ),
                )
            self.sleep(min(interval, remaining))
