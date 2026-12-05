"""Test helper: build a canonical review package (sorted SHA256SUMS over a file set) in a temp directory."""
import hashlib
from pathlib import Path

from software_factory.review_package import ReviewPackageSpec


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sums_text(files: dict) -> str:
    return "".join(f"{sha(data)}  {rel}\n" for rel, data in sorted(files.items()))


def make_package(root: Path, files: dict, adapter_path: str = "src/adapter.py"):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    text = sums_text(files)
    (root / "SHA256SUMS").write_text(text)
    spec = ReviewPackageSpec(root=root, sums_path="SHA256SUMS", required_paths=frozenset(files),
                             adapter_path=adapter_path)
    return spec, sha(text.encode())
