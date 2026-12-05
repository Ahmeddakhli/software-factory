#!/usr/bin/env python3
"""Standalone tool for the INDEPENDENT human reviewer. Needs only Python 3.10+ and `cryptography`.

Runs on the reviewer's OWN machine; it never needs the Software Factory repo to be installed, never
touches the network, and never needs a Gemini key. Commands:
  keygen          create the reviewer's encrypted Ed25519 key (private key stays on this machine)
  verify-package  recompute every hash in SHA256SUMS against the files you were given
  sign            sign an unsigned manifest produced by the owner, after you reviewed the package
"""
import argparse, base64, getpass, hashlib, json, os, re, stat, sys
from pathlib import Path, PurePosixPath

LINE = re.compile(r"^([0-9a-f]{64})  (\S.*)$")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def signing_payload(manifest):
    """Same bytes the Factory gates verify: report minus report_digest, attestation reduced to 3 fields."""
    unsigned = dict(manifest)
    unsigned.pop("report_digest", None)
    att = unsigned["attestation"]
    unsigned["attestation"] = {k: att.get(k) for k in ("status", "signer_id", "algorithm")}
    return canonical(unsigned)


def _crypto():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return serialization, Ed25519PrivateKey


def keygen(path):
    serialization, Key = _crypto()
    path = Path(path).expanduser()
    if path.exists():
        sys.exit(f"refusing to overwrite {path}")
    first, second = getpass.getpass("New key passphrase: "), getpass.getpass("Repeat: ")
    if first != second or len(first) < 12:
        sys.exit("passphrases differ or are shorter than 12 characters")
    key = Key.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.BestAvailableEncryption(first.encode()))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(pem)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    print("PUBLIC KEY (base64):", base64.b64encode(pub).decode())
    print("FINGERPRINT (SHA-256 of raw public key):", hashlib.sha256(pub).hexdigest())
    print("Send the public key to the owner by email. Read the FINGERPRINT to the owner by phone or in person.")
    print("Never send the private key file or the passphrase to anyone.")


def verify_package(root, sums):
    root = Path(root).resolve()
    sums_path = Path(sums)
    raw = sums_path.read_bytes()
    print("package_digest (SHA-256 of the checksum list):", hashlib.sha256(raw).hexdigest())
    bad = 0
    lines = raw.decode().splitlines()
    for line in lines:
        m = LINE.fullmatch(line)
        if not m:
            print("MALFORMED LINE:", line); bad += 1; continue
        rel = m.group(2)
        parts = PurePosixPath(rel).parts
        if rel.startswith("/") or ".." in parts or "\\" in rel:
            print("UNSAFE PATH:", rel); bad += 1; continue
        target = root / rel
        if target.is_symlink() or not target.is_file():
            print("MISSING/SYMLINK:", rel); bad += 1; continue
        ok = hashlib.sha256(target.read_bytes()).hexdigest() == m.group(1)
        if not ok:
            print("MISMATCH:", rel); bad += 1
    print(f"{len(lines)} entries checked, {bad} problems")
    return 1 if bad else 0


def sign(manifest_path, key_path, out_path):
    serialization, _ = _crypto()
    manifest = json.loads(Path(manifest_path).read_text())
    att = manifest["attestation"]
    print("You are signing: signer_id =", att["signer_id"], "| expires", manifest["expires_at"])
    print("adapter_digest:", manifest.get("adapter_digest"), "| package_digest:", manifest.get("package_digest"))
    if manifest.get("claim"):
        print("claim:", json.dumps(manifest["claim"], sort_keys=True))
    else:
        print("models:", manifest.get("model_ids"), "| classes:", manifest.get("eligible_classifications"),
              "| source code:", manifest.get("supports_source_code"), "| terms:", manifest.get("terms_version"))
    if input("Type SIGN to confirm you reviewed exactly this package and manifest: ") != "SIGN":
        sys.exit("aborted")
    key = serialization.load_pem_private_key(Path(key_path).expanduser().read_bytes(),
                                             getpass.getpass("Key passphrase: ").encode())
    signature = key.sign(signing_payload(manifest))
    Path(out_path).write_text(json.dumps({"signer_id": att["signer_id"],
                                          "signature_b64": base64.b64encode(signature).decode()}))
    print("Wrote", out_path, "- send ONLY this file back to the owner.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen"); k.add_argument("--key-file", default="~/reviewer-keys/reviewer-ed25519.pem")
    v = sub.add_parser("verify-package"); v.add_argument("--root", required=True); v.add_argument("--sums", required=True)
    s = sub.add_parser("sign"); s.add_argument("--manifest", required=True); s.add_argument("--key-file", required=True)
    s.add_argument("--out", required=True)
    a = p.parse_args()
    if a.cmd == "keygen": keygen(a.key_file)
    elif a.cmd == "verify-package": sys.exit(verify_package(a.root, a.sums))
    else: sign(a.manifest, a.key_file, a.out)


if __name__ == "__main__":
    main()
