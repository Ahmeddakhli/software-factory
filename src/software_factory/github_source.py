"""Read-only GitHub source checkout for immutable Software Factory workspaces.

Only trusted control-plane code handles the short-lived GitHub App token. No
repository code is executed; the checkout is bare and source files are exported
with `git archive` before the secret-filtered snapshot builder runs.
"""
from __future__ import annotations

import base64
import json
import os
import re
import resource
import signal
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from collections import Counter
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol
from urllib.parse import urlsplit

from software_factory.workspace import WorkspaceSnapshot, WorkspaceSnapshotBuilder, WorkspaceSnapshotError

_GIT_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_REPOSITORY_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
_MAX_SOURCE_ARCHIVE_BYTES = 100 * 1024 * 1024
_MAX_SOURCE_FILES = 20_000
_MAX_SOURCE_FILE_BYTES = 10 * 1024 * 1024
_MAX_SOURCE_TOTAL_BYTES = 100 * 1024 * 1024
_MAX_SOURCE_MEMBERS = 40_000
_MAX_GIT_MEMORY_BYTES = 2 * 1024 * 1024 * 1024
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


_GIT_LAUNCHER = (
    "import os, sys\\n"
    "if sys.stdin.buffer.read(1) != b'1':\\n"
    "    raise SystemExit(126)\\n"
    "os.execvpe(sys.argv[1], sys.argv[1:], os.environ)\\n"
)


def _apply_git_resource_limits(pid: int, cpu_seconds: int, max_file_bytes: int) -> None:
    """Apply Linux limits to a gated child before it can exec Git."""
    if not hasattr(resource, "prlimit"):
        raise OSError("resource.prlimit is required for bounded Git execution")
    resource.prlimit(pid, resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
    resource.prlimit(pid, resource.RLIMIT_FSIZE, (max_file_bytes, max_file_bytes))
    resource.prlimit(pid, resource.RLIMIT_AS, (_MAX_GIT_MEMORY_BYTES, _MAX_GIT_MEMORY_BYTES))
    resource.prlimit(pid, resource.RLIMIT_CORE, (0, 0))


def _terminate_git_process_group(process: subprocess.Popen) -> None:
    """Stop Git and every helper process in its dedicated process group."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


class GitHubSourceError(ValueError):
    """Raised when a repository source cannot be fetched or safely snapshotted."""


class GitHubInstallationTokenProvider(Protocol):
    """Supplies short-lived GitHub App installation tokens scoped to one repository."""

    def get_token(self, repository: str) -> str:
        """Return a short-lived read-only installation token for owner/repo."""


@dataclass(frozen=True)
class GitHubHttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


class GitHubApiTransport(Protocol):
    def post(self, url: str, *, headers: dict[str, str], body: bytes, timeout: int) -> GitHubHttpResponse:
        """Make one HTTPS POST without following redirects."""

    def get(self, url: str, *, headers: dict[str, str], timeout: int) -> GitHubHttpResponse:
        """Make one HTTPS GET without following redirects."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UrllibGitHubApiTransport:
    """Small HTTPS transport that never forwards App JWTs through redirects."""

    def get(self, url: str, *, headers: dict[str, str], timeout: int) -> GitHubHttpResponse:
        return self._request("GET", url, headers=headers, body=None, timeout=timeout)

    def post(self, url: str, *, headers: dict[str, str], body: bytes, timeout: int) -> GitHubHttpResponse:
        return self._request("POST", url, headers=headers, body=body, timeout=timeout)

    def _request(self, method: str, url: str, *, headers: dict[str, str], body: bytes | None, timeout: int) -> GitHubHttpResponse:
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        opener = urllib.request.build_opener(_NoRedirectHandler())
        try:
            response = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            response = error
        except urllib.error.URLError as error:
            raise GitHubSourceError("GitHub App token endpoint is unavailable") from error
        with response:
            payload = response.read(1024 * 1024 + 1)
            if len(payload) > 1024 * 1024:
                raise GitHubSourceError("GitHub App token response exceeds size limit")
            return GitHubHttpResponse(
                status=response.code,
                headers={key.lower(): value for key, value in response.headers.items()},
                body=payload,
            )


class GitHubAppInstallationTokenProvider:
    """Mint short-lived, repository-scoped, read-only GitHub App installation tokens."""

    def __init__(
        self,
        *,
        app_id: str,
        installation_id: int,
        private_key_pem: str | bytes,
        transport: GitHubApiTransport | None = None,
        requested_permissions: dict[str, str] | None = None,
        timeout_seconds: int = 15,
        clock=time.time,
    ):
        if not isinstance(app_id, str) or not app_id.isdigit():
            raise GitHubSourceError("GitHub App ID must be numeric")
        if type(installation_id) is not int or installation_id < 1:
            raise GitHubSourceError("GitHub App installation ID must be a positive integer")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 60:
            raise GitHubSourceError("GitHub App token timeout must be between 1 and 60 seconds")
        if isinstance(private_key_pem, str):
            private_key_pem = private_key_pem.replace("\\n", "\n").encode("utf-8")
        if not isinstance(private_key_pem, bytes) or not 100 <= len(private_key_pem) <= 64 * 1024:
            raise GitHubSourceError("GitHub App private key PEM is missing or invalid")

        try:
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import padding, rsa

            private_key = serialization.load_pem_private_key(private_key_pem, password=None)
        except ImportError as error:
            raise GitHubSourceError("install the Software Factory security extra to use GitHub App authentication") from error
        except (TypeError, ValueError) as error:
            raise GitHubSourceError("GitHub App private key PEM could not be loaded") from error
        if not isinstance(private_key, rsa.RSAPrivateKey):
            raise GitHubSourceError("GitHub App private key must be RSA")

        permissions = {"contents": "read"} if requested_permissions is None else dict(requested_permissions)
        if (
            not permissions
            or set(permissions) - {"contents", "checks", "actions", "pull_requests"}
            or any(value != "read" for value in permissions.values())
        ):
            raise GitHubSourceError("requested GitHub App permissions must be an explicit read-only subset")

        self.app_id = app_id
        self.installation_id = installation_id
        self.requested_permissions = permissions
        self._private_key = private_key
        self._hashes = hashes
        self._padding = padding
        self.transport = transport or UrllibGitHubApiTransport()
        self.timeout_seconds = timeout_seconds
        self.clock = clock
        self._cache: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_environment(
        cls,
        *,
        transport: GitHubApiTransport | None = None,
        requested_permissions: dict[str, str] | None = None,
    ):
        app_id = os.environ.get("SOFTWARE_FACTORY_GITHUB_APP_ID", "")
        installation = os.environ.get("SOFTWARE_FACTORY_GITHUB_APP_INSTALLATION_ID", "")
        private_key = os.environ.get("SOFTWARE_FACTORY_GITHUB_APP_PRIVATE_KEY_PEM", "")
        try:
            installation_id = int(installation)
        except (TypeError, ValueError) as error:
            raise GitHubSourceError("SOFTWARE_FACTORY_GITHUB_APP_INSTALLATION_ID is missing or invalid") from error
        if not private_key:
            raise GitHubSourceError("SOFTWARE_FACTORY_GITHUB_APP_PRIVATE_KEY_PEM is missing")
        return cls(
            app_id=app_id,
            installation_id=installation_id,
            private_key_pem=private_key,
            transport=transport,
            requested_permissions=requested_permissions,
        )

    @staticmethod
    def _b64url(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    def _app_jwt(self) -> str:
        now = int(self.clock())
        header = self._b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
        payload = self._b64url(json.dumps(
            {"iat": now - 60, "exp": now + 540, "iss": self.app_id},
            separators=(",", ":"),
        ).encode())
        signing_input = f"{header}.{payload}".encode("ascii")
        signature = self._private_key.sign(
            signing_input,
            self._padding.PKCS1v15(),
            self._hashes.SHA256(),
        )
        return f"{header}.{payload}.{self._b64url(signature)}"

    def get_token(self, repository: str) -> str:
        slug = normalize_github_repository(repository)
        now = float(self.clock())
        with self._lock:
            cached = self._cache.get(slug.lower())
            if cached and cached[1] - now > 60:
                return cached[0]

            jwt_token = self._app_jwt()
            repository_name = slug.split("/", 1)[1]
            request_body = json.dumps(
                {
                    "repositories": [repository_name],
                    "permissions": self.requested_permissions,
                },
                separators=(",", ":"),
            ).encode("utf-8")
            response = self.transport.post(
                f"https://api.github.com/app/installations/{self.installation_id}/access_tokens",
                headers={
                    "Authorization": f"Bearer {jwt_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "Content-Type": "application/json",
                    "User-Agent": "software-factory",
                },
                body=request_body,
                timeout=self.timeout_seconds,
            )
            if response.status != 201:
                raise GitHubSourceError("GitHub App installation token request was rejected")
            try:
                payload = json.loads(response.body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise GitHubSourceError("GitHub App token response is invalid JSON") from error

            token = payload.get("token") if isinstance(payload, dict) else None
            expires_at = payload.get("expires_at") if isinstance(payload, dict) else None
            permissions = payload.get("permissions") if isinstance(payload, dict) else None
            if (
                not isinstance(token, str)
                or not token.startswith("ghs_")
                or len(token) > 1024
                or any(char in token for char in "\r\n\x00")
            ):
                raise GitHubSourceError("GitHub returned an invalid installation token")
            if (
                not isinstance(permissions, dict)
                or set(permissions) - (set(self.requested_permissions) | {"metadata"})
                or any(permissions.get(name) != "read" for name in self.requested_permissions)
                or any(value != "read" for value in permissions.values())
            ):
                raise GitHubSourceError("GitHub installation token does not have the required read-only permissions")
            if not isinstance(expires_at, str):
                raise GitHubSourceError("GitHub installation token expiry is missing")
            try:
                expiry_time = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                if expiry_time.tzinfo is None or expiry_time.utcoffset() != timedelta(0):
                    raise ValueError("expiry must be UTC")
                expiry = expiry_time.timestamp()
            except ValueError as error:
                raise GitHubSourceError("GitHub installation token expiry is invalid") from error
            if expiry <= now + 60:
                raise GitHubSourceError("GitHub installation token expires too soon")
            self._cache[slug.lower()] = (token, expiry)
            return token


@dataclass(frozen=True)
class GitHubSourceSnapshot:
    repository: str
    commit_sha: str
    workspace: WorkspaceSnapshot

    def to_dispatch_descriptor(self) -> dict[str, int | str]:
        return self.workspace.to_dispatch_descriptor()


def normalize_github_repository(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GitHubSourceError("repository must be owner/repo or an HTTPS GitHub URL")
    raw = value.strip()
    if "://" in raw:
        parsed = urlsplit(raw)
        try:
            port = parsed.port
        except ValueError as error:
            raise GitHubSourceError("repository URL contains an invalid port") from error
        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or port is not None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise GitHubSourceError("repository URL must be a plain HTTPS github.com URL")
        parts = parsed.path.strip("/").split("/")
    else:
        parts = raw.strip("/").split("/")
    if len(parts) != 2:
        raise GitHubSourceError("repository must identify exactly one owner and repository")
    owner, repository = parts
    if repository.endswith(".git"):
        repository = repository[:-4]
    if (
        not _REPOSITORY_PART.fullmatch(owner)
        or not _REPOSITORY_PART.fullmatch(repository)
        or owner in {".", ".."}
        or repository in {".", ".."}
    ):
        raise GitHubSourceError("repository contains an invalid owner or repository name")
    return f"{owner}/{repository}"


class GitHubRepositorySourceProvider:
    """Fetch an immutable commit using a read-only GitHub App token and create a workspace."""

    def __init__(
        self,
        token_provider: GitHubInstallationTokenProvider,
        *,
        allowed_repositories: set[str] | tuple[str, ...] | list[str],
        git_executable: str = "git",
        timeout_seconds: int = 120,
        max_source_archive_bytes: int = _MAX_SOURCE_ARCHIVE_BYTES,
    ):
        if token_provider is None or not hasattr(token_provider, "get_token"):
            raise GitHubSourceError("a GitHub App installation token provider is required")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 600:
            raise GitHubSourceError("timeout_seconds must be between 1 and 600")
        if (
            type(max_source_archive_bytes) is not int
            or not 1 <= max_source_archive_bytes <= _MAX_SOURCE_ARCHIVE_BYTES
        ):
            raise GitHubSourceError("max_source_archive_bytes must be between 1 and 100 MiB")
        normalized = {normalize_github_repository(item).lower() for item in allowed_repositories}
        if not normalized:
            raise GitHubSourceError("allowed_repositories must not be empty")
        self.token_provider = token_provider
        self.allowed_repositories = normalized
        self.git_executable = git_executable
        self.timeout_seconds = timeout_seconds
        self.max_source_archive_bytes = max_source_archive_bytes

    @staticmethod
    def _git_environment(home: Path, token: str) -> dict[str, str]:
        if (
            not isinstance(token, str)
            or not 20 <= len(token) <= 1024
            or token.strip() != token
            or any(char in token for char in "\r\n\x00")
        ):
            raise GitHubSourceError("GitHub App token provider returned an invalid token")
        basic = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
        return {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(home),
            "LANG": "C.UTF-8",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LFS_SKIP_SMUDGE": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_ALLOW_PROTOCOL": "https",
        }

    def _run_git(
        self,
        arguments: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        operation: str,
        capture_stdout: bool = False,
    ) -> str:
        process = None
        try:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    _GIT_LAUNCHER,
                    self.git_executable,
                    *arguments,
                ],
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
                shell=False,
            )
        except OSError as error:
            raise GitHubSourceError(f"GitHub source {operation} could not start") from error

        try:
            _apply_git_resource_limits(
                process.pid, self.timeout_seconds, self.max_source_archive_bytes
            )
            assert process.stdin is not None
            process.stdin.write(b"1")
            process.stdin.flush()
            process.stdin.close()
            process.stdin = None
            stdout, _ = process.communicate(timeout=self.timeout_seconds)
        except subprocess.TimeoutExpired as error:
            _terminate_git_process_group(process)
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
            raise GitHubSourceError(f"GitHub source {operation} timed out") from error
        except OSError as error:
            if process.poll() is None:
                _terminate_git_process_group(process)
            raise GitHubSourceError(
                f"GitHub source {operation} resource limits could not be applied"
            ) from error
        if process.returncode != 0:
            raise GitHubSourceError(f"GitHub source {operation} failed")
        if capture_stdout:
            try:
                return stdout.decode("ascii", errors="strict").strip()
            except UnicodeDecodeError as error:
                raise GitHubSourceError(f"GitHub source {operation} returned invalid output") from error
        return ""

    @staticmethod
    def _validate_archive_member(
        member: tarfile.TarInfo,
        builder: WorkspaceSnapshotBuilder,
        *,
        excluded_prefixes: list[str],
        seen_paths: set[str],
        excluded_counts: Counter[str],
    ) -> tuple[str, bool] | None:
        is_directory = member.isdir()
        raw_name = member.name
        name = raw_name[:-1] if is_directory and raw_name.endswith("/") else raw_name
        path = PurePosixPath(name)
        parts = path.parts
        if (
            not name
            or path.is_absolute()
            or path.as_posix() != name
            or any(part in {"", ".", ".."} for part in parts)
            or "\\" in name
            or _CONTROL_CHARS.search(name)
            or not parts
            or ":" in parts[0]
            or name == "__software_factory__"
            or name.startswith("__software_factory__/")
        ):
            raise GitHubSourceError("Git archive contains an unsafe path")
        if is_directory and raw_name not in {name, name + "/"}:
            raise GitHubSourceError("Git archive contains a non-canonical directory path")
        if name in seen_paths:
            raise GitHubSourceError("Git archive contains duplicate paths")
        seen_paths.add(name)

        if any(name == prefix or name.startswith(prefix + "/") for prefix in excluded_prefixes):
            return None

        reason = builder.exclusion_reason(name, is_directory=is_directory)
        if member.issym():
            if reason:
                excluded_counts[reason] += 1
                excluded_prefixes.append(name)
                return None
            raise GitHubSourceError("Git archive contains a symlink outside an excluded path")
        if member.islnk():
            raise GitHubSourceError("Git archive hardlinks are not accepted")
        if reason:
            excluded_counts[reason] += 1
            if is_directory:
                excluded_prefixes.append(name)
            return None
        if member.pax_headers.keys() - {"path", "mtime"}:
            raise GitHubSourceError("Git archive contains unsupported PAX metadata")
        if getattr(member, "sparse", None) is not None:
            raise GitHubSourceError("Git archive sparse files are not accepted")
        if is_directory:
            if member.size != 0 or member.mode != 0o755 or member.linkname:
                raise GitHubSourceError("Git archive directory metadata is invalid")
            return name, True
        if not member.isfile():
            raise GitHubSourceError("Git archive contains a special or unsupported file")
        if member.linkname:
            raise GitHubSourceError("Git archive regular file has unexpected link metadata")
        if member.mode not in {0o644, 0o755}:
            raise GitHubSourceError("Git archive contains a file with unsupported permissions")
        if type(member.size) is not int or not 0 <= member.size <= _MAX_SOURCE_FILE_BYTES:
            raise GitHubSourceError("Git archive file exceeds the per-file size limit")
        return name, False

    def _extract_git_archive(
        self,
        archive_path: Path,
        destination: Path,
        builder: WorkspaceSnapshotBuilder,
    ) -> dict[str, int]:
        try:
            if archive_path.is_symlink() or not archive_path.is_file():
                raise GitHubSourceError("Git archive output is not a regular file")
            archive_size = archive_path.stat().st_size
            if not 1 <= archive_size <= self.max_source_archive_bytes:
                raise GitHubSourceError("Git source archive exceeds configured size limit")

            with tarfile.open(archive_path, mode="r:") as archive:
                selected: list[tarfile.TarInfo] = []
                excluded_prefixes: list[str] = []
                seen_paths: set[str] = set()
                excluded_counts: Counter[str] = Counter()
                file_count = 0
                total_bytes = 0
                member_count = 0

                for member in archive:
                    member_count += 1
                    if member_count > _MAX_SOURCE_MEMBERS:
                        raise GitHubSourceError("Git archive contains too many members")
                    normalized = self._validate_archive_member(
                        member,
                        builder,
                        excluded_prefixes=excluded_prefixes,
                        seen_paths=seen_paths,
                        excluded_counts=excluded_counts,
                    )
                    if normalized is None:
                        continue
                    normalized_name, is_directory = normalized
                    if not is_directory:
                        if normalized_name == ".gitmodules":
                            raise GitHubSourceError("Git submodules are not materialized by this source provider")
                        if member.size <= 256:
                            small_stream = archive.extractfile(member)
                            if small_stream is None:
                                raise GitHubSourceError("Git archive file content cannot be read")
                            with small_stream:
                                prefix = small_stream.read(128)
                            if prefix.startswith(b"version https://git-lfs.github.com/spec/v1"):
                                raise GitHubSourceError("Git LFS pointer detected; LFS content is not materialized")
                        file_count += 1
                        total_bytes += member.size
                        if file_count > _MAX_SOURCE_FILES:
                            raise GitHubSourceError("Git archive exceeds the file-count limit")
                        if total_bytes > _MAX_SOURCE_TOTAL_BYTES:
                            raise GitHubSourceError("Git archive exceeds the total source-size limit")
                    selected.append(member)

                destination.mkdir(mode=0o700)
                archive.extractall(
                    path=destination,
                    members=selected,
                    filter="data",
                )
                return dict(excluded_counts)
        except GitHubSourceError:
            raise
        except (OSError, tarfile.TarError, EOFError) as error:
            raise GitHubSourceError("Git source archive is malformed or could not be extracted") from error

    def fetch_snapshot(
        self,
        repository: str,
        commit_sha: str,
        workspace_builder: WorkspaceSnapshotBuilder,
    ) -> GitHubSourceSnapshot:
        slug = normalize_github_repository(repository)
        if slug.lower() not in self.allowed_repositories:
            raise GitHubSourceError("repository is not in the configured source allowlist")
        if not isinstance(commit_sha, str) or not _GIT_SHA.fullmatch(commit_sha):
            raise GitHubSourceError("commit_sha must be an immutable lowercase Git commit SHA")
        if not isinstance(workspace_builder, WorkspaceSnapshotBuilder):
            raise GitHubSourceError("workspace_builder must be a WorkspaceSnapshotBuilder")

        try:
            token = self.token_provider.get_token(slug)
        except Exception as error:
            raise GitHubSourceError("GitHub App installation token could not be obtained") from error

        try:
            workspace_builder.assert_allowed_root()
        except WorkspaceSnapshotError as error:
            raise GitHubSourceError("workspace staging root is not safe for source import") from error
        allowed_root = workspace_builder.allowed_root

        try:
            with tempfile.TemporaryDirectory(
                prefix="sf-github-source-",
                dir=allowed_root,
            ) as temporary:
                temp_root = Path(temporary)
                repo_dir = temp_root / "source.git"
                archive_path = temp_root / "source.tar"
                checkout = temp_root / "checkout"
                env = self._git_environment(temp_root, token)
                remote = f"https://github.com/{slug}.git"

                self._run_git(
                    [
                        "clone", "--bare", "--filter=blob:none", "--depth=1",
                        "--no-tags", "--quiet", "--", remote, str(repo_dir),
                    ],
                    cwd=temp_root,
                    env=env,
                    operation="clone",
                )
                self._run_git(
                    ["-C", str(repo_dir), "fetch", "--depth=1", "--quiet", "origin", commit_sha],
                    cwd=temp_root,
                    env=env,
                    operation="fetch",
                )
                resolved = self._run_git(
                    ["-C", str(repo_dir), "rev-parse", "--verify", f"{commit_sha}^{{commit}}"],
                    cwd=temp_root,
                    env=env,
                    operation="commit verification",
                    capture_stdout=True,
                )
                if resolved != commit_sha:
                    raise GitHubSourceError("GitHub returned a different source commit than requested")
                self._run_git(
                    [
                        "-C", str(repo_dir), "archive", "--format=tar",
                        f"--output={archive_path}", commit_sha,
                    ],
                    cwd=temp_root,
                    env=env,
                    operation="archive export",
                )
                excluded_counts = self._extract_git_archive(
                    archive_path, checkout, workspace_builder
                )
                snapshot = workspace_builder.build(
                    checkout,
                    source_revision=commit_sha,
                    pre_excluded_counts=excluded_counts,
                )
                return GitHubSourceSnapshot(
                    repository=slug,
                    commit_sha=commit_sha,
                    workspace=snapshot,
                )
        except GitHubSourceError:
            raise
        except (OSError, WorkspaceSnapshotError) as error:
            raise GitHubSourceError("GitHub source could not be converted into a workspace snapshot") from error
