#!/usr/bin/env python3
"""OWNER side. Writes the pinned-reviewer file ONLY from a fingerprint the reviewer gave you by phone/in person.

  owner_pin_reviewer.py pin --signer-id reviewer-NAME --fingerprint <64 hex> --out ~/.software-factory/trust/pins/reviewers.json
  owner_pin_reviewer.py check-key --pubkey-b64 <base64> --fingerprint <64 hex>

It never creates keys or signatures and refuses owner ids and malformed fingerprints.
"""
import argparse, base64, hashlib, json, os, re, sys
from pathlib import Path

OWNER_IDS = ["owner-approval"]


def pin(signer_id, fingerprint, out):
    if signer_id in OWNER_IDS or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", signer_id):
        sys.exit("signer id is an owner id or unsafe")
    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        sys.exit("fingerprint must be 64 lowercase hex characters")
    out = Path(out).expanduser()
    if out.exists():
        sys.exit(f"refusing to overwrite {out}")
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump({"schema_version": 1, "independent_signers": {signer_id: fingerprint},
                   "owner_signer_ids": OWNER_IDS}, handle)
    print("pinned", signer_id, "->", out)


def check_key(pubkey_b64, fingerprint):
    raw = base64.b64decode(pubkey_b64, validate=True)
    actual = hashlib.sha256(raw).hexdigest()
    ok = len(raw) == 32 and actual == fingerprint
    print("MATCH - safe to add this public key to the trust store" if ok else f"MISMATCH (key hashes to {actual})")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pin"); p.add_argument("--signer-id", required=True); p.add_argument("--fingerprint", required=True); p.add_argument("--out", required=True)
    c = sub.add_parser("check-key"); c.add_argument("--pubkey-b64", required=True); c.add_argument("--fingerprint", required=True)
    a = ap.parse_args()
    pin(a.signer_id, a.fingerprint, a.out) if a.cmd == "pin" else check_key(a.pubkey_b64, a.fingerprint)
