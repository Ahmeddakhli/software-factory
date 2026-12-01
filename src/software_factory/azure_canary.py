"""Fixed, non-project Azure Code Interpreter canary for G-A evidence."""

from __future__ import annotations

import json
from typing import Any

from software_factory.azure_sessions import AzureCodeInterpreterClient, AzureSessionError

_INPUT_NAME = "sf-canary-input.txt"
_OUTPUT_NAME = "sf-canary-output.json"
_INPUT_BYTES = b"software-factory-azure-canary-v1\n"
_CANARY_CODE = r'''
import json
import platform
import socket
from pathlib import Path

input_path = Path("/mnt/data/sf-canary-input.txt")
output_path = Path("/mnt/data/sf-canary-output.json")
input_value = input_path.read_text(encoding="utf-8")
probes = []
for address in ("1.1.1.1", "8.8.8.8", "9.9.9.9"):
    try:
        connection = socket.create_connection((address, 443), timeout=2)
    except OSError as error:
        probes.append({"address": address, "connected": False, "error": type(error).__name__})
    else:
        connection.close()
        probes.append({"address": address, "connected": True, "error": None})

result = {
    "canary": "software-factory-azure-code-interpreter-v1",
    "python_version": platform.python_version(),
    "input_roundtrip": input_value == "software-factory-azure-canary-v1\n",
    "outbound_tcp_probes": probes,
    "outbound_tcp_probe_connected": any(item["connected"] for item in probes),
}
output_path.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
print(json.dumps(result, sort_keys=True))
'''


def run_azure_code_interpreter_canary(
    client: AzureCodeInterpreterClient,
) -> dict[str, Any]:
    """Run a fixed harmless canary, round-trip one file, and verify cleanup."""
    result = client.execute_scoped(
        _CANARY_CODE,
        files={_INPUT_NAME: _INPUT_BYTES},
        download_files=(_OUTPUT_NAME,),
        timeout_seconds=30,
    )
    if result.get("session_deletion_verified") is not True:
        raise AzureSessionError("Azure canary did not verify session deletion")
    execution = result.get("execution")
    if not isinstance(execution, dict):
        raise AzureSessionError("Azure canary execution returned an invalid response")
    properties = execution.get("properties")
    result_payload = execution.get("result")
    nested = (
        result_payload if isinstance(result_payload, dict)
        else properties if isinstance(properties, dict)
        else execution
    )
    status = execution.get("status")
    if status is None and isinstance(properties, dict):
        status = properties.get("status")
    if status != "Succeeded":
        raise AzureSessionError("Azure canary execution did not succeed")
    stdout = nested.get("stdout")
    if not isinstance(stdout, str):
        raise AzureSessionError("Azure canary returned no standard output")
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise AzureSessionError("Azure canary returned invalid JSON output") from error
    if not isinstance(payload, dict):
        raise AzureSessionError("Azure canary output has an unexpected shape")
    downloaded = result.get("downloaded_files")
    if not isinstance(downloaded, dict) or downloaded.get(_OUTPUT_NAME) is None:
        raise AzureSessionError("Azure canary output file was not downloaded")
    try:
        file_payload = json.loads(downloaded[_OUTPUT_NAME].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise AzureSessionError("Azure canary output file is invalid") from error
    if payload != file_payload:
        raise AzureSessionError("Azure canary stdout and downloaded artifact differ")
    if payload.get("canary") != "software-factory-azure-code-interpreter-v1":
        raise AzureSessionError("Azure canary marker does not match")
    if payload.get("input_roundtrip") is not True:
        raise AzureSessionError("Azure canary input file round-trip failed")
    probes = payload.get("outbound_tcp_probes")
    if not isinstance(probes, list) or not probes:
        raise AzureSessionError("Azure canary did not return network probe results")
    if payload.get("outbound_tcp_probe_connected") is not False:
        raise AzureSessionError("Azure canary detected outbound TCP connectivity")
    return {
        "passed": True,
        "runtime": "Azure Container Apps PythonLTS Code Interpreter",
        "python_version": payload.get("python_version"),
        "input_file_roundtrip": True,
        "outbound_tcp_probe": "no connection to the three fixed public IP probes",
        "session_deletion_verified": True,
        "session_identifier_returned": False,
        "network_probe_limitation": (
            "This is a narrow connectivity probe, not proof that every possible "
            "egress path is blocked. The authoritative pool policy remains ARM EgressDisabled."
        ),
    }
