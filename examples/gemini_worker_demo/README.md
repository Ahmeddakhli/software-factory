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
