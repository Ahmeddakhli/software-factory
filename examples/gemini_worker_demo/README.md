# Gemini coding Worker prototype

This is a deliberately narrow, non-production proof of concept. It uses the
Gemini Developer API to propose a complete replacement for exactly one
allowlisted demo source file, then optionally applies that edit and runs one
fixed pytest directory.

## Configure in GitHub Codespaces

Add a repository Codespaces secret named `GEMINI_API_KEY` under
**Settings → Secrets and variables → Codespaces**. Do not put the key in a
tracked file, command-line argument, or chat message. Rebuild/restart the
Codespace after adding the secret.

Optionally set `GEMINI_MODEL` to a model available to the API key. The default
is `gemini-3.5-flash-lite`.

## Run

From the repository root:

```bash
python examples/gemini_worker_demo/worker.py
python examples/gemini_worker_demo/worker.py --apply
```

The first command is a dry run. The second modifies only
`examples/gemini_worker_demo/src/demo_app.py`, runs
`python -m pytest -q examples/gemini_worker_demo/tests`, and restores the
original demo file if tests fail.

## Explicit limitations

- This does not use the Factory Coordinator, Dispatch Contract, Runtime
  Supervisor, Tool Gateway, or Model Egress Broker.
- It sends only the dedicated toy demo source and task to Google's Gemini API.
- It is not an OS sandbox. The generated source is imported by pytest as the
  current Codespace user, so use only this toy workspace and no sensitive data.
- It does not create commits, push branches, open PRs, or touch production
  repositories.
- A successful run proves only that a model-generated edit passed the demo
  acceptance test. It does not qualify any Worker runtime or sandbox.

## Factory-integrated experiment

The interactive Factory path is separate from the original standalone `worker.py` prototype:

```bash
export GEMINI_TERMS_VERSION="reviewed-2026-12-02"
export GEMINI_ACCEPTED_TERMS_VERSION="reviewed-2026-12-02"

python examples/gemini_worker_demo/run_factory_experiment.py \
  --estimated-cost-microusd <your-estimate> \
  --cost-cap-microusd <your-nonzero-local-cap> \
  --enable-unisolated-demo
```

Use the same terms marker only after you have reviewed and accepted the current Google API terms. This is a local record of the terms revision you reviewed, not an official Google terms-version identifier. Do not invent a cost estimate or assume the API is free. The supplied cap is a local preflight check, **not** a provider-enforced billing limit.

The runner asks separately for:
1. `APPROVE MODEL EGRESS` — consumes one exact `model.remote` approval before sending the toy source to Gemini.
2. `APPROVE DEMO EXECUTION` — confirms the proposed diff after a strict AST allowlist check.
3. `APPROVE WORKER DISPATCH` — consumes one `worker.execute` approval before the Factory Coordinator runs the fixed demo tests.

The integrated runtime is explicitly `experimental_unisolated`: it runs as the current Codespace user, not inside a qualified OS sandbox. The generated file is restricted to the single `greet(name.strip())` transformation; imports, extra functions, and other module-level code are rejected. A failed test restores the original file. The WorkItem ends in `InReview` after success; no commit, push, PR, merge, or deployment is performed.

The runner requires the demo source to match the reviewed original baseline. If the previous standalone demo run changed it, restore only that toy file before starting:

```bash
git restore examples/gemini_worker_demo/src/demo_app.py
```

Do not use this workflow with CRM code, production data, or a real project.
