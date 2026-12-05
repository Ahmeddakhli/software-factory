#!/usr/bin/env python3
"""Same as `fullflow_live.py run`, but ALSO saves what the model returned (the generated files plus provenance)
to ~/.software-factory/fullflow/output/<attempt_id>/ so you can read it. Does not touch the signed package.

Usage: fullflow_live_save.py --owner-self-review --pricing-sha256 H --i-approve-one-live-call
"""
import argparse, hashlib, json, os, sys
from pathlib import Path

import fullflow_live as live
from software_factory.secret_redaction import install_script_guards, redact

OUT = live.HOME / "fullflow" / "output"
_orig = live.generator_for


def saving_generator_for(state, parts, task, approval_id):
    gen = _orig(state, parts, task, approval_id)

    def generate(contract):
        folder = OUT / contract["attempt_id"]
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(OUT, 0o700)
        os.chmod(folder, 0o700)
        try:
            text = gen(contract)
        except Exception as error:  # the Coordinator only records the class name; keep the (key-free) message
            message = redact(f"{type(error).__name__}: {error}")
            (folder / "ERROR.txt").write_text(message + "\n", encoding="utf-8")
            print("model step failed:", message)
            raise
        try:
            files = json.loads(text.strip().removeprefix("```json").removesuffix("```"))["files"]
        except (ValueError, KeyError, AttributeError):
            files = {}
        for name, source in files.items():
            (folder / Path(name).name).write_text(source, encoding="utf-8")
        (folder / "PROVENANCE.json").write_text(json.dumps({
            "model_id": parts["candidate"].model_id, "model_version": parts["model_version"],
            "approval_id": approval_id, "attempt_id": contract["attempt_id"], "raw_reply_sha256":
            hashlib.sha256(text.encode()).hexdigest(), "files": sorted(files)}, indent=1))
        (folder / "raw-reply.txt").write_text(text, encoding="utf-8")
        print("saved model output to", folder)
        return text

    return generate


def install():
    live.generator_for = saving_generator_for


if __name__ == "__main__":
    install_script_guards()
    install()
    p = argparse.ArgumentParser()
    p.add_argument("--pricing-sha256", required=True)
    p.add_argument("--owner-self-review", action="store_true")
    p.add_argument("--i-approve-one-live-call", action="store_true")
    live.cmd_run(p.parse_args())
