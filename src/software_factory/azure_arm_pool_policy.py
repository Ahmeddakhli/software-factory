"""Trusted Azure Resource Manager verifier for Dynamic Sessions pool policy.

This verifier is read-only. It fails closed unless ARM confirms the exact pool
is healthy, PythonLTS, single-session, egress-disabled, and has no session
managed identity exposure.
"""
from __future__ import annotations

import json
import re
import uuid
from urllib.parse import urlsplit

from software_factory.azure_sessions import AzureSessionError, HttpTransport, TokenProvider

_ARM_AUDIENCE = "https://management.azure.com/"
_ARM_API_VERSION = "2026-01-01"
_HOST_SUFFIX = ".dynamicsessions.io"
_RESOURCE_GROUP = re.compile(r"^[A-Za-z0-9_.()-]{1,90}$")
_POOL_NAME = re.compile(r"^[a-z][a-z0-9]{2,62}$")


class AzureArmPoolPolicyVerifier:
    """Verify pool settings from ARM on every use; never trust caller-supplied claims."""

    def __init__(self, *, token_provider: TokenProvider, transport: HttpTransport, timeout_seconds: int = 15):
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be between 1 and 60")
        self.token_provider = token_provider
        self.transport = transport
        self.timeout_seconds = timeout_seconds

    def verify_pool(self, pool_endpoint: str) -> dict[str, object]:
        if not isinstance(pool_endpoint, str) or not pool_endpoint:
            raise AzureSessionError("pool endpoint must be a non-empty string")
        try:
            parsed = urlsplit(pool_endpoint)
            parsed_port = parsed.port
        except ValueError as error:
            raise AzureSessionError("pool endpoint is malformed") from error
        if (
            parsed.scheme != "https" or not parsed.hostname
            or not parsed.hostname.endswith(_HOST_SUFFIX) or parsed_port is not None
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment
        ):
            raise AzureSessionError("pool endpoint is not a valid Azure Dynamic Sessions endpoint")

        parts = parsed.path.rstrip("/").split("/")
        if (
            len(parts) != 7 or parts[0] != ""
            or parts[1].lower() != "subscriptions"
            or parts[3].lower() != "resourcegroups"
            or parts[5].lower() != "sessionpools"
            or not _RESOURCE_GROUP.fullmatch(parts[4])
            or not _POOL_NAME.fullmatch(parts[6])
        ):
            raise AzureSessionError("pool endpoint has an invalid Azure resource path")
        try:
            subscription_id = str(uuid.UUID(parts[2]))
        except (ValueError, AttributeError) as error:
            raise AzureSessionError("pool endpoint subscription ID is invalid") from error

        resource_id = (
            f"/subscriptions/{subscription_id}/resourceGroups/{parts[4]}"
            f"/providers/Microsoft.App/sessionPools/{parts[6]}"
        )
        url = "https://management.azure.com" + resource_id + "?api-version=" + _ARM_API_VERSION
        token = self.token_provider.get_token(_ARM_AUDIENCE)
        if not isinstance(token, str) or not token:
            raise AzureSessionError("ARM token provider returned an empty Entra token")
        response = self.transport.request(
            "GET", url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            body=None, timeout=self.timeout_seconds,
        )
        if response.status != 200:
            raise AzureSessionError(f"Azure ARM pool verification returned HTTP {response.status}")
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise AzureSessionError("Azure ARM returned invalid pool JSON") from error
        if not isinstance(payload, dict):
            raise AzureSessionError("Azure ARM returned an unexpected pool response")
        if str(payload.get("id", "")).rstrip("/").casefold() != resource_id.casefold():
            raise AzureSessionError("Azure ARM resource ID does not match the configured pool")

        properties = payload.get("properties")
        if not isinstance(properties, dict):
            raise AzureSessionError("Azure ARM pool properties are missing")
        endpoint = properties.get("poolManagementEndpoint")
        if not isinstance(endpoint, str):
            raise AzureSessionError("Azure pool management endpoint is missing")
        try:
            actual_endpoint = urlsplit(endpoint)
            actual_port = actual_endpoint.port
        except ValueError as error:
            raise AzureSessionError("Azure pool management endpoint is malformed") from error
        if (
            actual_endpoint.scheme != "https"
            or actual_endpoint.hostname != parsed.hostname
            or actual_port is not None
            or actual_endpoint.username is not None
            or actual_endpoint.password is not None
            or actual_endpoint.query or actual_endpoint.fragment
            or actual_endpoint.path.rstrip("/").casefold() != parsed.path.rstrip("/").casefold()
        ):
            raise AzureSessionError("Azure pool management endpoint does not match the configured endpoint")

        identity = payload.get("identity")
        if identity is not None and (
            not isinstance(identity, dict)
            or identity.get("type") not in (None, "None")
            or bool(identity.get("userAssignedIdentities"))
        ):
            raise AzureSessionError("Azure pool has a managed identity assigned")
        identity_settings = properties.get("managedIdentitySettings", [])
        if not isinstance(identity_settings, list) or identity_settings:
            raise AzureSessionError("Azure session managed identity settings are not empty")

        network = properties.get("sessionNetworkConfiguration")
        scale = properties.get("scaleConfiguration")
        if not isinstance(network, dict) or network.get("status") != "EgressDisabled":
            raise AzureSessionError("Azure session pool egress is not disabled")
        if properties.get("containerType") != "PythonLTS":
            raise AzureSessionError("Azure session pool is not PythonLTS")
        if properties.get("poolManagementType") != "Dynamic":
            raise AzureSessionError("Azure session pool is not dynamically managed")
        if properties.get("provisioningState") != "Succeeded":
            raise AzureSessionError("Azure session pool is not in Succeeded state")
        if not isinstance(scale, dict) or type(scale.get("maxConcurrentSessions")) is not int:
            raise AzureSessionError("Azure session pool concurrency setting is missing")
        if scale["maxConcurrentSessions"] != 1:
            raise AzureSessionError("Azure session pool must be capped at one concurrent session")

        return {
            "network_status": "EgressDisabled",
            "managed_identity_available": False,
            "max_concurrent_sessions": 1,
            "container_type": "PythonLTS",
            "pool_management_type": "Dynamic",
            "provisioning_state": "Succeeded",
            "resource_id": resource_id,
            "policy_source": "azure-resource-manager",
            "policy_api_version": _ARM_API_VERSION,
            "verified": True,
        }



class AzureCliTokenProvider:
    """Acquire Factory-side Entra tokens from an existing Azure CLI login."""

    _ALLOWED_AUDIENCES = {
        "https://management.azure.com/",
        "https://dynamicsessions.io",
    }

    def __init__(
        self,
        *,
        subscription_id: str,
        executable: str | None = None,
        timeout_seconds: int = 20,
    ) -> None:
        try:
            normalized_subscription = str(uuid.UUID(subscription_id))
        except (ValueError, AttributeError) as error:
            raise ValueError("subscription_id must be a UUID") from error
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be between 1 and 60")
        import shutil

        self.executable = executable or shutil.which("az")
        if not self.executable:
            raise AzureSessionError("Azure CLI executable 'az' was not found")
        self.subscription_id = normalized_subscription
        self.timeout_seconds = timeout_seconds

    def get_token(self, audience: str) -> str:
        import json
        import os
        import subprocess
        from pathlib import Path

        if audience not in self._ALLOWED_AUDIENCES:
            raise AzureSessionError("Azure CLI token audience is not allowed")
        command = [
            self.executable,
            "account",
            "get-access-token",
            "--resource",
            audience,
            "--subscription",
            self.subscription_id,
            "--output",
            "json",
            "--only-show-errors",
        ]
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(Path.home()),
        }
        azure_config_dir = os.environ.get("AZURE_CONFIG_DIR")
        if azure_config_dir:
            env["AZURE_CONFIG_DIR"] = azure_config_dir
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                check=False,
                shell=False,
                env=env,
            )
        except subprocess.TimeoutExpired as error:
            raise AzureSessionError("Azure CLI token request timed out") from error
        except OSError as error:
            raise AzureSessionError("Azure CLI token request could not be started") from error
        if completed.returncode != 0:
            raise AzureSessionError(
                "Azure CLI token request failed; run az login and verify read-only access"
            )
        if len(completed.stdout.encode("utf-8")) > 64 * 1024:
            raise AzureSessionError("Azure CLI token response exceeded 64 KiB")
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise AzureSessionError("Azure CLI returned invalid token JSON") from error
        token = payload.get("accessToken") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise AzureSessionError("Azure CLI response did not contain an access token")
        return token
