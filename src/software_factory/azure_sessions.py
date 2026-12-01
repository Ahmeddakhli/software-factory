"""Azure Container Apps Code Interpreter session API client.

The client is disabled unless a trusted pool-policy verifier confirms egress is
disabled, no managed identity is exposed to the session, and concurrency is one.
It is a transport client only; it is not wired into RuntimeSupervisor.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

_AUDIENCE = "https://dynamicsessions.io"
_EXECUTION_API_VERSION = "2025-10-02-preview"
_SESSION_API_VERSION = "2025-02-02-preview"
_ARM_API_VERSION = "2026-07-01"
_ARM_AUDIENCE = "https://management.azure.com"
_SESSION_ID = re.compile(r"^[A-Za-z0-9|&^%$#(){}\[\];<>-]{4,128}$")
_FILENAME = re.compile(r"^[A-Za-z0-9 _.@$&=;,#%^()-]{1,180}$")
_MAX_UPLOAD_BYTES = 128 * 1024 * 1024


class AzureSessionError(RuntimeError):
    """Raised for Azure session API failures or unsafe configuration."""


class AzureSessionCleanupError(AzureSessionError):
    """Raised when a scoped session could not be deleted after use."""


class TokenProvider(Protocol):
    def get_token(self, audience: str) -> str: ...


class PoolPolicyVerifier(Protocol):
    def verify_pool(self, pool_endpoint: str) -> dict[str, Any]: ...


class HttpTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: int,
    ) -> "HttpResponse": ...


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class AzureSessionConfig:
    pool_endpoint: str
    max_execution_seconds: int = 220
    max_upload_bytes: int = _MAX_UPLOAD_BYTES
    max_concurrent_sessions: int = 1

    def __post_init__(self) -> None:
        parsed = urlsplit(self.pool_endpoint)
        path_parts = parsed.path.rstrip("/").split("/")
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or not parsed.hostname.endswith(".dynamicsessions.io")
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or len(path_parts) != 7
            or path_parts[1] != "subscriptions"
            or path_parts[2] == ""
            or path_parts[3] != "resourceGroups"
            or path_parts[4] == ""
            or path_parts[5] != "sessionPools"
            or path_parts[6] == ""
        ):
            raise ValueError("pool_endpoint must be an HTTPS Azure Dynamic Sessions pool endpoint")
        if type(self.max_execution_seconds) is not int or not 1 <= self.max_execution_seconds <= 220:
            raise ValueError("max_execution_seconds must be between 1 and 220")
        if type(self.max_upload_bytes) is not int or not 1 <= self.max_upload_bytes <= _MAX_UPLOAD_BYTES:
            raise ValueError("max_upload_bytes must be between 1 byte and 128 MiB")
        if type(self.max_concurrent_sessions) is not int or self.max_concurrent_sessions != 1:
            raise ValueError("pilot configuration requires exactly one concurrent session")


class UrllibTransport:
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: int,
    ) -> HttpResponse:
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return HttpResponse(
                    status=response.status,
                    headers={key.lower(): value for key, value in response.headers.items()},
                    body=response.read(),
                )
        except urllib.error.HTTPError as error:
            return HttpResponse(
                status=error.code,
                headers={key.lower(): value for key, value in error.headers.items()},
                body=error.read(),
            )


class AzureDefaultCredentialProvider:
    """Optional Azure Identity token provider; credentials stay on the Factory host."""

    def __init__(self):
        try:
            from azure.identity import DefaultAzureCredential
        except ImportError as error:
            raise AzureSessionError(
                "install the optional azure extra to use DefaultAzureCredential"
            ) from error
        self._credential = DefaultAzureCredential()

    def get_token(self, audience: str) -> str:
        if audience not in {_AUDIENCE, _ARM_AUDIENCE}:
            raise AzureSessionError("token audience is not permitted")
        scope = audience.rstrip("/") + "/.default"
        return self._credential.get_token(scope).token

    def close(self) -> None:
        self._credential.close()


class AzureArmPoolPolicyVerifier:
    """Reads the ARM session-pool resource and verifies its security/cost posture."""

    def __init__(
        self,
        token_provider: TokenProvider,
        *,
        transport: HttpTransport | None = None,
    ):
        self.token_provider = token_provider
        self.transport = transport or UrllibTransport()

    def verify_pool(self, pool_endpoint: str) -> dict[str, Any]:
        parsed = urlsplit(pool_endpoint)
        path_parts = parsed.path.rstrip("/").split("/")
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or not parsed.hostname.endswith(".dynamicsessions.io")
            or len(path_parts) != 7
            or path_parts[1] != "subscriptions"
            or path_parts[3] != "resourceGroups"
            or path_parts[5] != "sessionPools"
        ):
            raise AzureSessionError("invalid Azure Dynamic Sessions pool endpoint")
        token = self.token_provider.get_token(_ARM_AUDIENCE)
        if not isinstance(token, str) or not token:
            raise AzureSessionError("ARM token provider returned an empty token")
        query = urllib.parse.urlencode({"api-version": _ARM_API_VERSION})
        url = f"https://management.azure.com{parsed.path}?{query}"
        response = self.transport.request(
            "GET",
            url,
            headers={"Authorization": f"Bearer {token}"},
            body=None,
            timeout=30,
        )
        if response.status != 200:
            detail = response.body[:2048].decode("utf-8", errors="replace")
            raise AzureSessionError(
                f"Azure Resource Manager returned HTTP {response.status}: {detail}"
            )
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise AzureSessionError("Azure Resource Manager returned invalid pool JSON") from error
        if not isinstance(payload, dict):
            raise AzureSessionError("Azure Resource Manager returned an unexpected pool shape")

        properties = payload.get("properties")
        if not isinstance(properties, dict):
            raise AzureSessionError("Azure session pool is missing properties")
        network = properties.get("sessionNetworkConfiguration") or {}
        scale = properties.get("scaleConfiguration") or {}
        lifecycle = (properties.get("dynamicPoolConfiguration") or {}).get("lifecycleConfiguration") or {}
        identity = payload.get("identity") or {}
        identity_type = identity.get("type", "Unknown") if isinstance(identity, dict) else "Unknown"
        identity_settings = properties.get("managedIdentitySettings") or []
        managed_identity_available = (
            identity_type != "None"
            or not isinstance(identity_settings, list)
            or any(
                not isinstance(setting, dict) or setting.get("lifecycle") != "None"
                for setting in identity_settings
            )
        )
        return {
            "network_status": network.get("status"),
            "managed_identity_available": managed_identity_available,
            "max_concurrent_sessions": scale.get("maxConcurrentSessions"),
            "ready_session_instances": scale.get("readySessionInstances", 0),
            "container_type": properties.get("containerType"),
            "pool_management_type": properties.get("poolManagementType"),
            "cooldown_seconds": lifecycle.get("cooldownPeriodInSeconds", 0),
            "lifecycle_type": lifecycle.get("lifecycleType"),
            "resource_id": payload.get("id"),
            "api_version": _ARM_API_VERSION,
        }


class AzureCodeInterpreterClient:
    def __init__(
        self,
        config: AzureSessionConfig,
        *,
        token_provider: TokenProvider,
        pool_policy_verifier: PoolPolicyVerifier,
        transport: HttpTransport | None = None,
    ):
        self.config = config
        self.token_provider = token_provider
        self.pool_policy_verifier = pool_policy_verifier
        self.transport = transport or UrllibTransport()

    @staticmethod
    def new_session_identifier() -> str:
        # UUID hex is 32 alphanumeric characters and contains no user identifiers.
        return uuid.uuid4().hex

    def execute_code(
        self,
        session_id: str,
        code: str,
        *,
        timeout_seconds: int = 220,
    ) -> dict[str, Any]:
        self._assert_pool_policy()
        _validate_session_id(session_id)
        if not isinstance(code, str) or not code.strip():
            raise AzureSessionError("code must be a non-empty string")
        if len(code.encode("utf-8")) > 512 * 1024:
            raise AzureSessionError("inline code exceeds 512 KiB")
        if (
            type(timeout_seconds) is not int
            or not 1 <= timeout_seconds <= self.config.max_execution_seconds
        ):
            raise AzureSessionError("execution timeout exceeds the configured limit")

        body = json.dumps({
            "properties": {
                "codeInputType": "inline",
                "executionType": "synchronous",
                "code": code,
            }
        }, ensure_ascii=False).encode("utf-8")
        response = self._request(
            "POST",
            "executions",
            api_version=_EXECUTION_API_VERSION,
            session_id=session_id,
            body=body,
            content_type="application/json",
            timeout=timeout_seconds + 15,
        )
        return _json_response(response, "code execution")

    def upload_file(self, session_id: str, filename: str, content: bytes) -> dict[str, Any]:
        self._assert_pool_policy()
        _validate_session_id(session_id)
        filename = _validate_filename(filename)
        if not isinstance(content, bytes):
            raise AzureSessionError("file content must be bytes")
        if len(content) > self.config.max_upload_bytes:
            raise AzureSessionError("file exceeds the configured upload limit")
        boundary = "sf-" + uuid.uuid4().hex
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
        response = self._request(
            "POST",
            "files",
            api_version=_EXECUTION_API_VERSION,
            session_id=session_id,
            body=body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        return _json_response(response, "file upload", allow_empty=True)

    def download_file(self, session_id: str, filename: str) -> bytes:
        self._assert_pool_policy()
        _validate_session_id(session_id)
        filename = _validate_filename(filename)
        encoded_name = urllib.parse.quote(filename, safe="")
        response = self._request(
            "GET",
            f"files/{encoded_name}/content",
            api_version=_EXECUTION_API_VERSION,
            session_id=session_id,
        )
        return response.body

    def list_files(self, session_id: str) -> dict[str, Any]:
        self._assert_pool_policy()
        _validate_session_id(session_id)
        response = self._request(
            "GET",
            "files",
            api_version=_EXECUTION_API_VERSION,
            session_id=session_id,
        )
        return _json_response(response, "file listing")

    def get_session(self, session_id: str) -> dict[str, Any]:
        _validate_session_id(session_id)
        response = self._request(
            "GET",
            "session",
            api_version=_SESSION_API_VERSION,
            session_id=session_id,
        )
        return _json_response(response, "session metadata")

    def delete_session(self, session_id: str) -> None:
        _validate_session_id(session_id)
        self._request(
            "DELETE",
            "session",
            api_version=_SESSION_API_VERSION,
            session_id=session_id,
            expected_statuses={200, 202, 204, 404},
        )

    def execute_scoped(
        self,
        code: str,
        *,
        files: dict[str, bytes] | None = None,
        download_files: tuple[str, ...] = (),
        timeout_seconds: int = 220,
    ) -> dict[str, Any]:
        """Allocate one fresh session and always attempt deletion after use."""
        session_id = self.new_session_identifier()
        files = files or {}
        if not isinstance(files, dict) or len(files) > 50:
            raise AzureSessionError("at most 50 files can be uploaded per scoped session")
        total_upload_bytes = sum(
            len(content) for content in files.values() if isinstance(content, bytes)
        )
        if total_upload_bytes > self.config.max_upload_bytes:
            raise AzureSessionError("combined upload size exceeds the configured session limit")
        if not isinstance(download_files, tuple) or len(download_files) > 50:
            raise AzureSessionError("download_files must be a tuple containing at most 50 names")
        for filename in download_files:
            _validate_filename(filename)
        try:
            for filename, content in files.items():
                self.upload_file(session_id, filename, content)
            execution = self.execute_code(
                session_id, code, timeout_seconds=timeout_seconds
            )
            downloaded = {
                filename: self.download_file(session_id, filename)
                for filename in download_files
            }
        except Exception as primary_error:
            try:
                self.delete_session(session_id)
            except Exception as cleanup_error:
                raise AzureSessionCleanupError(
                    f"session work failed and cleanup also failed ({type(cleanup_error).__name__})"
                ) from primary_error
            raise
        self.delete_session(session_id)
        return {
            "execution": execution,
            "downloaded_files": downloaded,
            "session_deleted": True,
            "session_identifier_returned": False,
            "network_requests_performed_by_factory": True,
        }

    def _assert_pool_policy(self) -> None:
        policy = self.pool_policy_verifier.verify_pool(self.config.pool_endpoint)
        if not isinstance(policy, dict):
            raise AzureSessionError("pool policy verifier returned an invalid result")
        if policy.get("network_status") != "EgressDisabled":
            raise AzureSessionError("Azure session pool must have EgressDisabled network status")
        if policy.get("managed_identity_available") is not False:
            raise AzureSessionError("session must not have managed identity access")
        if policy.get("max_concurrent_sessions") != 1:
            raise AzureSessionError("session pool must be capped at one concurrent session")
        if policy.get("ready_session_instances", 0) != 0:
            raise AzureSessionError("session pool must have zero pre-warmed sessions for the pilot")
        if policy.get("pool_management_type") != "Dynamic":
            raise AzureSessionError("session pool must use Dynamic pool management")
        if policy.get("cooldown_seconds", 0) < 300 or policy.get("lifecycle_type") != "Timed":
            raise AzureSessionError("session pool must use a timed cooldown of at least 300 seconds")
        if policy.get("container_type") != "PythonLTS":
            raise AzureSessionError("this adapter supports only the PythonLTS code interpreter pool")

    def _request(
        self,
        method: str,
        path: str,
        *,
        api_version: str,
        session_id: str,
        body: bytes | None = None,
        content_type: str | None = None,
        timeout: int = 30,
        expected_statuses: set[int] | None = None,
    ) -> HttpResponse:
        token = self.token_provider.get_token(_AUDIENCE)
        if not isinstance(token, str) or not token:
            raise AzureSessionError("token provider returned an empty Entra token")
        query = urllib.parse.urlencode({
            "api-version": api_version,
            "identifier": session_id,
        })
        url = f"{self.config.pool_endpoint.rstrip('/')}/{path}?{query}"
        headers = {"Authorization": f"Bearer {token}"}
        if content_type:
            headers["Content-Type"] = content_type
        response = self.transport.request(
            method,
            url,
            headers=headers,
            body=body,
            timeout=timeout,
        )
        accepted = expected_statuses or {200, 201, 202}
        if response.status not in accepted:
            detail = response.body[:2048].decode("utf-8", errors="replace")
            raise AzureSessionError(
                f"Azure Dynamic Sessions API returned HTTP {response.status}: {detail}"
            )
        return response


def _validate_session_id(session_id: str) -> None:
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        raise AzureSessionError("session identifier must be 4-128 supported characters")


def _validate_filename(filename: str) -> str:
    if (
        not isinstance(filename, str)
        or not _FILENAME.fullmatch(filename)
        or filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
    ):
        raise AzureSessionError("filename contains unsupported characters")
    return filename


def _json_response(
    response: HttpResponse,
    operation: str,
    *,
    allow_empty: bool = False,
) -> dict[str, Any]:
    if not response.body and allow_empty:
        return {"completed": True}
    try:
        payload = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise AzureSessionError(f"Azure {operation} returned invalid JSON") from error
    if not isinstance(payload, dict):
        raise AzureSessionError(f"Azure {operation} returned an unexpected response shape")
    return payload



def azure_session_status() -> dict[str, Any]:
    return {
        "provider": "Azure Container Apps Code Interpreter Dynamic Sessions",
        "client": "available",
        "session_pool": "not_configured",
        "pool_policy_verifier": "azure_arm_verifier_available_requires_credentials",
        "network_requirement": "EgressDisabled",
        "managed_identity_in_session": "denied",
        "max_concurrent_sessions": 1,
        "runtime_supervisor_integration": "disabled",
        "worker_execution_enabled": False,
        "cloud_resources_created": False,
    }
