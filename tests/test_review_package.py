import hashlib
import os

import pytest

from package_support import make_package, sha, sums_text
from software_factory.review_package import ReviewPackageError, ReviewPackageSpec, verify_review_package

FILES = {"src/adapter.py": b"adapter-v1", "tests/test_a.py": b"test", "docs/n.md": b"n"}
AD = sha(b"adapter-v1")


def build(tmp_path, files=None):
    return make_package(tmp_path / "pkg", files or FILES)


def check(spec, digest, adapter=AD):
    return verify_review_package(spec, package_digest=digest, adapter_digest=adapter)


def rewrite_sums(spec, text):
    (spec.root / "SHA256SUMS").write_text(text)
    return sha(text.encode())


def test_exact_package_verifies_and_returns_hashes(tmp_path):
    spec, digest = build(tmp_path)
    assert check(spec, digest)["src/adapter.py"] == AD


def test_file_modified_after_signing_is_rejected(tmp_path):
    spec, digest = build(tmp_path)
    (spec.root / "tests/test_a.py").write_bytes(b"evil")
    with pytest.raises(ReviewPackageError, match="modified"):
        check(spec, digest)


def test_checksum_list_tampering_breaks_the_signed_digest(tmp_path):
    spec, digest = build(tmp_path)
    rewrite_sums(spec, sums_text({**FILES, "src/adapter.py": b"evil"}))
    with pytest.raises(ReviewPackageError, match="package_digest"):
        check(spec, digest)


def test_deleted_file_is_rejected(tmp_path):
    spec, digest = build(tmp_path)
    (spec.root / "docs/n.md").unlink()
    with pytest.raises(ReviewPackageError, match="missing"):
        check(spec, digest)


def test_extra_file_in_signed_list_is_rejected_even_with_a_valid_digest(tmp_path):
    spec, _ = build(tmp_path)
    extra = {**FILES, "src/backdoor.py": b"x"}
    (spec.root / "src/backdoor.py").write_bytes(b"x")
    new_digest = rewrite_sums(spec, sums_text(extra))
    with pytest.raises(ReviewPackageError, match="missing or extra"):
        check(spec, new_digest)


def test_removed_entry_from_signed_list_is_rejected(tmp_path):
    spec, _ = build(tmp_path)
    smaller = {k: v for k, v in FILES.items() if k != "docs/n.md"}
    with pytest.raises(ReviewPackageError, match="missing or extra"):
        check(spec, rewrite_sums(spec, sums_text(smaller)))


def test_file_replaced_by_symlink_with_identical_content_is_rejected(tmp_path):
    spec, digest = build(tmp_path)
    outside = tmp_path / "outside.py"; outside.write_bytes(b"adapter-v1")
    target = spec.root / "src/adapter.py"; target.unlink(); os.symlink(outside, target)
    with pytest.raises(ReviewPackageError, match="symlink"):
        check(spec, digest)


def test_directory_symlink_substitution_is_rejected(tmp_path):
    spec, digest = build(tmp_path)
    other = tmp_path / "other"; (other).mkdir(); (other / "adapter.py").write_bytes(b"adapter-v1")
    import shutil
    shutil.rmtree(spec.root / "src"); os.symlink(other, spec.root / "src")
    with pytest.raises(ReviewPackageError, match="symlink"):
        check(spec, digest)


def test_checksum_list_symlink_is_rejected(tmp_path):
    spec, digest = build(tmp_path)
    real = tmp_path / "real_sums"; (spec.root / "SHA256SUMS").rename(real); os.symlink(real, spec.root / "SHA256SUMS")
    with pytest.raises(ReviewPackageError, match="symlink"):
        check(spec, digest)


@pytest.mark.parametrize("bad", ["../x.py", "/etc/passwd", "./a.py", "a/../b.py", "a\\b.py", "a//b.py", "", "a/./b"])
def test_non_canonical_or_traversing_paths_are_refused(tmp_path, bad):
    with pytest.raises(ReviewPackageError):
        ReviewPackageSpec(root=(tmp_path / "pkg").resolve(), sums_path="SHA256SUMS",
                          required_paths=frozenset({bad, "src/adapter.py"}), adapter_path="src/adapter.py")


@pytest.mark.parametrize("mutate", [
    lambda t: "# comment\n" + t,
    lambda t: t.replace("\n", "\r\n"),
    lambda t: t.rstrip("\n"),
    lambda t: "\n".join(reversed(t.splitlines())) + "\n",
    lambda t: t + t.splitlines()[0] + "\n",
    lambda t: t.replace("  ", " *", 1),
])
def test_non_canonical_checksum_list_is_refused(tmp_path, mutate):
    spec, _ = build(tmp_path)
    with pytest.raises(ReviewPackageError):
        check(spec, rewrite_sums(spec, mutate(sums_text(FILES))))


def test_traversal_entry_in_checksum_list_is_refused(tmp_path):
    spec, _ = build(tmp_path)
    (tmp_path / "pkg" / "..").resolve()
    text = sums_text(FILES) + f"{sha(b'x')}  ../x\n"
    with pytest.raises(ReviewPackageError):
        check(spec, rewrite_sums(spec, text))


def test_adapter_digest_must_match_the_listed_adapter_file(tmp_path):
    spec, digest = build(tmp_path)
    with pytest.raises(ReviewPackageError, match="adapter"):
        check(spec, digest, adapter=sha(b"other"))


def test_root_must_be_absolute_and_symlink_free(tmp_path):
    real = tmp_path / "real"; real.mkdir(); link = tmp_path / "link"; os.symlink(real, link)
    with pytest.raises(ReviewPackageError):
        ReviewPackageSpec(root=link, sums_path="SHA256SUMS", required_paths=frozenset({"a"}), adapter_path="a")


def test_unlisted_file_inside_a_scope_directory_is_rejected(tmp_path):
    spec, digest = build(tmp_path)
    scoped = ReviewPackageSpec(root=spec.root, sums_path=spec.sums_path, required_paths=spec.required_paths,
                               adapter_path=spec.adapter_path, scope_dirs=("src",))
    assert check(scoped, digest)
    (spec.root / "src/extra_module.py").write_bytes(b"import os")
    with pytest.raises(ReviewPackageError, match="unlisted"):
        check(scoped, digest)


def test_scope_directory_symlink_is_rejected(tmp_path):
    spec, digest = build(tmp_path)
    scoped = ReviewPackageSpec(root=spec.root, sums_path=spec.sums_path, required_paths=spec.required_paths,
                               adapter_path=spec.adapter_path, scope_dirs=("src",))
    os.symlink(spec.root / "docs/n.md", spec.root / "src/link.py")
    with pytest.raises(ReviewPackageError, match="symlink"):
        check(scoped, digest)


def test_running_tree_check_rejects_modules_loaded_from_outside_the_verified_root(tmp_path):
    spec, digest = build(tmp_path)  # a pristine copy that is NOT the code being imported
    running = ReviewPackageSpec(root=spec.root, sums_path=spec.sums_path, required_paths=spec.required_paths,
                                adapter_path=spec.adapter_path, scope_dirs=("src",), require_running_tree=True)
    import software_factory  # noqa: F401  (loaded from the real checkout, not tmp_path)
    with pytest.raises(ReviewPackageError, match="outside the verified package tree"):
        check(running, digest)
