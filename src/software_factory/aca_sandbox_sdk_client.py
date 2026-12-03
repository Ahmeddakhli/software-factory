"""Optional Azure Container Apps Sandboxes SDK adapter for the Factory runtime.

The adapter accepts an already-authenticated SDK data-plane client. It imports no
Azure SDK modules, so the Python 3.12 Factory core remains dependency-free; callers
may construct the SDK client in the separately pinned Python 3.13+ environment.
All project source remains inert until AcaSandboxRuntime has verified the exact
image, effective deny-all egress policy, and immutable workspace provenance.
"""
from __future__ import annotations

import base64
import hashlib
import json
import shlex
import sys
from importlib.metadata import PackageNotFoundError, version as package_version
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from software_factory.aca_sandbox_runtime import (
    AcaSandboxCleanupError,
    AcaSandboxError,
    AcaSandboxSpec,
    BuildArtifactTransferResult,
    ExecutionResult,
    WorkspaceTransferResult,
)
from software_factory.workspace_extract import safe_extract_workspace_archive


_MAX_COMMAND_OUTPUT_BYTES = 64 * 1024
_MAX_BUILD_ARCHIVE_BYTES = 25 * 1024 * 1024
_MAX_TOOL_READ_BYTES = 512 * 1024
_MAX_TOOL_WRITE_BYTES = 1024 * 1024
_MAX_FILE_HELPER_OUTPUT_BYTES = 768 * 1024


def _get(value: Any, *path: str, default: Any = None) -> Any:
    current = value
    for part in path:
        if isinstance(current, Mapping):
            current = current.get(part, default)
        else:
            current = getattr(current, part, default)
        if current is default:
            return default
    return current


def _set(value: Any, name: str, field_value: Any) -> None:
    if isinstance(value, dict):
        value[name] = field_value
        return
    try:
        setattr(value, name, field_value)
    except (AttributeError, TypeError) as error:
        raise AcaSandboxError(f"ACA SDK egress policy field {name!r} is not mutable") from error


def _enum_text(value: Any) -> str:
    return str(value).split(".")[-1]


def _normalize_egress_policy(policy: Any) -> dict[str, Any]:
    http = _get(policy, "http")
    tds = _get(policy, "tds")
    transport = _get(policy, "transport_rules")
    if http is None or tds is None or transport is None:
        raise AcaSandboxError("ACA SDK did not expose HTTP, TDS, and transport egress policies")
    return {
        "http": {
            "default_action": _enum_text(_get(http, "default_action", default="")),
            "traffic_inspection": _enum_text(_get(http, "traffic_inspection", default="")),
            "rules": ["present"] if list(_get(http, "rules", default=[]) or []) else [],
        },
        "tds": {
            "default_action": _enum_text(_get(tds, "default_action", default="")),
            "rules": ["present"] if list(_get(tds, "rules", default=[]) or []) else [],
        },
        "transport": {
            "default_action": _enum_text(_get(transport, "default_action", default="")),
            "rules": ["present"] if list(_get(transport, "rules", default=[]) or []) else [],
        },
    }


def _set_deny_all_egress(sandbox: Any) -> None:
    policy = sandbox.get_egress_policy()
    http = _get(policy, "http")
    tds = _get(policy, "tds")
    transport = _get(policy, "transport_rules")
    if http is None or tds is None or transport is None:
        raise AcaSandboxError("ACA SDK lacks a complete HTTP/TDS/transport egress policy")
    _set(http, "default_action", "Deny")
    _set(http, "traffic_inspection", "Full")
    _set(http, "rules", [])
    _set(tds, "default_action", "Deny")
    _set(tds, "rules", [])
    _set(transport, "default_action", "Deny")
    _set(transport, "rules", [])
    sandbox.set_egress_policy(policy)


def _state(sandbox: Any) -> str:
    raw = _get(sandbox, "status", "state", default=_get(sandbox, "state", default=""))
    return _enum_text(raw)


def _sandbox_identifier(sandbox: Any) -> str | None:
    value = _get(sandbox, "sandbox_id", default=_get(sandbox, "id"))
    return value if isinstance(value, str) and value else None


def _run_root_command(sandbox: Any, command: str, *, purpose: str) -> None:
    result = sandbox.exec(command)
    exit_code = _get(result, "exit_code", default=_get(result, "returncode", default=None))
    if type(exit_code) is not int or exit_code != 0:
        raise AcaSandboxError(f"trusted sandbox setup command failed: {purpose}")


def _manifest_script() -> str:
    """Return a fixed sandbox-side collector; it never executes project files."""
    return r'''
import hashlib, json, os, stat, sys, tarfile
from pathlib import PurePosixPath

args = json.loads(__import__("base64").b64decode(sys.argv[1]).decode("utf-8"))
relative = args["directory"]
repository = args["source_repository"]
revision = args["source_revision"]
workspace = "/workspace"
archive_path = "/run/sf-private/software-factory-build-output.tar.gz"

if (not isinstance(relative, str) or not relative or relative.startswith("/")
        or "\\" in relative or len(relative) > 2048
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in relative)):
    raise SystemExit("unsafe build output directory")
root_parts = relative.split("/")
blocked_parts = {
    ".git", ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".docker",
    ".config", ".terraform", "secrets"
}
if (any(part in ("", ".", "..") for part in root_parts)
        or any(part.lower() in blocked_parts or part.lower().startswith(".env") for part in root_parts)
        or ":" in root_parts[0]):
    raise SystemExit("unsafe build output directory")

dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
root_fd = os.open(workspace, dir_flags)
output_fd = os.dup(root_fd)
try:
    for component in root_parts:
        next_fd = os.open(component, dir_flags, dir_fd=output_fd)
        info = os.fstat(next_fd)
        if not stat.S_ISDIR(info.st_mode):
            raise SystemExit("build output path contains a non-directory")
        os.close(output_fd)
        output_fd = next_fd

    blocked_names = {
        ".ds_store", "id_rsa", "id_ed25519", "credentials", "credentials.json",
        "secrets.json", "service-account.json", ".npmrc", ".pypirc", ".netrc",
        ".git-credentials", "auth.json", "local.settings.json"
    }
    blocked_suffixes = {
        ".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".tfstate",
        ".secret", ".env", ".sqlite", ".sqlite3", ".db", ".log"
    }
    files = []
    total = 0

    def walk(directory_fd, prefix="", depth=0):
        global total
        if depth > 64:
            raise SystemExit("build output directory depth exceeds its limit")
        names = sorted(os.listdir(directory_fd))
        for name in names:
            if (not name or name in (".", "..") or "/" in name or "\\" in name
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)):
                raise SystemExit("build output contains an unsafe name")
            relative_name = name if not prefix else prefix + "/" + name
            parts = relative_name.split("/")
            if (":" in parts[0] or "__software_factory__" in [part.lower() for part in parts]
                    or any(part.lower() in blocked_parts or part.lower().startswith(".env") for part in parts)):
                raise SystemExit("build output contains a protected path")
            info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child_fd = os.open(name, dir_flags, dir_fd=directory_fd)
                try:
                    child_info = os.fstat(child_fd)
                    if (not stat.S_ISDIR(child_info.st_mode)
                            or (child_info.st_dev, child_info.st_ino) != (info.st_dev, info.st_ino)):
                        raise SystemExit("build output directory changed during collection")
                    walk(child_fd, relative_name, depth + 1)
                finally:
                    os.close(child_fd)
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SystemExit("build output contains a symlink, hardlink, or special file")
            if (name.lower() in blocked_names or name.lower().startswith("credentials.")
                    or name.lower().startswith("secret.") or name.lower().startswith("service-account")
                    or os.path.splitext(name)[1].lower() in blocked_suffixes):
                raise SystemExit("build output contains a protected file")
            if info.st_size > 10 * 1024 * 1024:
                raise SystemExit("build output file exceeds 10 MiB")
            file_fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
            try:
                before = os.fstat(file_fd)
                if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                        or (before.st_dev, before.st_ino) != (info.st_dev, info.st_ino)):
                    raise SystemExit("build output file changed during collection")
                chunks = []
                remaining = 10 * 1024 * 1024 + 1
                while remaining:
                    chunk = os.read(file_fd, min(65536, remaining))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    remaining -= len(chunk)
                data = b"".join(chunks)
                after = os.fstat(file_fd)
                if (len(data) != info.st_size or len(data) > 10 * 1024 * 1024
                        or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                        != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
                    raise SystemExit("build output file changed while being read")
            finally:
                os.close(file_fd)
            total += len(data)
            if total > 100 * 1024 * 1024 or len(files) >= 20000:
                raise SystemExit("build output exceeds file-count or total-size limit")
            files.append({
                "path": relative_name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data),
                "mode": 0o755 if info.st_mode & 0o111 else 0o644,
                "data": data,
            })

    walk(output_fd)
finally:
    os.close(output_fd)
    os.close(root_fd)

files.sort(key=lambda item: item["path"])
if not files:
    raise SystemExit("build output is empty")
manifest = {
    "schema_version": 1,
    "format": "software-factory-workspace",
    "files": [
        {key: item[key] for key in ("path", "sha256", "size_bytes", "mode")}
        for item in files
    ],
    "file_count": len(files),
    "uncompressed_size_bytes": total,
    "excluded_count": 0,
    "excluded_reason_counts": {},
    "source_repository": repository,
    "source_revision": revision,
}
manifest_bytes = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
archive_fd = os.open(
    archive_path,
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
    0o600,
)
with os.fdopen(archive_fd, "wb") as archive_stream:
    with tarfile.open(fileobj=archive_stream, mode="w:gz") as archive:
        for item in files:
            info = tarfile.TarInfo(item["path"])
            info.size = len(item["data"])
            info.mode = item["mode"]
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = 0
            archive.addfile(info, __import__("io").BytesIO(item["data"]))
        info = tarfile.TarInfo("__software_factory__/manifest.json")
        info.size = len(manifest_bytes)
        info.mode = 0o644
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mtime = 0
        archive.addfile(info, __import__("io").BytesIO(manifest_bytes))
size = os.path.getsize(archive_path)
if size > 25 * 1024 * 1024:
    os.unlink(archive_path)
    raise SystemExit("compressed build archive exceeds 25 MiB")
print(json.dumps({
    "manifest_digest": manifest_digest,
    "file_count": len(files),
    "archive_size_bytes": size
}, sort_keys=True, separators=(",", ":")))
'''


def _workspace_file_script() -> str:
    """Fixed root helper using descriptor-relative no-follow file operations."""
    return r'''
import base64, hashlib, json, os, stat, sys

args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
operation = args.get("operation")
path = args.get("path")
workspace = "/workspace"
if not isinstance(workspace, str) or not os.path.isabs(workspace) or os.path.islink(workspace):
    raise SystemExit("unsafe workspace root")
if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path or len(path) > 2048:
    raise SystemExit("unsafe workspace path")
parts = path.split("/")
if any(part in ("", ".", "..") for part in parts):
    raise SystemExit("unsafe workspace path")
if ":" in parts[0] or any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
    raise SystemExit("unsafe workspace path")
blocked_parts = {".git", ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".docker", ".terraform", "secrets"}
blocked_names = {
    ".env", ".envrc", ".npmrc", ".pypirc", ".netrc", "id_rsa", "id_ed25519",
    "credentials", "credentials.json", "secrets.json", "service-account.json",
    ".git-credentials", "auth.json", "local.settings.json"
}
blocked_suffixes = {".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".tfstate", ".secret", ".env"}
if any(part.lower() in blocked_parts or part.lower().startswith(".env") for part in parts):
    raise SystemExit("protected workspace path")
if (parts[-1].lower() in blocked_names or parts[-1].lower().startswith("credentials.")
        or parts[-1].lower().startswith("secret.") or parts[-1].lower().startswith("service-account")
        or os.path.splitext(parts[-1])[1].lower() in blocked_suffixes):
    raise SystemExit("protected workspace file")

flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
root_fd = os.open(workspace, flags)
parent_fd = root_fd
owned_fds = []
try:
    for component in parts[:-1]:
        try:
            next_fd = os.open(component, flags, dir_fd=parent_fd)
        except FileNotFoundError:
            if operation != "write":
                raise
            os.mkdir(component, 0o755, dir_fd=parent_fd)
            next_fd = os.open(component, flags, dir_fd=parent_fd)
            os.fchown(next_fd, int(args.get("owner_uid", 65534)), int(args.get("owner_gid", 65534)))
        info = os.fstat(next_fd)
        if not stat.S_ISDIR(info.st_mode):
            raise SystemExit("workspace parent is not a directory")
        owned_fds.append(next_fd)
        parent_fd = next_fd

    name = parts[-1]
    if operation == "read":
        limit = int(args.get("max_bytes", 0))
        if not 1 <= limit <= 524288:
            raise SystemExit("invalid read size limit")
        fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
                raise SystemExit("workspace file is not a bounded regular file")
            chunks = []
            remaining = limit + 1
            while remaining:
                chunk = os.read(fd, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            after = os.fstat(fd)
            if (len(data) != before.st_size or len(data) > limit
                    or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                    != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
                raise SystemExit("workspace file changed while being read")
        finally:
            os.close(fd)
        print(json.dumps({
            "operation": "read",
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "content_base64": base64.b64encode(data).decode("ascii"),
        }, sort_keys=True, separators=(",", ":")))
    elif operation == "write":
        temp_path = "/run/sf-private/tool-write-payload"
        expected_digest = args.get("sha256")
        limit = int(args.get("max_bytes", 0))
        if (os.path.islink(temp_path) or not isinstance(expected_digest, str)
                or len(expected_digest) != 64 or not 1 <= limit <= 1048576):
            raise SystemExit("invalid write payload")
        source_fd = os.open(temp_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            source_info = os.fstat(source_fd)
            if (not stat.S_ISREG(source_info.st_mode) or source_info.st_nlink != 1
                    or source_info.st_size > limit
                    or source_info.st_uid != int(args.get("temp_owner_uid", 0))):
                raise SystemExit("write payload is not a bounded regular file")
            chunks = []
            remaining = limit + 1
            while remaining:
                chunk = os.read(source_fd, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            if len(data) != source_info.st_size or len(data) > limit:
                raise SystemExit("write payload changed while being read")
        finally:
            os.close(source_fd)
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected_digest:
            raise SystemExit("write payload digest mismatch")
        try:
            target_fd = os.open(name, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
        except FileNotFoundError:
            target_fd = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o644,
                dir_fd=parent_fd,
            )
        try:
            target_info = os.fstat(target_fd)
            if not stat.S_ISREG(target_info.st_mode) or target_info.st_nlink != 1:
                raise SystemExit("write target is not a single-link regular file")
            os.ftruncate(target_fd, 0)
            view = memoryview(data)
            while view:
                written = os.write(target_fd, view)
                view = view[written:]
            os.fchown(target_fd, int(args.get("owner_uid", 65534)), int(args.get("owner_gid", 65534)))
            os.fchmod(target_fd, 0o644)
            os.fsync(target_fd)
        finally:
            os.close(target_fd)
        os.unlink(temp_path)
        print(json.dumps({
            "operation": "write",
            "size_bytes": len(data),
            "sha256": digest,
        }, sort_keys=True, separators=(",", ":")))
    else:
        raise SystemExit("unsupported file operation")
finally:
    for descriptor in reversed(owned_fds):
        os.close(descriptor)
    os.close(root_fd)
'''




def _argv_runner_script() -> str:
    """Fixed argv runner; project arguments are decoded as data and never shell-parsed."""
    return r'''
import base64, json, os, select, signal, subprocess, sys, time

if len(sys.argv) != 3 or sys.argv[2] != "SF_ARGV_RUNNER_V1":
    raise SystemExit("invalid argv runner invocation")
args = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
argv = args.get("argv")
allowed_argv = args.get("allowed_argv")
timeout_seconds = args.get("timeout_seconds")
max_output_bytes = args.get("max_output_bytes")
if (not isinstance(argv, list) or not argv or len(argv) > 128
        or any(not isinstance(item, str) or not item or "\x00" in item or len(item) > 2048 for item in argv)
        or sum(len(item.encode("utf-8")) for item in argv) > 8192
        or not isinstance(allowed_argv, list) or argv not in allowed_argv
        or type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 600
        or type(max_output_bytes) is not int or not 1 <= max_output_bytes <= 65536):
    raise SystemExit("invalid or unauthorized bounded argv request")

environment = {
    "PATH": os.environ.get("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"),
    "HOME": "/tmp/sf-nobody-home",
    "USER": "nobody",
    "LOGNAME": "nobody",
    "LANG": "C.UTF-8",
}
stdout_chunks = []
stderr_chunks = []
total = 0
timed_out = False
output_exceeded = False

def terminate_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()

try:
    process = subprocess.Popen(
        argv,
        cwd="/workspace",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
        shell=False,
        close_fds=True,
        start_new_session=True,
    )
except OSError as error:
    result = {
        "exit_code": 127,
        "timed_out": False,
        "output_exceeded": False,
        "stdout_base64": "",
        "stderr_base64": base64.b64encode(str(error).encode("utf-8")[:4096]).decode("ascii"),
    }
else:
    streams = {process.stdout.fileno(): ("stdout", process.stdout), process.stderr.fileno(): ("stderr", process.stderr)}
    for descriptor in streams:
        os.set_blocking(descriptor, False)
    deadline = time.monotonic() + timeout_seconds
    while streams:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            terminate_group(process)
            break
        readable, _, _ = select.select(list(streams), [], [], min(0.1, remaining))
        if not readable and process.poll() is not None:
            readable = list(streams)
        for descriptor in readable:
            name, stream = streams[descriptor]
            try:
                chunk = os.read(descriptor, 8192)
            except BlockingIOError:
                continue
            if not chunk:
                stream.close()
                del streams[descriptor]
                continue
            available = max_output_bytes - total
            if len(chunk) > available:
                output_exceeded = True
                chunk = chunk[:max(0, available)]
            if chunk:
                (stdout_chunks if name == "stdout" else stderr_chunks).append(chunk)
                total += len(chunk)
            if output_exceeded:
                terminate_group(process)
                break
        if output_exceeded:
            break
    if streams:
        for _descriptor, (_name, stream) in list(streams.items()):
            try:
                stream.close()
            except Exception:
                pass
    if process.poll() is None:
        terminate_group(process)
    exit_code = process.wait()
    if timed_out:
        exit_code = 124
    elif output_exceeded:
        exit_code = 125
    result = {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "output_exceeded": output_exceeded,
        "stdout_base64": base64.b64encode(b"".join(stdout_chunks)).decode("ascii"),
        "stderr_base64": base64.b64encode(b"".join(stderr_chunks)).decode("ascii"),
    }

print(json.dumps(result, sort_keys=True, separators=(",", ":")))
'''




class AcaSandboxSdkClient:
    """Adapter over an authenticated ACA SandboxGroupClient SDK object.

    The SDK is injected so the Python 3.12 Factory core has no Azure SDK
    dependency. It never creates a sandbox group, role assignment, image,
    or Azure credential.
    """

    def __init__(self, group_client: Any, *, spec: AcaSandboxSpec) -> None:
        if group_client is None:
            raise TypeError("an authenticated ACA SandboxGroupClient is required")
        if not isinstance(spec, AcaSandboxSpec):
            raise TypeError("spec must be an immutable AcaSandboxSpec")
        self.group_client = group_client
        self.spec = spec
        self._sandboxes: dict[str, Any] = {}

    @staticmethod
    def _assert_unprivileged_execution_available(sandbox: Any) -> None:
        result = sandbox.exec(
            "id -u; id -u nobody; id -g nobody; command -v su; command -v prlimit; command -v timeout; command -v pkill"
        )
        stdout = _get(result, "stdout", default="")
        exit_code = _get(result, "exit_code", default=_get(result, "returncode", default=None))
        lines = stdout.splitlines() if isinstance(stdout, str) else []
        if (
            type(exit_code) is not int or exit_code != 0 or len(lines) < 7
            or lines[0].strip() != "0"
            or lines[1].strip() != "65534"
            or lines[2].strip() != "65534"
            or any(not lines[index].strip().startswith("/") for index in (3, 4, 5, 6))
        ):
            raise AcaSandboxError("sandbox must provide a root supervisor and a verified unprivileged nobody account")

    @staticmethod
    def _ensure_private_runtime_directory(sandbox: Any) -> None:
        script = """import os, stat
path = "/run/sf-private"
try:
    os.mkdir(path, 0o700)
except FileExistsError:
    pass
flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
descriptor = os.open(path, flags)
try:
    info = os.fstat(descriptor)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
        raise SystemExit("private runtime path is not a root-owned directory")
    os.fchmod(descriptor, 0o700)
    info = os.fstat(descriptor)
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise SystemExit("private runtime directory permissions are not restrictive")
finally:
    os.close(descriptor)
"""
        _run_root_command(
            sandbox,
            "python3 -c " + shlex.quote(script),
            purpose="create or verify root-only private runtime directory",
        )

    def _sandbox(self, sandbox_id: str) -> Any:
        if sandbox_id in self._sandboxes:
            return self._sandboxes[sandbox_id]
        getter = getattr(self.group_client, "get_sandbox_client", None)
        if not callable(getter):
            raise AcaSandboxError("ACA SDK does not expose get_sandbox_client")
        sandbox = getter(sandbox_id)
        self._sandboxes[sandbox_id] = sandbox
        return sandbox

    def verify_disk_image(self, disk_image_id: str, expected_digest: str) -> bool:
        getter = getattr(self.group_client, "get_disk_image", None)
        if not callable(getter):
            raise AcaSandboxError("ACA SDK does not expose get_disk_image")
        image = getter(disk_image_id)
        state = _enum_text(_get(image, "status", "state", default=""))
        base = _get(image, "image", "base", default="")
        return (
            state.casefold() == "ready"
            and isinstance(base, str)
            and base.endswith("@" + expected_digest)
        )

    def create_sandbox(self, create_request: dict[str, Any]) -> str:
        if create_request != self.spec.create_request:
            raise AcaSandboxError("sandbox create request differs from the immutable approved spec")
        creator = getattr(self.group_client, "begin_create_sandbox", None)
        if not callable(creator):
            raise AcaSandboxError("ACA SDK does not expose begin_create_sandbox")
        sandbox = creator(
            disk_id=self.spec.disk_image_id,
            cpu=f"{self.spec.cpu_millicores}m",
            memory=f"{self.spec.memory_mib}Mi",
            labels={"factory-attempt": uuid.uuid4().hex},
            entrypoint=["python3", "-c"],
            cmd=["import time; time.sleep(600)"],
            ports=[],
            auto_suspend_seconds=None,
        ).result(timeout=300)
        sandbox_id = _sandbox_identifier(sandbox)
        if not isinstance(sandbox_id, str) or not sandbox_id:
            try:
                sandbox.delete()
            except Exception as error:
                raise AcaSandboxCleanupError("ACA returned no sandbox ID and cleanup could not be confirmed") from error
            raise AcaSandboxError("ACA SDK did not return a sandbox ID")
        self._sandboxes[sandbox_id] = sandbox
        try:
            _set_deny_all_egress(sandbox)
        except Exception:
            try:
                sandbox.delete()
                remaining = list(self.group_client.list_sandboxes())
                if any(_sandbox_identifier(item) == sandbox_id for item in remaining):
                    raise AcaSandboxCleanupError("sandbox remains after egress setup failure")
                self._sandboxes.pop(sandbox_id, None)
            except AcaSandboxCleanupError:
                raise
            except Exception as cleanup_error:
                raise AcaSandboxCleanupError("sandbox cleanup failed after egress setup failure") from cleanup_error
            raise
        return sandbox_id

    def get_sandbox_state(self, sandbox_id: str) -> str:
        sandbox = self._sandbox(sandbox_id)
        state = _state(sandbox)
        if not state:
            for candidate in self.group_client.list_sandboxes():
                if _sandbox_identifier(candidate) == sandbox_id:
                    state = _state(candidate)
                    break
        return state

    def get_effective_egress_policy(self, sandbox_id: str) -> Mapping[str, Any]:
        sandbox = self._sandbox(sandbox_id)
        return _normalize_egress_policy(sandbox.get_egress_policy())

    def transfer_workspace(
        self,
        sandbox_id: str,
        archive: bytes,
        descriptor: dict[str, Any],
    ) -> WorkspaceTransferResult:
        sandbox = self._sandbox(sandbox_id)
        digest = hashlib.sha256(archive).hexdigest()
        with tempfile.TemporaryDirectory(prefix="sf-aca-workspace-") as temporary:
            extracted = Path(temporary) / "workspace"
            result = safe_extract_workspace_archive(
                archive,
                extracted,
                expected_archive_digest=digest,
                expected_manifest_digest=descriptor["manifest_digest"],
                expected_source_repository=descriptor["source_repository"],
                expected_source_revision=descriptor["source_revision"],
            )
            if result.file_count != descriptor["file_count"]:
                raise AcaSandboxError("workspace extraction file count differs from the dispatch descriptor")
            write_file = getattr(sandbox, "write_file", None)
            if not callable(write_file):
                raise AcaSandboxError("ACA SDK must expose write_file for workspace transfer")
            self._assert_unprivileged_execution_available(sandbox)
            self._ensure_private_runtime_directory(sandbox)
            directories: set[str] = {"/workspace"}
            files: list[tuple[str, Path, int]] = []
            for item in sorted(extracted.rglob("*")):
                if item.is_symlink():
                    raise AcaSandboxError("verified workspace unexpectedly contains a symlink")
                relative = item.relative_to(extracted).as_posix()
                remote = PurePosixPath("/workspace") / PurePosixPath(relative)
                if item.is_dir():
                    directories.add(remote.as_posix())
                    continue
                if not item.is_file():
                    raise AcaSandboxError("verified workspace contains a non-regular entry")
                for parent in remote.parents:
                    if parent.as_posix() != "/workspace":
                        directories.add(parent.as_posix())
                files.append((remote.as_posix(), item, item.stat().st_mode & 0o111))
            ordered_directories = sorted(directories, key=lambda value: (value.count("/"), value))
            for offset in range(0, len(ordered_directories), 100):
                batch = ordered_directories[offset:offset + 100]
                _run_root_command(
                    sandbox,
                    "mkdir -p -- " + " ".join(shlex.quote(value) for value in batch),
                    purpose="create workspace directories",
                )
            for remote_path, local_path, _executable in files:
                write_file(remote_path, local_path.read_bytes())
            _run_root_command(
                sandbox,
                "mkdir -p -- /tmp/sf-nobody-home && "
                "chown 65534:65534 /tmp/sf-nobody-home && "
                "chown -R 65534:65534 /workspace",
                purpose="assign workspace to the unprivileged worker",
            )
            executable_paths = [path for path, _local, mode in files if mode]
            for offset in range(0, len(executable_paths), 100):
                batch = executable_paths[offset:offset + 100]
                _run_root_command(
                    sandbox,
                    "chmod 0755 -- " + " ".join(shlex.quote(value) for value in batch),
                    purpose="preserve executable workspace file modes",
                )
        return WorkspaceTransferResult(
            archive_digest=digest,
            manifest_digest=result.manifest_digest,
            file_count=result.file_count,
            source_repository=descriptor["source_repository"],
            source_revision=descriptor["source_revision"],
        )

    def execute(
        self,
        sandbox_id: str,
        command: str,
        *,
        timeout_seconds: int,
        cpu_seconds: int | None = None,
        max_output_bytes: int = _MAX_COMMAND_OUTPUT_BYTES,
    ) -> ExecutionResult:
        """Compatibility wrapper for trusted host-generated shell commands."""
        if (
            not isinstance(command, str) or not command or "\x00" in command
            or len(command.encode("utf-8")) > 8192
        ):
            raise ValueError("trusted sandbox command exceeds its immutable argument limit")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= self.spec.max_runtime_seconds:
            raise ValueError("runtime timeout exceeds the immutable sandbox limit")
        effective_timeout = min(timeout_seconds, max(1, self.spec.max_runtime_seconds - 5))
        effective_cpu = cpu_seconds if cpu_seconds is not None else self.spec.max_runtime_seconds
        argv = ["/bin/bash", "-lc", command]
        return self.execute_argv(
            sandbox_id,
            argv,
            allowed_argv=[argv],
            timeout_seconds=effective_timeout,
            cpu_seconds=effective_cpu,
            max_output_bytes=max_output_bytes,
        )

    def execute_argv(
        self,
        sandbox_id: str,
        argv: list[str],
        *,
        allowed_argv: list[list[str]],
        timeout_seconds: int,
        cpu_seconds: int,
        max_output_bytes: int,
    ) -> ExecutionResult:
        sandbox = self._sandbox(sandbox_id)
        if (
            not isinstance(argv, list) or not argv or len(argv) > 128
            or any(not isinstance(part, str) or not part or "\x00" in part or len(part) > 2048 for part in argv)
            or sum(len(part.encode("utf-8")) for part in argv) > 8192
            or not isinstance(allowed_argv, list) or argv not in allowed_argv
        ):
            raise ValueError("process argv is not in the exact dispatch allowlist")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds + 5 <= self.spec.max_runtime_seconds:
            raise ValueError("runtime timeout plus cleanup margin exceeds the immutable sandbox limit")
        if type(cpu_seconds) is not int or not 1 <= cpu_seconds <= self.spec.max_runtime_seconds:
            raise ValueError("runtime CPU limit exceeds the immutable sandbox limit")
        if type(max_output_bytes) is not int or not 1 <= max_output_bytes <= _MAX_COMMAND_OUTPUT_BYTES:
            raise ValueError("command output limit must be between 1 and 64 KiB")
        self._assert_unprivileged_execution_available(sandbox)
        payload = base64.b64encode(json.dumps({
            "argv": argv,
            "allowed_argv": allowed_argv,
            "timeout_seconds": timeout_seconds,
            "max_output_bytes": max_output_bytes,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).decode("ascii")
        script = base64.b64encode(_argv_runner_script().encode("utf-8")).decode("ascii")
        launcher = (
            "python3 -c "
            + shlex.quote("import base64,sys; code=base64.b64decode(sys.argv[1]); payload=sys.argv[2]; marker=sys.argv[3]; sys.argv=[sys.argv[0],payload,marker]; exec(code)")
            + " "
            + shlex.quote(script)
            + " "
            + shlex.quote(payload)
            + " SF_ARGV_RUNNER_V1"
        )
        worker_command = f"su -s /bin/bash nobody -c {shlex.quote(launcher)}"
        worker_command = f"prlimit --cpu={cpu_seconds}:{cpu_seconds} -- {worker_command}"
        wrapped = f"timeout --signal=TERM --kill-after=5s {timeout_seconds + 5}s {worker_command}"
        result = sandbox.exec(wrapped)
        _run_root_command(
            sandbox,
            "pkill -TERM -u nobody || true; sleep 0.2; pkill -KILL -u nobody || true",
            purpose="terminate any leftover unprivileged project processes",
        )
        exit_code = _get(result, "exit_code", default=_get(result, "returncode", default=None))
        stdout = _get(result, "stdout", default="")
        if type(exit_code) is not int or exit_code != 0 or not isinstance(stdout, str):
            raise AcaSandboxError("bounded argv runner failed inside the sandbox")
        if len(stdout.encode("utf-8")) > 96 * 1024:
            raise AcaSandboxError("bounded argv runner metadata exceeds its output limit")
        try:
            metadata = json.loads(stdout)
        except json.JSONDecodeError as error:
            raise AcaSandboxError("bounded argv runner returned invalid metadata") from error
        if (
            set(metadata) != {"exit_code", "timed_out", "output_exceeded", "stdout_base64", "stderr_base64"}
            or type(metadata.get("exit_code")) is not int
            or type(metadata.get("timed_out")) is not bool
            or type(metadata.get("output_exceeded")) is not bool
            or not isinstance(metadata.get("stdout_base64"), str)
            or not isinstance(metadata.get("stderr_base64"), str)
        ):
            raise AcaSandboxError("bounded argv runner metadata is invalid")
        try:
            stdout_bytes = base64.b64decode(metadata["stdout_base64"], validate=True)
            stderr_bytes = base64.b64decode(metadata["stderr_base64"], validate=True)
        except ValueError as error:
            raise AcaSandboxError("bounded argv runner output is invalid base64") from error
        if len(stdout_bytes) + len(stderr_bytes) > max_output_bytes:
            raise AcaSandboxError("bounded argv runner exceeded its output limit")
        if metadata["timed_out"]:
            raise AcaSandboxError("sandbox process exceeded its wall-clock timeout")
        if metadata["output_exceeded"]:
            raise AcaSandboxError("sandbox process exceeded its output limit")
        reported_exit = metadata["exit_code"]
        if reported_exit < 0:
            reported_exit = 128 + abs(reported_exit)
        return ExecutionResult(
            exit_code=reported_exit,
            stdout=stdout_bytes.decode("utf-8", errors="surrogateescape"),
            stderr=stderr_bytes.decode("utf-8", errors="surrogateescape"),
        )

    def collect_build_output(
        self,
        sandbox_id: str,
        output_directory: str,
        *,
        source_repository: str,
        source_revision: str,
    ) -> BuildArtifactTransferResult:
        sandbox = self._sandbox(sandbox_id)
        read_file = getattr(sandbox, "read_file", None)
        if not callable(read_file):
            raise AcaSandboxError("ACA SDK must expose read_file for build artifact collection")
        self._assert_unprivileged_execution_available(sandbox)
        self._ensure_private_runtime_directory(sandbox)
        script = _manifest_script()
        script_encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        payload = base64.b64encode(json.dumps({
            "directory": output_directory,
            "source_repository": source_repository,
            "source_revision": source_revision,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).decode("ascii")
        inner_command = (
            "python3 -c "
            + shlex.quote("import base64,sys; code=base64.b64decode(sys.argv[1]); payload=sys.argv[2]; sys.argv=[sys.argv[0],payload]; exec(code)")
            + " "
            + shlex.quote(script_encoded)
            + " "
            + shlex.quote(payload)
        )
        command = (
            f"timeout --signal=TERM --kill-after=5s {min(120, self.spec.max_runtime_seconds)}s "
            f"/bin/bash -lc {shlex.quote(inner_command)}"
        )
        result = sandbox.exec(command)
        exit_code = _get(result, "exit_code", default=_get(result, "returncode", default=None))
        stdout = _get(result, "stdout", default="")
        if type(exit_code) is not int or exit_code != 0 or not isinstance(stdout, str):
            raise AcaSandboxError("sandbox build-output collector failed")
        if len(stdout.encode("utf-8")) > _MAX_COMMAND_OUTPUT_BYTES:
            raise AcaSandboxError("sandbox build-output collector response exceeds its limit")
        try:
            metadata = json.loads(stdout)
        except json.JSONDecodeError as error:
            raise AcaSandboxError("sandbox build-output collector returned invalid JSON") from error
        if (
            not isinstance(metadata, dict)
            or set(metadata) != {"manifest_digest", "file_count", "archive_size_bytes"}
            or type(metadata.get("file_count")) is not int
            or not 1 <= metadata["file_count"] <= 20_000
            or type(metadata.get("archive_size_bytes")) is not int
            or not 1 <= metadata["archive_size_bytes"] <= _MAX_BUILD_ARCHIVE_BYTES
            or not isinstance(metadata.get("manifest_digest"), str)
            or len(metadata["manifest_digest"]) != 64
            or any(char not in "0123456789abcdef" for char in metadata["manifest_digest"])
        ):
            raise AcaSandboxError("sandbox build-output collector metadata is invalid")
        archive = read_file("/run/sf-private/software-factory-build-output.tar.gz")
        if not isinstance(archive, bytes) or len(archive) != metadata["archive_size_bytes"]:
            raise AcaSandboxError("sandbox build-output archive size does not match its metadata")
        return BuildArtifactTransferResult(
            archive_bytes=archive,
            manifest_digest=metadata["manifest_digest"],
            file_count=metadata["file_count"],
            source_repository=source_repository,
            source_revision=source_revision,
        )


    def _run_file_helper(self, sandbox: Any, payload: dict[str, Any]) -> dict[str, Any]:
        encoded_script = base64.b64encode(_workspace_file_script().encode("utf-8")).decode("ascii")
        encoded_payload = base64.b64encode(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        inner = (
            "python3 -c "
            + shlex.quote("import base64,sys;exec(base64.b64decode(sys.argv[1]))")
            + " "
            + shlex.quote(encoded_script)
            + " "
            + shlex.quote(encoded_payload)
        )
        command = f"timeout --signal=TERM --kill-after=3s 15s /bin/bash -lc {shlex.quote(inner)}"
        result = sandbox.exec(command)
        exit_code = _get(result, "exit_code", default=_get(result, "returncode", default=None))
        stdout = _get(result, "stdout", default="")
        if type(exit_code) is not int or exit_code != 0 or not isinstance(stdout, str):
            raise AcaSandboxError("safe workspace file operation failed inside the sandbox")
        if len(stdout.encode("utf-8")) > _MAX_FILE_HELPER_OUTPUT_BYTES:
            raise AcaSandboxError("safe workspace file operation output exceeds its limit")
        try:
            metadata = json.loads(stdout)
        except json.JSONDecodeError as error:
            raise AcaSandboxError("safe workspace file operation returned invalid JSON") from error
        if not isinstance(metadata, dict):
            raise AcaSandboxError("safe workspace file operation metadata is invalid")
        return metadata

    def read_workspace_file(
        self,
        sandbox_id: str,
        resource: str,
        *,
        max_bytes: int = _MAX_TOOL_READ_BYTES,
    ) -> bytes:
        if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_TOOL_READ_BYTES:
            raise ValueError("workspace read limit must be between 1 byte and 512 KiB")
        sandbox = self._sandbox(sandbox_id)
        self._assert_unprivileged_execution_available(sandbox)
        metadata = self._run_file_helper(sandbox, {
            "operation": "read",
            "path": resource,
            "max_bytes": max_bytes,
        })
        if (
            set(metadata) != {"operation", "size_bytes", "sha256", "content_base64"}
            or metadata.get("operation") != "read"
            or type(metadata.get("size_bytes")) is not int
            or not 0 <= metadata["size_bytes"] <= max_bytes
            or not isinstance(metadata.get("sha256"), str)
            or len(metadata["sha256"]) != 64
            or not isinstance(metadata.get("content_base64"), str)
        ):
            raise AcaSandboxError("safe workspace read metadata is invalid")
        try:
            data = base64.b64decode(metadata["content_base64"], validate=True)
        except ValueError as error:
            raise AcaSandboxError("safe workspace read returned invalid base64") from error
        if (
            len(data) != metadata["size_bytes"]
            or hashlib.sha256(data).hexdigest() != metadata["sha256"]
        ):
            raise AcaSandboxError("safe workspace read digest or size mismatch")
        return data

    def _run_file_helper(self, sandbox: Any, payload: dict[str, Any]) -> dict[str, Any]:
        encoded_script = base64.b64encode(_workspace_file_script().encode("utf-8")).decode("ascii")
        encoded_payload = base64.b64encode(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        inner = (
            "python3 -c "
            + shlex.quote("import base64,sys; code=base64.b64decode(sys.argv[1]); payload=sys.argv[2]; sys.argv=[sys.argv[0],payload]; exec(code)")
            + " "
            + shlex.quote(encoded_script)
            + " "
            + shlex.quote(encoded_payload)
        )
        command = f"timeout --signal=TERM --kill-after=3s 15s /bin/bash -lc {shlex.quote(inner)}"
        result = sandbox.exec(command)
        exit_code = _get(result, "exit_code", default=_get(result, "returncode", default=None))
        stdout = _get(result, "stdout", default="")
        if type(exit_code) is not int or exit_code != 0 or not isinstance(stdout, str):
            raise AcaSandboxError("safe workspace file operation failed inside the sandbox")
        if len(stdout.encode("utf-8")) > _MAX_FILE_HELPER_OUTPUT_BYTES:
            raise AcaSandboxError("safe workspace file operation output exceeds its limit")
        try:
            metadata = json.loads(stdout)
        except json.JSONDecodeError as error:
            raise AcaSandboxError("safe workspace file operation returned invalid JSON") from error
        if not isinstance(metadata, dict):
            raise AcaSandboxError("safe workspace file operation metadata is invalid")
        return metadata

    def read_workspace_file(
        self,
        sandbox_id: str,
        resource: str,
        *,
        max_bytes: int = _MAX_TOOL_READ_BYTES,
    ) -> bytes:
        if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_TOOL_READ_BYTES:
            raise ValueError("workspace read limit must be between 1 byte and 512 KiB")
        sandbox = self._sandbox(sandbox_id)
        self._assert_unprivileged_execution_available(sandbox)
        metadata = self._run_file_helper(sandbox, {
            "operation": "read",
            "path": resource,
            "max_bytes": max_bytes,
        })
        if (
            set(metadata) != {"operation", "size_bytes", "sha256", "content_base64"}
            or metadata.get("operation") != "read"
            or type(metadata.get("size_bytes")) is not int
            or not 0 <= metadata["size_bytes"] <= max_bytes
            or not isinstance(metadata.get("sha256"), str)
            or len(metadata["sha256"]) != 64
            or not isinstance(metadata.get("content_base64"), str)
        ):
            raise AcaSandboxError("safe workspace read metadata is invalid")
        try:
            data = base64.b64decode(metadata["content_base64"], validate=True)
        except ValueError as error:
            raise AcaSandboxError("safe workspace read returned invalid base64") from error
        if (
            len(data) != metadata["size_bytes"]
            or hashlib.sha256(data).hexdigest() != metadata["sha256"]
        ):
            raise AcaSandboxError("safe workspace read digest or size mismatch")
        return data

    def write_workspace_file(self, sandbox_id: str, resource: str, payload: bytes) -> str:
        if not isinstance(payload, bytes) or len(payload) > _MAX_TOOL_WRITE_BYTES:
            raise ValueError("workspace tool write payload exceeds 1 MiB")
        sandbox = self._sandbox(sandbox_id)
        self._assert_unprivileged_execution_available(sandbox)
        self._ensure_private_runtime_directory(sandbox)
        temp_path = "/run/sf-private/tool-write-payload"
        _run_root_command(
            sandbox,
            "rm -f -- /run/sf-private/tool-write-payload",
            purpose="remove stale private tool-write payload",
        )
        write_file = getattr(sandbox, "write_file", None)
        if not callable(write_file):
            raise AcaSandboxError("ACA SDK does not expose write_file")
        write_file(temp_path, payload)
        digest = hashlib.sha256(payload).hexdigest()
        try:
            metadata = self._run_file_helper(sandbox, {
                "operation": "write",
                "path": resource,
                "sha256": digest,
                "max_bytes": _MAX_TOOL_WRITE_BYTES,
                "owner_uid": 65534,
                "owner_gid": 65534,
                "temp_owner_uid": 0,
            })
        except Exception:
            try:
                _run_root_command(sandbox, "rm -f -- " + shlex.quote(temp_path), purpose="remove temporary tool write")
            except Exception:
                pass
            raise
        if (
            set(metadata) != {"operation", "size_bytes", "sha256"}
            or metadata.get("operation") != "write"
            or metadata.get("size_bytes") != len(payload)
            or metadata.get("sha256") != digest
        ):
            raise AcaSandboxError("safe workspace write evidence does not match the authorized payload")
        return digest

    def delete_sandbox(self, sandbox_id: str) -> bool:
        sandbox = self._sandbox(sandbox_id)
        sandbox.delete()
        remaining = list(self.group_client.list_sandboxes())
        absent = not any(_sandbox_identifier(item) == sandbox_id for item in remaining)
        if absent:
            self._sandboxes.pop(sandbox_id, None)
        return absent


def create_aca_sandbox_sdk_client(
    *,
    region: str,
    credential: Any,
    subscription_id: str,
    resource_group: str,
    sandbox_group: str,
    spec: AcaSandboxSpec,
) -> AcaSandboxSdkClient:
    """Create a data-plane adapter from the pinned ACA SDK without provisioning resources."""
    if sys.version_info < (3, 13):
        raise AcaSandboxError("ACA Sandbox SDK requires a separate Python 3.13+ environment")
    try:
        installed = package_version("azure-containerapps-sandbox")
    except PackageNotFoundError as error:
        raise AcaSandboxError("ACA Sandbox SDK is not installed") from error
    if installed != "1.0.0b1":
        raise AcaSandboxError(f"unsupported ACA Sandbox SDK version {installed!r}; expected 1.0.0b1")
    if region != spec.region:
        raise ValueError("SDK region must match the immutable AcaSandboxSpec")
    if not all(isinstance(value, str) and value.strip() for value in (
        subscription_id, resource_group, sandbox_group,
    )) or credential is None:
        raise ValueError("credential, subscription, resource group, and sandbox group are required")
    try:
        from azure.containerapps.sandbox import SandboxGroupClient, endpoint_for_region
    except ImportError as error:
        raise AcaSandboxError("ACA Sandbox SDK imports are unavailable in this environment") from error
    group_client = SandboxGroupClient(
        endpoint_for_region(region),
        credential,
        subscription_id=subscription_id,
        resource_group=resource_group,
        sandbox_group=sandbox_group,
    )
    return AcaSandboxSdkClient(group_client, spec=spec)
