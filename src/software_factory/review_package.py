"""Fail-closed verification of an independent-review package (SHA256SUMS over a fixed file scope).

The signed ``package_digest`` is the SHA-256 of the exact SHA256SUMS bytes. Every verification
recomputes each listed file hash from disk, so a changed, missing, extra, renamed, symlinked or
traversing path invalidates the qualification. Nothing here signs or trusts anything by itself.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_HEX = re.compile(r"^[0-9a-f]{64}$")
_LINE = re.compile(r"^([0-9a-f]{64})  (\S.*)$")
_MAX_FILE = 8 * 1024 * 1024
_MAX_SUMS = 64 * 1024
_MAX_FILES = 256


class ReviewPackageError(ValueError):
    """Raised when the review package does not match its signed description."""


@dataclass(frozen=True)
class ReviewPackageSpec:
    """Owner-configured scope: where the package lives and exactly which files it must contain."""

    root: Path
    sums_path: str
    required_paths: frozenset[str]
    adapter_path: str
    scope_dirs: tuple[str, ...] = ()  # every .py file under these dirs must be listed (no unlisted extras)
    require_running_tree: bool = False  # every loaded software_factory module must live inside this root

    def __post_init__(self) -> None:
        root = Path(self.root)
        if not root.is_absolute() or root.resolve() != root:
            raise ReviewPackageError("package root must be an absolute path without symlinks")
        object.__setattr__(self, "root", root)
        for rel in (self.sums_path, self.adapter_path, *self.required_paths):
            _canonical_relative(rel)
        if not self.required_paths or len(self.required_paths) > _MAX_FILES:
            raise ReviewPackageError("package scope must contain 1..256 files")
        if self.adapter_path not in self.required_paths:
            raise ReviewPackageError("adapter file must be part of the package scope")
        for directory in self.scope_dirs:
            _canonical_relative(directory)
        if self.sums_path in self.required_paths:
            raise ReviewPackageError("the checksum list cannot list itself")


def _canonical_relative(rel: object) -> str:
    if (
        not isinstance(rel, str) or not rel or len(rel) > 300 or "\x00" in rel or "\\" in rel
        or rel.startswith("/") or any(ord(ch) < 32 for ch in rel)
    ):
        raise ReviewPackageError("package path must be a canonical relative POSIX path")
    parts = PurePosixPath(rel).parts
    if str(PurePosixPath(rel)) != rel or any(part in {"", ".", ".."} for part in parts):
        raise ReviewPackageError("package path must be canonical and must not traverse")
    return rel


def _read_regular(root: Path, rel: str, limit: int) -> bytes:
    _canonical_relative(rel)
    current = root
    parts = PurePosixPath(rel).parts
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except OSError as error:
            raise ReviewPackageError(f"package file is missing: {rel}") from error
        if stat.S_ISLNK(info.st_mode):
            raise ReviewPackageError(f"package path contains a symlink: {rel}")
        last = index == len(parts) - 1
        if last and not stat.S_ISREG(info.st_mode):
            raise ReviewPackageError(f"package entry is not a regular file: {rel}")
        if not last and not stat.S_ISDIR(info.st_mode):
            raise ReviewPackageError(f"package path component is not a directory: {rel}")
    try:
        descriptor = os.open(current, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as error:
        raise ReviewPackageError(f"package file could not be opened safely: {rel}") from error
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ReviewPackageError(f"package entry is not a regular file: {rel}")
        data = b""
        while True:
            chunk = os.read(descriptor, 64 * 1024)
            if not chunk:
                return data
            data += chunk
            if len(data) > limit:
                raise ReviewPackageError(f"package file exceeds the size limit: {rel}")
    finally:
        os.close(descriptor)


def verify_review_package(
    spec: ReviewPackageSpec, *, package_digest: str, adapter_digest: str
) -> dict[str, str]:
    """Return {path: sha256} only if the on-disk package exactly matches the signed digests."""
    if not isinstance(package_digest, str) or not _HEX.fullmatch(package_digest):
        raise ReviewPackageError("package_digest is invalid")
    sums = _read_regular(spec.root, spec.sums_path, _MAX_SUMS)
    if hashlib.sha256(sums).hexdigest() != package_digest:
        raise ReviewPackageError("checksum list does not match the signed package_digest")
    try:
        text = sums.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ReviewPackageError("checksum list is not UTF-8") from error
    if not text.endswith("\n") or "\r" in text:
        raise ReviewPackageError("checksum list must use LF-terminated canonical lines")
    entries: list[tuple[str, str]] = []
    for line in text[:-1].split("\n"):
        match = _LINE.fullmatch(line)
        if match is None:
            raise ReviewPackageError("checksum list contains a non-canonical line")
        entries.append((_canonical_relative(match.group(2)), match.group(1)))
    paths = [path for path, _ in entries]
    if paths != sorted(set(paths)):
        raise ReviewPackageError("checksum list must be sorted without duplicates")
    if set(paths) != set(spec.required_paths):
        raise ReviewPackageError("package file set differs from the required scope (missing or extra files)")
    for directory in spec.scope_dirs:
        unlisted = _files_under(spec.root, directory) - set(paths)
        if unlisted:
            raise ReviewPackageError(f"unlisted file(s) inside the package scope: {sorted(unlisted)[0]}")
    if spec.require_running_tree:
        _check_running_tree(spec)
    verified: dict[str, str] = {}
    for path, expected in entries:
        actual = hashlib.sha256(_read_regular(spec.root, path, _MAX_FILE)).hexdigest()
        if actual != expected:
            raise ReviewPackageError(f"package file was modified after the checksum list: {path}")
        verified[path] = actual
    if verified[spec.adapter_path] != adapter_digest:
        raise ReviewPackageError("adapter file digest differs from the signed adapter_digest")
    return verified


def _files_under(root: Path, rel_dir: str) -> set[str]:
    """Every .py file below rel_dir; symlinks and non-regular entries are refused, caches skipped."""
    found: set[str] = set()
    stack = [rel_dir]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(root / current) as iterator:
                entries = list(iterator)
        except OSError as error:
            raise ReviewPackageError(f"package scope directory is unreadable: {current}") from error
        for entry in entries:
            rel = f"{current}/{entry.name}"
            if entry.is_symlink():
                raise ReviewPackageError(f"package scope contains a symlink: {rel}")
            if entry.is_dir(follow_symlinks=False):
                if entry.name != "__pycache__":
                    stack.append(rel)
            elif entry.name.endswith(".py"):
                found.add(rel)
    return found


def _check_running_tree(spec: ReviewPackageSpec) -> None:
    """The verified tree must be the tree actually imported (not a pristine copy elsewhere)."""
    allowed = [(spec.root / directory).resolve() for directory in spec.scope_dirs] or [spec.root]
    for name, module in list(sys.modules.items()):
        if name != "software_factory" and not name.startswith("software_factory."):
            continue
        file = getattr(module, "__file__", None)
        if not file:
            continue
        path = Path(file).resolve()
        if not any(path == base or base in path.parents for base in allowed):
            raise ReviewPackageError(f"loaded module {name} is outside the verified package tree")
