from types import SimpleNamespace

import pytest

from software_factory import service
from software_factory.artifacts import ArtifactStore
from software_factory.project_source import ProjectSourceError, ProjectSourceResolver
from software_factory.workspace import WorkspaceSnapshotBuilder


COMMIT = "a" * 40


class FakeSourceProvider:
    def __init__(self, root, repository="Ahmeddakhli/TransitX"):
        self.root = root
        self.repository = repository
        self.calls = []

    def fetch_snapshot(self, repository, commit_sha, workspace_builder):
        self.calls.append((repository, commit_sha))
        workspace = workspace_builder.build(
            self.root,
            source_revision=commit_sha,
            source_repository=self.repository,
        )
        return SimpleNamespace(
            repository=self.repository,
            commit_sha=commit_sha,
            workspace=workspace,
            to_dispatch_descriptor=workspace.to_dispatch_descriptor,
        )


def test_project_source_resolver_uses_registered_repository_and_pinned_commit(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="transitx",
        name="TransitX",
        repository="https://github.com/Ahmeddakhli/TransitX.git",
    )
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    source_root = workspace_root / "checkout"
    source_root.mkdir()
    (source_root / "app.py").write_text("print('not executed')", encoding="utf-8")
    provider = FakeSourceProvider(source_root)
    builder = WorkspaceSnapshotBuilder(
        ArtifactStore(tmp_path / "artifacts"),
        allowed_root=workspace_root,
    )
    resolver = ProjectSourceResolver(database, provider, builder)

    result = resolver.fetch_snapshot("transitx", COMMIT)

    assert provider.calls == [("https://github.com/Ahmeddakhli/TransitX.git", COMMIT)]
    assert result.project_id == "transitx"
    assert result.project_name == "TransitX"
    assert result.repository == "Ahmeddakhli/TransitX"
    assert result.commit_sha == COMMIT
    assert result.to_dispatch_descriptor()["source_repository"] == "Ahmeddakhli/TransitX"
    assert result.to_dispatch_descriptor()["source_revision"] == COMMIT


def test_project_source_resolver_rejects_unknown_project_before_provider_call(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    provider = FakeSourceProvider(tmp_path)
    builder = WorkspaceSnapshotBuilder(
        ArtifactStore(tmp_path / "artifacts"),
        allowed_root=tmp_path,
    )
    resolver = ProjectSourceResolver(database, provider, builder)

    with pytest.raises(ValueError, match="Project not found"):
        resolver.fetch_snapshot("missing", COMMIT)

    assert provider.calls == []


def test_project_source_resolver_rejects_provider_repository_mismatch(tmp_path):
    database = tmp_path / "factory.sqlite3"
    service.initialize(database)
    service.register_project(
        database,
        project_id="transitx",
        name="TransitX",
        repository="Ahmeddakhli/TransitX",
    )
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    source_root = workspace_root / "checkout"
    source_root.mkdir()
    (source_root / "app.py").write_text("print('not executed')", encoding="utf-8")
    provider = FakeSourceProvider(source_root, repository="another-owner/other-repo")
    builder = WorkspaceSnapshotBuilder(
        ArtifactStore(tmp_path / "artifacts"),
        allowed_root=workspace_root,
    )
    resolver = ProjectSourceResolver(database, provider, builder)

    with pytest.raises(ProjectSourceError, match="different repository"):
        resolver.fetch_snapshot("transitx", COMMIT)
