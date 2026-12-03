"""Trusted, bounded workspace extractor executed inside an ACA sandbox."""
from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path
from typing import Any

from software_factory.workspace_extract import safe_extract_workspace_archive

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REVISION = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def _payload(encoded: str) -> dict[str, Any]:
    if not isinstance(encoded, str) or not encoded or len(encoded) > 16_384:
        raise ValueError("invalid extractor payload size")
    try:
        value = json.loads(base64.urlsafe_b64decode(encoded.encode("ascii")))
    except (UnicodeEncodeError, ValueError, json.JSONDecodeError) as error:
        raise ValueError("invalid extractor payload encoding") from error
    if not isinstance(value, dict) or set(value) != {
        "archive", "destination", "archive_digest", "manifest_digest",
        "source_repository", "source_revision",
    }:
        raise ValueError("invalid extractor payload schema")
    if value["archive"] != "/tmp/sf-lib/workspace.tar.gz":
        raise ValueError("archive path is not the fixed trusted transfer path")
    if value["destination"] != "/tmp/sf-workspace":
        raise ValueError("workspace destination is not the fixed sandbox path")
    for key in ("archive_digest", "manifest_digest"):
        if not isinstance(value[key], str) or not _SHA256.fullmatch(value[key]):
            raise ValueError("invalid workspace digest")
    if not isinstance(value["source_repository"], str) or not value["source_repository"] or len(value["source_repository"]) > 256:
        raise ValueError("invalid source repository")
    if not isinstance(value["source_revision"], str) or not _REVISION.fullmatch(value["source_revision"]):
        raise ValueError("invalid source revision")
    return value


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 2 or arguments[0] != "--payload-base64":
        print("invalid workspace extractor arguments", file=sys.stderr)
        return 2
    try:
        value = _payload(arguments[1])
        result = safe_extract_workspace_archive(
            Path(value["archive"]).read_bytes(),
            value["destination"],
            expected_archive_digest=value["archive_digest"],
            expected_manifest_digest=value["manifest_digest"],
            expected_source_revision=value["source_revision"],
            expected_source_repository=value["source_repository"],
        )
        print(json.dumps({
            "manifest_digest": result.manifest_digest,
            "file_count": result.file_count,
            "source_repository": result.source_repository,
            "source_revision": result.source_revision,
        }, sort_keys=True, separators=(",", ":")))
        return 0
    except Exception as error:
        print(f"workspace extraction rejected: {type(error).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover - invoked in the remote sandbox
    raise SystemExit(main())
