"""Resolve immutable source snapshots from registered Factory projects."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from software_factory import service
from software_factory.github_source import GitHubRepositorySourceProvider, GitHubSourceSnapshot, normalize_github_repository
from software_factory.workspace import WorkspaceSnapshotBuilder


class ProjectSourceError(ValueError):
    """Raised when a registered project's source cannot be safely resolved."""


@dataclass(frozen=True)
class ProjectSourceSnapshot:
    project_id: str
    project_name: str
    repository: str
    commit_sha: str
    source: GitHubSourceSnapshot

    def to_dispatch_descriptor(self) -> dict[str, object]:
        return self.source.to_dispatch_descriptor()


class ProjectSourceResolver:
    """Resolve only the repository registered to a project and a caller-pinned commit."""

    def __init__(
        self,
        database_path: str | Path,
        source_provider: GitHubRepositorySourceProvider,
        workspace_builder: WorkspaceSnapshotBuilder,
    ) -> None:
        self.database_path = Path(database_path)
        self.source_provider = source_provider
        self.workspace_builder = workspace_builder

    def fetch_snapshot(self, project_id: str, commit_sha: str) -> ProjectSourceSnapshot:
        project = service.get_project(self.database_path, project_id=project_id)
        source = self.source_provider.fetch_snapshot(
            project["repository"],
            commit_sha,
            self.workspace_builder,
        )
        expected_repository = normalize_github_repository(project["repository"])
        if source.repository != expected_repository:
            raise ProjectSourceError("source provider returned a different repository than the registered project")
        if source.commit_sha != commit_sha:
            raise ProjectSourceError("source provider returned a different commit than requested")
        if source.workspace.source_repository != source.repository:
            raise ProjectSourceError("workspace manifest repository does not match the resolved project repository")
        return ProjectSourceSnapshot(
            project_id=project["project_id"],
            project_name=project["name"],
            repository=source.repository,
            commit_sha=source.commit_sha,
            source=source,
        )
