"""Cloudflare Pages Direct Upload transport for prebuilt static/SPA artifacts.

This module never builds project code. The caller must supply a previously built,
digest-verified output directory and must enforce Factory deployment approvals.
"""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

_API_BASE = "https://api.cloudflare.com/client/v4"
_PROJECT = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_MAX_FILES = 20_000
_MAX_FILE_BYTES = 25 * 1024 * 1024
_MAX_TOTAL_BYTES = 100 * 1024 * 1024
_MAX_BATCH_BYTES = 4 * 1024 * 1024
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_BLOCKED_PARTS = {".git", ".ssh", ".aws", ".azure", "secrets"}


class CloudflarePagesError(RuntimeError):
    """Raised when a Pages API operation or artifact validation fails."""


class DuplicateDeploymentRunError(CloudflarePagesError):
    """Raised when an approval is already bound to an existing deployment run."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


class DeploymentAuthorizer(Protocol):
    def consume(
        self, *, approval_id: str, action: str, subject_digest: str,
        scope: dict[str, str],
    ) -> dict[str, Any]: ...


class HttpTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: int,
    ) -> HttpResponse: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UrllibTransport:
    """HTTPS-only transport that refuses redirects and bounds response bodies."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: int,
    ) -> HttpResponse:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.username or parsed.password:
            raise CloudflarePagesError("deployment transport accepts HTTPS URLs only")
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        opener = urllib.request.build_opener(_NoRedirect())
        try:
            with opener.open(request, timeout=timeout) as response:
                payload = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(payload) > _MAX_RESPONSE_BYTES:
                    raise CloudflarePagesError("provider response exceeds the configured limit")
                return HttpResponse(
                    response.status,
                    {key.lower(): value for key, value in response.headers.items()},
                    payload,
                )
        except urllib.error.HTTPError as error:
            payload = error.read(_MAX_RESPONSE_BYTES + 1)
            if len(payload) > _MAX_RESPONSE_BYTES:
                payload = payload[:_MAX_RESPONSE_BYTES]
            return HttpResponse(
                error.code,
                {key.lower(): value for key, value in error.headers.items()},
                payload,
            )


@dataclass(frozen=True)
class PagesConfig:
    account_id: str
    project_names: dict[str, str]
    api_token: str = field(repr=False)
    request_timeout_seconds: int = 30

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9a-f]{32}", self.account_id):
            raise ValueError("Cloudflare account_id must be 32 lowercase hexadecimal characters")
        if set(self.project_names) != {"preview", "staging", "production"}:
            raise ValueError("project_names must define preview, staging, and production")
        for project in self.project_names.values():
            if not isinstance(project, str) or not _PROJECT.fullmatch(project):
                raise ValueError("Pages project names must be lowercase letters, digits, and hyphens")
        if len(set(self.project_names.values())) != 3:
            raise ValueError("Preview, staging, and production must use three separate Pages projects")
        if not isinstance(self.api_token, str) or not self.api_token.strip():
            raise ValueError("Cloudflare API token is required")
        if type(self.request_timeout_seconds) is not int or not 1 <= self.request_timeout_seconds <= 120:
            raise ValueError("request timeout must be between 1 and 120 seconds")


@dataclass(frozen=True)
class StaticAsset:
    path: str
    content: bytes
    sha256: str
    provider_hash: str
    content_type: str


def _scan_static_output(directory: str | Path) -> list[StaticAsset]:
    root = Path(directory).expanduser().absolute()
    if root.is_symlink() or not root.is_dir():
        raise CloudflarePagesError("static output must be a regular, non-symlink directory")
    assets: list[StaticAsset] = []
    total = 0
    for item in sorted(root.rglob("*")):
        if item.is_symlink():
            raise CloudflarePagesError("static output must not contain symlinks")
        relative = item.relative_to(root)
        if item.is_dir():
            continue
        if not item.is_file():
            raise CloudflarePagesError("static output contains a special file")
        path = PurePosixPath(*relative.parts)
        if (
            path.is_absolute() or path.as_posix() != relative.as_posix()
            or any(part in {"", ".", ".."} or part.lower() in _BLOCKED_PARTS for part in path.parts)
            or "\\" in path.as_posix() or ":" in path.parts[0]
            or any(part.lower().startswith(".env") for part in path.parts)
            or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}
        ):
            raise CloudflarePagesError("static output contains a protected or unsafe path")
        size = item.stat().st_size
        if size > _MAX_FILE_BYTES:
            raise CloudflarePagesError("static asset exceeds the 25 MiB provider limit")
        content = item.read_bytes()
        if len(content) != size:
            raise CloudflarePagesError("static asset changed while being read")
        total += size
        if total > _MAX_TOTAL_BYTES or len(assets) >= _MAX_FILES:
            raise CloudflarePagesError("static output exceeds the configured file or total-size limit")
        mime, _ = mimetypes.guess_type(path.name)
        provider_hash = hashlib.md5(content, usedforsecurity=False).hexdigest()
        assets.append(StaticAsset(
            path.as_posix(), content, hashlib.sha256(content).hexdigest(),
            provider_hash, mime or "application/octet-stream",
        ))
    if not assets or not any(asset.path == "index.html" for asset in assets):
        raise CloudflarePagesError("static output must contain a root index.html")
    return assets


class DatabaseApprovalAuthorizer:
    """Consume an exact Factory approval immediately before provider side effects."""

    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path)

    def consume(
        self, *, approval_id: str, action: str, subject_digest: str,
        scope: dict[str, str],
    ) -> dict[str, Any]:
        from software_factory.service import consume_approval

        return consume_approval(
            self.database_path,
            approval_id=approval_id,
            action=action,
            subject_digest=subject_digest,
            scope=scope,
        )


class CloudflarePagesClient:
    def __init__(
        self,
        config: PagesConfig,
        *,
        transport: HttpTransport | None = None,
        authorizer: DeploymentAuthorizer | None = None,
        qualification_check: Callable[[], bool] | None = None,
    ):
        self.config = config
        self.transport = transport or UrllibTransport()
        self.authorizer = authorizer
        if qualification_check is None:
            from software_factory.sandbox import sandbox_status

            self.qualification_check = lambda: (
                sandbox_status().get("qualification_status") == "qualified"
            )
        else:
            self.qualification_check = qualification_check

    def _api(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        body: bytes | None = None,
        content_type: str = "application/json",
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {token or self.config.api_token}",
            "Accept": "application/json",
            "User-Agent": "software-factory-deployment/1",
        }
        if body is not None:
            headers["Content-Type"] = content_type
        response = self.transport.request(
            method, _API_BASE + path, headers=headers, body=body,
            timeout=self.config.request_timeout_seconds,
        )
        if response.status < 200 or response.status >= 300:
            raise CloudflarePagesError(f"Cloudflare API returned HTTP {response.status}")
        try:
            payload = json.loads(response.body)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise CloudflarePagesError("Cloudflare API returned invalid JSON") from error
        if not isinstance(payload, dict) or payload.get("success") is not True:
            raise CloudflarePagesError("Cloudflare API reported an unsuccessful operation")
        if payload.get("errors"):
            raise CloudflarePagesError("Cloudflare API returned one or more errors")
        return payload

    def get_upload_token(self, project: str) -> str:
        response = self._api(
            "GET",
            f"/accounts/{self.config.account_id}/pages/projects/{urllib.parse.quote(project, safe='')}/upload-token",
        )
        token = response.get("result", {}).get("jwt")
        if not isinstance(token, str) or not token:
            raise CloudflarePagesError("Pages upload-token response is missing its JWT")
        return token

    def _build_plan(
        self,
        output_directory: str | Path,
        *,
        environment: str,
        branch: str,
        commit_sha: str,
        factory_project_id: str,
        work_item_id: str,
        previous_deployment_id: str | None = None,
    ) -> tuple[list[StaticAsset], dict[str, str], dict[str, Any]]:
        if environment not in {"preview", "staging", "production"}:
            raise CloudflarePagesError("environment must be preview, staging, or production")
        if not isinstance(branch, str) or not _BRANCH.fullmatch(branch) or ".." in branch.split("/"):
            raise CloudflarePagesError("deployment branch is invalid")
        if not isinstance(commit_sha, str) or not _SHA.fullmatch(commit_sha):
            raise CloudflarePagesError("commit_sha must be a lowercase Git SHA")
        if not isinstance(factory_project_id, str) or not factory_project_id.strip():
            raise CloudflarePagesError("Factory project_id is required for deployment approval")
        if not isinstance(work_item_id, str) or not work_item_id.strip():
            raise CloudflarePagesError("WorkItem ID is required for deployment approval")
        project = self.config.project_names[environment]
        assets = _scan_static_output(output_directory)
        content_manifest = {asset.path: asset.sha256 for asset in assets}
        content_manifest_digest = hashlib.sha256(
            json.dumps(content_manifest, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if previous_deployment_id is not None and not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            previous_deployment_id,
        ):
            raise CloudflarePagesError("previous_deployment_id must be a deployment UUID")
        if environment == "preview" and previous_deployment_id is not None:
            raise CloudflarePagesError("preview deployments do not support rollback targets")
        plan = {
            "provider_id": "cloudflare_pages",
            "environment": environment,
            "target_id": project,
            "branch": branch,
            "commit_sha": commit_sha,
            "artifact_digest": content_manifest_digest,
            "previous_deployment_id": previous_deployment_id or "none",
            "profile": "static_spa",
        }
        plan_digest = hashlib.sha256(
            json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        scope = {
            "project_id": factory_project_id,
            "work_item_id": work_item_id,
            "provider_id": "cloudflare_pages",
            "target_id": project,
            "environment": environment,
            "branch": branch,
            "commit_sha": commit_sha,
            "artifact_digest": content_manifest_digest,
            "plan_digest": plan_digest,
            "previous_deployment_id": previous_deployment_id or "none",
        }
        return assets, scope, {
            **plan,
            "plan_digest": plan_digest,
            "content_manifest_sha256": content_manifest_digest,
        }

    def plan_static(
        self,
        output_directory: str | Path,
        *,
        environment: str,
        branch: str,
        commit_sha: str,
        factory_project_id: str,
        work_item_id: str,
        previous_deployment_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a no-network deployment plan suitable for an exact approval request."""
        _, scope, plan = self._build_plan(
            output_directory,
            environment=environment,
            branch=branch,
            commit_sha=commit_sha,
            factory_project_id=factory_project_id,
            work_item_id=work_item_id,
            previous_deployment_id=previous_deployment_id,
        )
        return {"action": f"deploy.{environment}", "subject_digest": plan["plan_digest"], "scope": scope, **plan}

    def deploy_static(
        self,
        output_directory: str | Path,
        *,
        environment: str,
        branch: str,
        commit_sha: str,
        approval_id: str,
        factory_project_id: str,
        work_item_id: str,
        previous_deployment_id: str | None = None,
    ) -> dict[str, Any]:
        """Upload prebuilt assets after consuming exact-scope approval; never run a build."""
        project = self.config.project_names.get(environment)
        if project is None:
            raise CloudflarePagesError("environment must be preview, staging, or production")
        assets, approval_scope, plan = self._build_plan(
            output_directory,
            environment=environment,
            branch=branch,
            commit_sha=commit_sha,
            factory_project_id=factory_project_id,
            work_item_id=work_item_id,
            previous_deployment_id=previous_deployment_id,
        )
        if not self.qualification_check():
            raise CloudflarePagesError(
                "deployment blocked: the current sandbox environment is not qualified"
            )
        if self.authorizer is None:
            raise CloudflarePagesError("deployment is disabled without an approval authorizer")
        if not isinstance(approval_id, str) or not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", approval_id
        ):
            raise CloudflarePagesError("approval_id must be a UUID")
        try:
            authorization = self.authorizer.consume(
                approval_id=approval_id,
                action=f"deploy.{environment}",
                subject_digest=plan["plan_digest"],
                scope=approval_scope,
            )
        except Exception as error:
            raise CloudflarePagesError("exact deployment approval could not be consumed") from error
        if not isinstance(authorization, dict) or authorization.get("consumed") is not True:
            raise CloudflarePagesError("deployment approval was not consumed")
        if authorization.get("idempotent") is True:
            raise DuplicateDeploymentRunError(
                "approval already has a deployment run; refusing a duplicate provider deployment"
            )

        provider_environment = "preview" if environment == "preview" else "production"
        upload_token = self.get_upload_token(project)
        hashes = sorted({asset.provider_hash for asset in assets})
        missing_response = self._api(
            "POST", "/pages/assets/check-missing", token=upload_token,
            body=json.dumps({"hashes": hashes}, separators=(",", ":")).encode(),
        )
        missing = missing_response.get("result")
        if not isinstance(missing, list) or any(not isinstance(item, str) for item in missing):
            raise CloudflarePagesError("Pages asset check returned an invalid missing-hash list")
        missing_set = set(missing)
        by_hash = {asset.provider_hash: asset for asset in assets}
        if not missing_set.issubset(by_hash):
            raise CloudflarePagesError("Pages asset check returned hashes outside the requested manifest")

        batch: list[dict[str, Any]] = []
        batch_bytes = 0
        for digest in sorted(missing_set):
            asset = by_hash[digest]
            value = base64.b64encode(asset.content).decode("ascii")
            item = {
                "base64": True,
                "key": digest,
                "metadata": {"contentType": asset.content_type},
                "value": value,
            }
            encoded_size = len(json.dumps(item, separators=(",", ":")).encode())
            if batch and batch_bytes + encoded_size > _MAX_BATCH_BYTES:
                self._upload_batch(upload_token, batch)
                batch, batch_bytes = [], 0
            if encoded_size > _MAX_BATCH_BYTES:
                raise CloudflarePagesError("one encoded asset exceeds the upload batch limit")
            batch.append(item)
            batch_bytes += encoded_size
        if batch:
            self._upload_batch(upload_token, batch)

        self._api(
            "POST", "/pages/assets/upsert-hashes", token=upload_token,
            body=json.dumps({"hashes": hashes}, separators=(",", ":")).encode(),
        )
        manifest = {asset.path: asset.provider_hash for asset in assets}
        boundary = "sf-" + uuid.uuid4().hex
        fields = {
            "manifest": json.dumps(manifest, sort_keys=True, separators=(",", ":")),
            "environment": provider_environment,
            "branch": branch,
            "commit_hash": commit_sha,
            "commit_dirty": "false",
        }
        body = self._multipart(fields, boundary)
        created = self._api(
            "POST",
            f"/accounts/{self.config.account_id}/pages/projects/{urllib.parse.quote(project, safe='')}/deployments",
            body=body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        result = created.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("id"), str) or not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            result.get("id", ""),
        ):
            raise CloudflarePagesError("Pages deployment response is missing a valid deployment UUID")
        deployment_url = result.get("url")
        if not isinstance(deployment_url, str):
            raise CloudflarePagesError("Pages deployment response is missing its URL")
        self._validate_deployment_url(deployment_url)
        return {
            "provider": "cloudflare_pages",
            "environment": environment,
            "project": project,
            "deployment_id": result["id"],
            "url": deployment_url,
            "asset_count": len(assets),
            "uploaded_asset_count": len(missing_set),
            "manifest_sha256": hashlib.sha256(
                json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "content_manifest_sha256": plan["content_manifest_sha256"],
            "plan_digest": plan["plan_digest"],
            "deployment_run_id": authorization.get("deployment_run_id"),
            "provider_stage": result.get("latest_stage", {}),
            "build_executed_by_provider": False,
        }

    def deploy_and_verify(
        self,
        output_directory: str | Path,
        *,
        environment: str,
        branch: str,
        commit_sha: str,
        approval_id: str,
        factory_project_id: str,
        work_item_id: str,
        previous_deployment_id: str | None = None,
        health_path: str = "/",
        timeout_seconds: int = 600,
        poll_interval_seconds: int = 5,
    ) -> dict[str, Any]:
        """Deploy, wait for provider success, run HTTPS health check, and roll back on failure."""
        project = self.config.project_names.get(environment)
        if project is None:
            raise CloudflarePagesError("environment must be preview, staging, or production")
        previous = None
        if previous_deployment_id is not None:
            if environment == "preview":
                raise CloudflarePagesError("preview deployments do not support rollback targets")
            previous = self.get_deployment(project, previous_deployment_id)
            previous_stage = previous.get("latest_stage")
            if not isinstance(previous_stage, dict) or previous_stage.get("status") != "success":
                raise CloudflarePagesError("rollback target must be a previously successful deployment")
            previous_url = previous.get("url")
            if not isinstance(previous_url, str):
                raise CloudflarePagesError("rollback target is missing its deployment URL")
            self._validate_deployment_url(previous_url)

        created = self.deploy_static(
            output_directory,
            environment=environment,
            branch=branch,
            commit_sha=commit_sha,
            approval_id=approval_id,
            factory_project_id=factory_project_id,
            work_item_id=work_item_id,
            previous_deployment_id=previous_deployment_id,
        )
        try:
            self.wait_for_deployment(
                project, created["deployment_id"],
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
            )
        except CloudflarePagesError as error:
            return {
                **created,
                "status": "failed" if environment == "preview" else "recovery_required",
                "reason": str(error),
                "rollback_status": "provider_status_unconfirmed",
            }

        try:
            health = self.health_check(created["url"], path=health_path)
        except Exception as error:
            health = {
                "healthy": False,
                "status_code": None,
                "error": type(error).__name__,
            }
        if health["healthy"]:
            return {**created, "status": "healthy", "health_check": health, "rollback_status": "not_needed"}

        if environment == "preview" or previous is None:
            return {
                **created,
                "status": "recovery_required" if environment != "preview" else "failed",
                "health_check": health,
                "rollback_status": "unavailable_no_previous_release",
            }

        try:
            rolled_back = self.rollback(environment, previous_deployment_id)
            rollback_id = rolled_back.get("id", previous_deployment_id)
            rollback_url = rolled_back.get("url", previous["url"])
            self._validate_deployment_url(rollback_url)
            self.wait_for_deployment(
                project, rollback_id,
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
            )
            rollback_health = self.health_check(rollback_url, path=health_path)
            if rollback_health["healthy"]:
                return {
                    **created,
                    "status": "rolled_back",
                    "health_check": health,
                    "rollback_status": "success",
                    "rollback_deployment_id": rollback_id,
                    "rollback_url": rollback_url,
                    "rollback_health_check": rollback_health,
                }
            return {
                **created,
                "status": "recovery_required",
                "health_check": health,
                "rollback_status": "rollback_health_check_failed",
                "rollback_health_check": rollback_health,
            }
        except Exception as error:
            return {
                **created,
                "status": "recovery_required",
                "health_check": health,
                "rollback_status": "failed",
                "rollback_error": type(error).__name__,
            }

    def _upload_batch(self, token: str, batch: list[dict[str, Any]]) -> None:
        self._api(
            "POST", "/pages/assets/upload", token=token,
            body=json.dumps(batch, separators=(",", ":")).encode(),
        )

    @staticmethod
    def _multipart(fields: dict[str, str], boundary: str) -> bytes:
        chunks: list[bytes] = []
        for name, value in fields.items():
            if name not in {"manifest", "environment", "branch", "commit_hash", "commit_dirty"}:
                raise CloudflarePagesError("unsupported Pages deployment form field")
            chunks.extend([
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
                value.encode("utf-8"),
                b"\r\n",
            ])
        chunks.append(f"--{boundary}--\r\n".encode())
        return b"".join(chunks)

    @staticmethod
    def _validate_deployment_url(value: str) -> None:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https" or not parsed.hostname
            or not parsed.hostname.endswith(".pages.dev")
            or parsed.username or parsed.password or parsed.port not in {None, 443}
            or parsed.query or parsed.fragment
        ):
            raise CloudflarePagesError("provider returned a deployment URL outside the Pages domain")

    def get_deployment(self, project: str, deployment_id: str) -> dict[str, Any]:
        if not isinstance(deployment_id, str) or not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", deployment_id
        ):
            raise CloudflarePagesError("deployment_id must be a UUID")
        response = self._api(
            "GET",
            f"/accounts/{self.config.account_id}/pages/projects/{urllib.parse.quote(project, safe='')}/deployments/{deployment_id}",
        )
        result = response.get("result")
        if not isinstance(result, dict):
            raise CloudflarePagesError("Pages deployment lookup returned an invalid result")
        return result

    def wait_for_deployment(
        self,
        project: str,
        deployment_id: str,
        *,
        timeout_seconds: int = 600,
        poll_interval_seconds: int = 5,
    ) -> dict[str, Any]:
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 900:
            raise CloudflarePagesError("deployment timeout must be between 1 and 900 seconds")
        if type(poll_interval_seconds) is not int or not 1 <= poll_interval_seconds <= 30:
            raise CloudflarePagesError("poll interval must be between 1 and 30 seconds")
        deadline = time.monotonic() + timeout_seconds
        while True:
            result = self.get_deployment(project, deployment_id)
            stage = result.get("latest_stage")
            status = stage.get("status") if isinstance(stage, dict) else None
            if status == "success":
                return result
            if status in {"failure", "canceled"}:
                raise CloudflarePagesError(f"Pages deployment ended with status {status}")
            if time.monotonic() >= deadline:
                raise CloudflarePagesError("Pages deployment polling timed out")
            time.sleep(poll_interval_seconds)

    def rollback(self, environment: str, deployment_id: str) -> dict[str, Any]:
        if environment not in {"staging", "production"}:
            raise CloudflarePagesError("Pages rollback is supported only for staging and production projects")
        if not isinstance(deployment_id, str) or not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", deployment_id
        ):
            raise CloudflarePagesError("rollback target must be a deployment UUID")
        project = self.config.project_names[environment]
        response = self._api(
            "POST",
            f"/accounts/{self.config.account_id}/pages/projects/{urllib.parse.quote(project, safe='')}/deployments/{deployment_id}/rollback",
            body=b"",
            content_type="application/json",
        )
        result = response.get("result")
        if not isinstance(result, dict):
            raise CloudflarePagesError("Pages rollback response is invalid")
        return result

    def health_check(self, url: str, *, path: str = "/") -> dict[str, Any]:
        self._validate_deployment_url(url)
        segments = [] if path == "/" else path[1:].split("/") if isinstance(path, str) else []
        if (
            not isinstance(path, str) or not path.startswith("/") or path.startswith("//")
            or "\\" in path or "?" in path or "#" in path
            or any(part in {"", ".", ".."} for part in segments)
            or any(ord(char) < 32 for char in path)
        ):
            raise CloudflarePagesError("health-check path must be a safe absolute path")
        target = url.rstrip("/") + path
        response = self.transport.request(
            "GET", target,
            headers={"Accept": "text/html,application/json", "User-Agent": "software-factory-health-check/1"},
            body=None, timeout=self.config.request_timeout_seconds,
        )
        return {"healthy": response.status == 200, "status_code": response.status, "url": target}
