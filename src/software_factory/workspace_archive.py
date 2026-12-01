"""Bounded deterministic gzip/tar helpers for immutable workspace archives."""
from __future__ import annotations

import gzip
import io
import tempfile
import zlib
from contextlib import contextmanager
from typing import Iterator, BinaryIO

_MAX_COMPRESSED_BYTES = 25 * 1024 * 1024
_MAX_TAR_BYTES = 200 * 1024 * 1024


class WorkspaceArchiveError(ValueError):
    """Raised when a compressed workspace archive exceeds or violates its bounds."""


class BoundedGzipWriter:
    """File-like wrapper that caps uncompressed bytes written to a gzip stream."""

    def __init__(self, target: BinaryIO, max_bytes: int = _MAX_TAR_BYTES):
        if type(max_bytes) is not int or max_bytes < 1:
            raise WorkspaceArchiveError("max_bytes must be a positive integer")
        self.target = target
        self.max_bytes = max_bytes
        self.bytes_written = 0

    def write(self, data: bytes) -> int:
        next_size = self.bytes_written + len(data)
        if next_size > self.max_bytes:
            raise WorkspaceArchiveError("uncompressed workspace tar exceeds configured size limit")
        written = self.target.write(data)
        self.bytes_written += written
        return written

    def tell(self) -> int:
        return self.bytes_written

    def flush(self) -> None:
        self.target.flush()


@contextmanager
def open_workspace_tar(
    archive_bytes: bytes,
    *,
    max_archive_bytes: int = _MAX_COMPRESSED_BYTES,
    max_tar_uncompressed_bytes: int = _MAX_TAR_BYTES,
) -> Iterator[tuple[BinaryIO, int]]:
    """Bound gzip expansion and expose a seekable temporary uncompressed tar stream."""
    if not isinstance(archive_bytes, bytes) or not archive_bytes:
        raise WorkspaceArchiveError("workspace archive must be non-empty bytes")
    if type(max_archive_bytes) is not int or max_archive_bytes < 1:
        raise WorkspaceArchiveError("max_archive_bytes must be a positive integer")
    if len(archive_bytes) > max_archive_bytes:
        raise WorkspaceArchiveError("compressed workspace archive exceeds configured size limit")
    if type(max_tar_uncompressed_bytes) is not int or max_tar_uncompressed_bytes < 1:
        raise WorkspaceArchiveError("max_tar_uncompressed_bytes must be a positive integer")

    temporary = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    total = 0
    try:
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(archive_bytes), mode="rb") as compressed:
                while True:
                    chunk = compressed.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_tar_uncompressed_bytes:
                        raise WorkspaceArchiveError(
                            "uncompressed workspace tar exceeds configured size limit"
                        )
                    temporary.write(chunk)
        except WorkspaceArchiveError:
            raise
        except (OSError, EOFError, zlib.error) as error:
            raise WorkspaceArchiveError("workspace gzip archive is malformed") from error
        temporary.seek(0)
        yield temporary, total
    finally:
        temporary.close()
