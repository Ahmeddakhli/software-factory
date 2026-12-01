import gzip
import io

import pytest

from software_factory.workspace_archive import (
    BoundedGzipWriter,
    WorkspaceArchiveError,
    open_workspace_tar,
)


def test_open_workspace_tar_bounds_gzip_expansion():
    compressed = io.BytesIO()
    with gzip.GzipFile(fileobj=compressed, mode="wb", mtime=0) as stream:
        stream.write(b"x" * 4096)

    with pytest.raises(WorkspaceArchiveError, match="uncompressed workspace tar"):
        with open_workspace_tar(
            compressed.getvalue(),
            max_tar_uncompressed_bytes=1024,
        ):
            pass


def test_open_workspace_tar_rejects_corrupt_gzip():
    with pytest.raises(WorkspaceArchiveError, match="malformed"):
        with open_workspace_tar(b"not-a-gzip-stream"):
            pass


def test_bounded_gzip_writer_stops_uncompressed_tar_growth():
    compressed = io.BytesIO()
    with gzip.GzipFile(fileobj=compressed, mode="wb", mtime=0) as stream:
        writer = BoundedGzipWriter(stream, max_bytes=8)
        writer.write(b"12345678")
        with pytest.raises(WorkspaceArchiveError, match="uncompressed workspace tar"):
            writer.write(b"9")
