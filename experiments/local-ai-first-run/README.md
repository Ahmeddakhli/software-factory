# Local AI — First Run (Harness Engineering experiment)

**Status:** preparation only. Nothing here has been run on the laptop yet. No model is installed by this branch and no Software Factory runtime integration is included.

## Goal

Run one small local model safely, then evaluate it through a tiny, repeatable harness. This is a learning experiment—not an agent and not a coding assistant.

## Hardware-aware model choice

Known laptop profile (historical; re-check before use):
- Dell Latitude 5520; Debian 12
- Intel Core i5-1145G7 (4 cores / 8 threads)
- 15.4 GiB RAM; Intel Iris Xe integrated graphics (shared memory)
- Samsung 980 NVMe, 238.5 GB; last observed free space: 38 GiB
- An earlier inspection found severe memory pressure. Those readings are old and must not be treated as current.

Do not start with Gemma 4 12B. Begin with `qwen2.5:1.5b` only if the fresh preflight passes. It is a conservative CPU-first smoke test, not a claim that it is the best model.

## What changed: the harness

The experiment now separates the model from the test environment and checks observable behavior:
- **Preflight gate:** read-only RAM, disk, short swap-activity sample, CPU and GPU visibility. It exits non-zero when RAM/disk gates fail or swap activity is observed.
- **Explicit contract:** the CSV task asks for a strict JSON shape and a bounded category set. Ticket text is explicitly treated as untrusted data.
- **Deterministic run settings:** temperature 0, bounded context/output, local-only endpoint.
- **Validation:** checks JSON parsing, exact ticket IDs, duplicates, missing rows, categories, and non-empty summaries.
- **Evidence:** writes a local run report with elapsed time and Ollama timing/token counters when returned.
- **Human review:** structural success is not semantic accuracy. Inspect the classifications yourself.

## Start here

Follow [SETUP.md](./SETUP.md). No code editing is required.

## Safety boundaries

- Synthetic sample data only. Never use customer data, source code, credentials, or private Factory files.
- Ollama endpoint is explicitly `127.0.0.1`; do not expose it to the LAN or internet.
- No tools, shell execution, filesystem access, browser, agents, or automatic actions are granted to the model.
- No autonomous startup, background agent, paid service, or Factory code/config/database changes.
- No Gemma 4 12B benchmark on this laptop in this phase.
- No merge to `main`.

## Pass criteria

1. Preflight exits successfully and the desktop remains responsive.
2. The model loads and answers the Arabic/English smoke prompts.
3. The harness returns valid JSON and passes structural checks for every input row.
4. Manual review finds no material category/summary errors.
5. The machine remains responsive without sustained swap pressure.

A pass establishes only basic local inference plus a small structured task. It does not prove coding ability, tool-use reliability, agent readiness, or suitability for Software Factory.
