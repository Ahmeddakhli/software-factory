import base64
import json
import io
import subprocess
import tarfile
from pathlib import Path

import pytest

from software_factory.artifacts import ArtifactStore
from software_factory.github_source import (
    GitHubAppInstallationTokenProvider,
    GitHubHttpResponse,
    GitHubRepositorySourceProvider,
    GitHubSourceError,
    normalize_github_repository,
)
from software_factory.workspace import WorkspaceSnapshotBuilder, verify_workspace_artifact
from software_factory.workspace_extract import safe_extract_workspace_archive


COMMIT = "a" * 40
TOKEN = "ghs_example_installation_token_123456789"


class FakeTokenProvider:
    def __init__(self, token=TOKEN):
        self.token = token
        self.calls = []

    def get_token(self, repository):
        self.calls.append(repository)
        return self.token


def add_file(archive, name, content, mode=0o644):
    info = tarfile.TarInfo(name)
    info.size = len(content)
    info.mode = mode
    info.mtime = 0
    archive.addfile(info, io.BytesIO(content))


def create_git_archive(path, *, unsafe_symlink=False, lfs_pointer=False, gitmodules=False):
    with tarfile.open(path, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name in ("public/", "vendor/"):
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            archive.addfile(info)
        add_file(archive, "README.md", b"# TransitX\n")
        add_file(archive, "app.py", b"print('safe')\n", mode=0o755)
        add_file(archive, ".env", b"SECRET=should-not-be-snapshotted\n")
        add_file(archive, "private.pem", b"PRIVATE KEY")
        if lfs_pointer:
            add_file(archive, "assets/model.bin", b"version https://git-lfs.github.com/spec/v1\\noid sha256:" + b"0" * 64 + b"\\nsize 1024\\n" + b" " * 300)
        if gitmodules:
            add_file(archive, ".gitmodules", b"[submodule \"vendor/lib\"]\\n")
        add_file(archive, "vendor/autoload.php", b"<?php // generated")
        link = tarfile.TarInfo("public/storage" if not unsafe_symlink else "outside-link")
        link.type = tarfile.SYMTYPE
        link.linkname = "../../outside"
        link.mode = 0o777
        archive.addfile(link)


def setup_provider(tmp_path, monkeypatch, *, unsafe_symlink=False, lfs_pointer=False, gitmodules=False, resolved=COMMIT):
    allowed_root = tmp_path / "workspaces"
    allowed_root.mkdir()
    artifact_store = ArtifactStore(tmp_path / "artifacts")
    builder = WorkspaceSnapshotBuilder(artifact_store, allowed_root=allowed_root)
    tokens = FakeTokenProvider()
    provider = GitHubRepositorySourceProvider(
        tokens,
        allowed_repositories={"Ahmeddakhli/TransitX"},
    )
    commands = []

    monkeypatch.setattr(
        "software_factory.github_source.resource.prlimit",
        lambda pid, limit, values: None,
    )

    def fake_popen(command, **kwargs):
        commands.append((command, kwargs))
        stdout = b""
        if "clone" in command:
            Path(command[-1]).mkdir()
        elif "rev-parse" in command:
            stdout = (resolved + "\n").encode()
        elif "archive" in command:
            output = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--output="))
            create_git_archive(
                Path(output),
                unsafe_symlink=unsafe_symlink,
                lfs_pointer=lfs_pointer,
                gitmodules=gitmodules,
            )

        class FakeStdin:
            def write(self, value):
                return len(value)

            def flush(self):
                pass

            def close(self):
                pass

        class FakeProcess:
            pid = 12345
            returncode = 0
            stdin = FakeStdin()

            def communicate(self, timeout=None):
                return stdout, b""

            def poll(self):
                return self.returncode

        return FakeProcess()

    monkeypatch.setattr("software_factory.github_source.subprocess.Popen", fake_popen)
    return provider, builder, artifact_store, tokens, commands


def test_normalize_github_repository_accepts_only_canonical_github_references():
    assert normalize_github_repository("Ahmeddakhli/TransitX") == "Ahmeddakhli/TransitX"
    assert normalize_github_repository("https://github.com/Ahmeddakhli/TransitX.git") == "Ahmeddakhli/TransitX"
    for invalid in (
        "http://github.com/owner/repo",
        "https://github.com.evil.test/owner/repo",
        "https://user:password@github.com/owner/repo",
        "owner/repo/extra",
        "git@github.com:owner/repo.git",
    ):
        with pytest.raises(GitHubSourceError):
            normalize_github_repository(invalid)


def test_github_source_provider_fetches_commit_and_filters_secrets_before_snapshot(
    tmp_path, monkeypatch
):
    provider, builder, store, tokens, commands = setup_provider(tmp_path, monkeypatch)

    result = provider.fetch_snapshot(
        "https://github.com/Ahmeddakhli/TransitX.git",
        COMMIT,
        builder,
    )

    assert result.repository == "Ahmeddakhli/TransitX"
    assert result.commit_sha == COMMIT
    assert result.workspace.source_revision == COMMIT
    assert result.workspace.source_repository == "Ahmeddakhli/TransitX"
    assert result.workspace.file_count == 2
    assert result.workspace.excluded_count >= 3
    descriptor = result.to_dispatch_descriptor()
    assert descriptor["source_revision"] == COMMIT
    assert descriptor["source_repository"] == "Ahmeddakhli/TransitX"
    archive_bytes = verify_workspace_artifact(store, descriptor)
    extracted = tmp_path / "verified-workspace"
    extraction = safe_extract_workspace_archive(
        archive_bytes,
        extracted,
        expected_archive_digest=descriptor["artifact_digest"],
        expected_manifest_digest=descriptor["manifest_digest"],
        expected_source_revision=COMMIT,
        expected_source_repository="Ahmeddakhli/TransitX",
    )
    assert extraction.source_revision == COMMIT
    assert extraction.source_repository == "Ahmeddakhli/TransitX"
    assert (extracted / "README.md").is_file()
    assert (extracted / "app.py").is_file()
    assert not (extracted / ".env").exists()
    assert not (extracted / "private.pem").exists()
    assert not (extracted / "vendor").exists()

    assert tokens.calls == ["Ahmeddakhli/TransitX"]
    assert len(commands) == 4
    clone_command, clone_kwargs = commands[0]
    assert "https://github.com/Ahmeddakhli/TransitX.git" in clone_command
    assert TOKEN not in " ".join(clone_command)
    assert clone_kwargs["shell"] is False
    assert clone_kwargs["start_new_session"] is True
    assert clone_kwargs["close_fds"] is True
    assert clone_kwargs["stdin"] == subprocess.PIPE
    env = clone_kwargs["env"]
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert TOKEN not in env["GIT_CONFIG_VALUE_0"]
    decoded = base64.b64decode(env["GIT_CONFIG_VALUE_0"].split()[-1]).decode()
    assert decoded == f"x-access-token:{TOKEN}"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_LFS_SKIP_SMUDGE"] == "1"


def test_github_source_provider_rejects_unapproved_repo_before_token_request(tmp_path, monkeypatch):
    provider, builder, _, tokens, _ = setup_provider(tmp_path, monkeypatch)
    with pytest.raises(GitHubSourceError, match="allowlist"):
        provider.fetch_snapshot("another-owner/private-repo", COMMIT, builder)
    assert tokens.calls == []


def test_github_source_provider_requires_full_immutable_commit_sha(tmp_path, monkeypatch):
    provider, builder, _, tokens, _ = setup_provider(tmp_path, monkeypatch)
    with pytest.raises(GitHubSourceError, match="immutable"):
        provider.fetch_snapshot("Ahmeddakhli/TransitX", "main", builder)
    assert tokens.calls == []


def test_github_source_provider_rejects_commit_resolution_mismatch(tmp_path, monkeypatch):
    provider, builder, _, _, _ = setup_provider(tmp_path, monkeypatch, resolved="b" * 40)
    with pytest.raises(GitHubSourceError, match="different source commit"):
        provider.fetch_snapshot("Ahmeddakhli/TransitX", COMMIT, builder)


def test_github_source_provider_rejects_unexcluded_symlink(tmp_path, monkeypatch):
    provider, builder, _, _, _ = setup_provider(
        tmp_path, monkeypatch, unsafe_symlink=True
    )
    with pytest.raises(GitHubSourceError, match="symlink outside"):
        provider.fetch_snapshot("Ahmeddakhli/TransitX", COMMIT, builder)


def test_github_source_provider_rejects_repository_archive_over_limit(tmp_path, monkeypatch):
    allowed_root = tmp_path / "workspaces"
    allowed_root.mkdir()
    store = ArtifactStore(tmp_path / "artifacts")
    builder = WorkspaceSnapshotBuilder(store, allowed_root=allowed_root)
    tokens = FakeTokenProvider()
    provider = GitHubRepositorySourceProvider(
        tokens,
        allowed_repositories={"Ahmeddakhli/TransitX"},
        max_source_archive_bytes=1,
    )

    monkeypatch.setattr(
        "software_factory.github_source.resource.prlimit",
        lambda pid, limit, values: None,
    )

    def fake_popen(command, **kwargs):
        stdout = b""
        if "clone" in command:
            Path(command[-1]).mkdir()
        elif "rev-parse" in command:
            stdout = (COMMIT + "\n").encode()
        elif "archive" in command:
            output = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--output="))
            create_git_archive(Path(output))

        class FakeStdin:
            def write(self, value):
                return len(value)

            def flush(self):
                pass

            def close(self):
                pass

        class FakeProcess:
            pid = 12345
            returncode = 0
            stdin = FakeStdin()

            def communicate(self, timeout=None):
                return stdout, b""

            def poll(self):
                return self.returncode

        return FakeProcess()

    monkeypatch.setattr("software_factory.github_source.subprocess.Popen", fake_popen)
    with pytest.raises(GitHubSourceError, match="archive exceeds"):
        provider.fetch_snapshot("Ahmeddakhli/TransitX", COMMIT, builder)


def test_github_app_provider_mints_and_caches_repository_scoped_read_only_tokens():
    cryptography = pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from datetime import datetime, timezone
    import json

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    now = 1_800_000_000
    token_value = "ghs_readonly_installation_token_123456789"
    expiry = datetime.fromtimestamp(now + 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    class FakeApi:
        def __init__(self):
            self.calls = []

        def post(self, url, *, headers, body, timeout):
            self.calls.append((url, headers, json.loads(body.decode()), timeout))
            return GitHubHttpResponse(
                201,
                {},
                json.dumps({
                    "token": token_value,
                    "expires_at": expiry,
                    "permissions": {"contents": "read"},
                }).encode(),
            )

    api = FakeApi()
    provider = GitHubAppInstallationTokenProvider(
        app_id="12345",
        installation_id=67890,
        private_key_pem=private_pem,
        transport=api,
        clock=lambda: now,
    )

    assert provider.get_token("Ahmeddakhli/TransitX") == token_value
    assert provider.get_token("Ahmeddakhli/TransitX") == token_value
    assert len(api.calls) == 1
    url, headers, body, timeout = api.calls[0]
    assert url == "https://api.github.com/app/installations/67890/access_tokens"
    assert headers["Authorization"].startswith("Bearer ")
    assert body == {
        "repositories": ["TransitX"],
        "permissions": {"contents": "read"},
    }
    assert timeout == 15

    jwt_token = headers["Authorization"].removeprefix("Bearer ")
    jwt_header, jwt_payload, jwt_signature = jwt_token.split(".")
    signing_input = f"{jwt_header}.{jwt_payload}".encode("ascii")
    signature = base64.urlsafe_b64decode(jwt_signature + "=" * (-len(jwt_signature) % 4))
    private_key.public_key().verify(
        signature,
        signing_input,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    decode = lambda value: base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    claims = json.loads(decode(jwt_payload))
    assert claims == {"iat": now - 60, "exp": now + 540, "iss": "12345"}


def test_github_app_provider_rejects_write_permissions_and_redirect_responses():
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from datetime import datetime, timezone
    import json

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )

    class FakeApi:
        def __init__(self, response):
            self.response = response

        def post(self, url, *, headers, body, timeout):
            return self.response

    now = 1_800_000_000
    expiry = datetime.fromtimestamp(now + 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    provider = GitHubAppInstallationTokenProvider(
        app_id="12345",
        installation_id=67890,
        private_key_pem=pem,
        transport=FakeApi(GitHubHttpResponse(
            201, {}, json.dumps({
                "token": "ghs_readonly_installation_token_123456789",
                "expires_at": expiry,
                "permissions": {"contents": "write", "metadata": "read"},
            }).encode(),
        )),
        clock=lambda: now,
    )
    with pytest.raises(GitHubSourceError, match="read-only permissions"):
        provider.get_token("Ahmeddakhli/TransitX")

    redirecting = GitHubAppInstallationTokenProvider(
        app_id="12345",
        installation_id=67890,
        private_key_pem=pem,
        transport=FakeApi(GitHubHttpResponse(302, {"location": "https://attacker.invalid"}, b"")),
        clock=lambda: now,
    )
    with pytest.raises(GitHubSourceError, match="request was rejected"):
        redirecting.get_token("Ahmeddakhli/TransitX")


@pytest.mark.parametrize(
    "flags,message",
    [
        ({"lfs_pointer": True}, "Git LFS pointer"),
        ({"gitmodules": True}, "Git submodules"),
    ],
)
def test_github_source_provider_rejects_unmaterialized_source_features(
    tmp_path, monkeypatch, flags, message
):
    provider, builder, _, _, _ = setup_provider(tmp_path, monkeypatch, **flags)
    with pytest.raises(GitHubSourceError, match=message):
        provider.fetch_snapshot("Ahmeddakhli/TransitX", COMMIT, builder)


def test_source_snapshot_cli_uses_explicit_allowlist_and_emits_dispatch_descriptor(
    tmp_path, monkeypatch, capsys
):
    from software_factory import cli
    from software_factory.github_source import GitHubSourceSnapshot

    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    artifact_root = tmp_path / "artifacts"
    seen = {}

    monkeypatch.setattr(
        cli.GitHubAppInstallationTokenProvider,
        "from_environment",
        classmethod(lambda cls: object()),
    )

    class FakeSourceProvider:
        def __init__(self, token_provider, *, allowed_repositories):
            seen["allowlist"] = allowed_repositories

        def fetch_snapshot(self, repository, commit_sha, builder):
            source = builder.allowed_root / "checked-out-source"
            source.mkdir()
            (source / "main.py").write_text("print('cli')", encoding="utf-8")
            snapshot = builder.build(source, source_revision=commit_sha)
            return GitHubSourceSnapshot(repository, commit_sha, snapshot)

    monkeypatch.setattr(cli, "GitHubRepositorySourceProvider", FakeSourceProvider)
    result = cli.main([
        "--db", str(tmp_path / "factory.sqlite3"),
        "source", "snapshot",
        "--repository", "Ahmeddakhli/TransitX",
        "--commit", COMMIT,
        "--artifact-store", str(artifact_root),
        "--workspace-root", str(workspace_root),
        "--allowed-repository", "Ahmeddakhli/TransitX",
    ])

    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["source_acquisition_only"] is True
    assert output["execution_performed"] is False
    assert output["commit_sha"] == COMMIT
    assert output["workspace"]["source_revision"] == COMMIT
    assert seen["allowlist"] == {"Ahmeddakhli/TransitX"}


def test_github_app_provider_can_issue_checks_only_read_token():
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from datetime import datetime, timezone

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    now = 1_800_000_000
    expiry = datetime.fromtimestamp(now + 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    class FakeApi:
        def __init__(self):
            self.request_body = None

        def post(self, url, *, headers, body, timeout):
            self.request_body = json.loads(body.decode())
            return GitHubHttpResponse(201, {}, json.dumps({
                "token": "ghs_checks_only_token_123456789",
                "expires_at": expiry,
                "permissions": {"checks": "read", "metadata": "read"},
            }).encode())

    api = FakeApi()
    provider = GitHubAppInstallationTokenProvider(
        app_id="12345",
        installation_id=67890,
        private_key_pem=pem,
        transport=api,
        requested_permissions={"checks": "read"},
        clock=lambda: now,
    )
    assert provider.get_token("Ahmeddakhli/TransitX").startswith("ghs_")
    assert api.request_body == {
        "repositories": ["TransitX"],
        "permissions": {"checks": "read"},
    }

def test_git_source_runner_enforces_per_file_size_limit(tmp_path):
    import os

    fake_git = tmp_path / "fake-git"
    output = tmp_path / "oversized.pack"
    fake_git.write_text(
        "#!/usr/bin/env python3\n"
        "import os\n"
        "with open(os.environ['TEST_OUTPUT'], 'wb') as stream:\n"
        "    stream.write(b'x' * 4096)\n",
        encoding="utf-8",
    )
    fake_git.chmod(0o755)
    provider = GitHubRepositorySourceProvider(
        FakeTokenProvider(),
        allowed_repositories={"Ahmeddakhli/TransitX"},
        git_executable=str(fake_git),
        timeout_seconds=5,
        max_source_archive_bytes=1024,
    )

    with pytest.raises(GitHubSourceError, match="failed"):
        provider._run_git(
            ["ignored"],
            cwd=tmp_path,
            env={"PATH": os.environ.get("PATH", ""), "TEST_OUTPUT": str(output)},
            operation="bounded output",
        )

    assert output.stat().st_size <= 1024


def test_git_source_runner_kills_process_group_on_timeout(tmp_path):
    import os
    import time

    fake_git = tmp_path / "fake-git"
    fake_git.write_text(
        "#!/bin/sh\n"
        "sleep 20 &\n"
        "wait\n",
        encoding="utf-8",
    )
    fake_git.chmod(0o755)
    provider = GitHubRepositorySourceProvider(
        FakeTokenProvider(),
        allowed_repositories={"Ahmeddakhli/TransitX"},
        git_executable=str(fake_git),
        timeout_seconds=1,
        max_source_archive_bytes=1024 * 1024,
    )

    started = time.monotonic()
    with pytest.raises(GitHubSourceError, match="timed out"):
        provider._run_git(
            ["ignored"],
            cwd=tmp_path,
            env={"PATH": os.environ.get("PATH", "")},
            operation="timeout cleanup",
        )
    assert time.monotonic() - started < 5
