# Execution report — Local AI First Run

**Outcome: BLOCKED (hardware gate).** No runner was installed and no model was downloaded. Phases C–H were not executed.

## 1. Date and machine

- Date: 2026-12-15, 21:23–21:24 +02:00
- OS: Debian GNU/Linux 12.15 (bookworm), kernel 6.1.0-58-amd64
- CPU: Intel Core i5-1145G7 @ 2.60 GHz, 8 logical CPUs, AVX2 present
- GPU: Intel TigerLake-LP GT2 (Iris Xe), integrated, shared memory; no NVIDIA/AMD device

## 2. Repository

- Branch: `experiment/local-ai-first-run`, base commit `de7e12f` (matched `origin/experiment/local-ai-first-run` after `git fetch`)
- Working tree was clean on `main` before switching.

## 3. Hardware measurements (fresh, not historical)

| Metric | Measured | Gate | Result |
|---|---|---|---|
| RAM total | 15.35 GiB | — | — |
| RAM available | 1.07–1.42 GiB | ≥ 5 GiB | **FAIL** |
| Swap used | 12.04 of 16.95 GiB | — | heavy |
| Swap activity (preflight, 2 s) | 2601 pages in, 8151 pages out | 0 | **FAIL** |
| Swap activity (`vmstat 1 5`) | si up to 2412 pages/s | — | active |
| Free disk on `/` (home) | 25.65 GiB (89% used) | ≥ 12 GiB | PASS |
| Load average 1/5/15 | 3.55 / 2.95 / 2.23 on 8 CPUs | — | moderate |
| Ollama | not installed, no `~/.ollama`, no service | — | — |
| Port 11434 | free | — | — |

Largest memory consumers (resident, summed by process name): Chrome ≈ 11.0 GiB, VS Code ≈ 3.0 GiB, Antigravity ≈ 1.0 GiB, Claude Desktop ≈ 0.7 GiB.

## 4. Preflight result

`bash preflight.sh` → `OVERALL: STOP — do not install or download a model yet.` (exit code 2). Two gates failed: RAM and swap activity. The gate was not bypassed or weakened.

## 5–10. Ollama, model, chat, harness, injection, performance

Not executed. The hardware gate failed.

## 11. Failures found and fixes (Phase B code review, done without a model)

1. **Proxy leak (fixed).** `urllib.request.urlopen` follows `HTTP_PROXY` and `http_proxy`. On this machine those variables are set and `no_proxy` does not cover `127.0.0.1`, so `proxy_bypass('127.0.0.1')` returned False. The "loopback-only" request would have gone to the proxy. Fix: the script now uses a dedicated opener with an empty `ProxyHandler({})`.
2. **Unhandled errors (fixed).** A read timeout (`TimeoutError`), connection reset, non-JSON body, non-dict reply, or non-dict `message` crashed the script with a traceback. HTTP errors were reported as "cannot reach". These now fail with a clear message, or with a failure report.
3. **Truncation not recorded (fixed).** The report now stores Ollama's `done_reason`, so a reply cut off at `num_predict` can be told apart from a malformed reply.
4. **Validator not testable without a model (fixed).** Parsing and validation now live in `parse_and_validate()`, which never raises. Added `tests/test_csv_demo.py` with 14 offline tests: malformed JSON, invalid categories, duplicate/missing/unexpected IDs, wrong shapes, deep nesting, a source scan for exec/eval, a loopback endpoint check, proxy bypass, and an end-to-end run against a loopback stub server with a bogus proxy set (including a hostile reply that is rejected and never executed).

Checks: `python3 -m py_compile` OK, `bash -n preflight.sh` OK, `python3 -B -m unittest discover -s tests -v` → `Ran 14 tests … OK`. `git check-ignore` confirms that `output/` is ignored.

## 12. Remaining limitations

- No model output has been observed on this laptop. Everything about model quality, Arabic, JSON reliability, and resource use is still unverified.
- The injection check in the harness is structural only. Whether T011 was handled as data must be judged by a human reading the summary.
- The preflight samples swap for only 2 s and does not check port 11434 or desktop responsiveness.

## 13. Recommendation

Do not install or download a model now. To unblock without deleting data, close Chrome tabs/windows (≈ 11 GiB) and, if possible, VS Code. Then wait about a minute for swap to settle and re-run `bash preflight.sh`. Continue to Phase C only when it exits 0 with ≥ 5 GiB available and no swap activity. Reboot only with the owner's approval.
