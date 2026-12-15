# Full setup guide — Debian 12

No code editing is required. Copy/paste commands from the repository root.

## 0. Download the experiment

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates python3
git clone --branch experiment/local-ai-first-run --single-branch https://github.com/Ahmeddakhli/software-factory.git
cd software-factory/experiments/local-ai-first-run
```

If already cloned: `cd ~/Documents/software-factory && git switch experiment/local-ai-first-run && cd experiments/local-ai-first-run`.

## 1. Run the safety preflight first

```bash
bash ./preflight.sh
```

The script is read-only. It checks at least 5 GiB available RAM, at least 12 GiB free on the home filesystem, and samples swap activity for two seconds. If it exits with code 2 or reports STOP/CAUTION, do not continue. Close unnecessary applications, wait for the system to settle, and rerun it. A short quiet sample is not a guarantee that the system will remain healthy.

## 2. Install Ollama

Official instructions: https://ollama.com/download/linux

Review the official installer before running it:

```bash
curl -fsSL https://ollama.com/install.sh -o /tmp/ollama-install.sh
less /tmp/ollama-install.sh
sh /tmp/ollama-install.sh
```

This installs system software and may configure a service; it requires sudo. Verify:

```bash
ollama --version
systemctl status ollama --no-pager
```

If you do not want a system service, stop and request a manual/no-service route.

## 3. Download and test the small model

```bash
ollama pull qwen2.5:1.5b
ollama run qwen2.5:1.5b
```

Paste the Arabic and English prompts in `prompts/first-chat.md`. Expected arithmetic: total 36; average 12. Type `/bye` to exit.

## 4. Run the local evaluation harness

Ensure Ollama is running and the model is downloaded, then from this directory:

```bash
python3 scripts/csv_demo.py
```

The script reads only `data/sample_tickets.csv` and sends it to `http://127.0.0.1:11434`. It asks for constrained JSON, parses the response, and checks:
- JSON shape and parseability
- all expected ticket IDs exactly once (no missing/extra/duplicate IDs)
- allowed categories and non-empty summaries

It writes `output/run_report.json` locally. The report includes elapsed time and Ollama timing/token counters when available. Output is ignored by Git. A structural PASS is not an accuracy score; manually inspect every result.

## 5. Record a reproducible run

Keep a note of:
- date, model tag and runner version
- preflight outcome and whether the desktop stayed responsive
- elapsed time and counters in `output/run_report.json`
- structural check result
- your manual quality notes (incorrect category, missing detail, invented claim)

Do not compare models using different prompts or different hardware conditions.

## 6. Stop and clean up

Exit the chat with `/bye`. To stop the service:

```bash
sudo systemctl stop ollama
```

To remove the model files later:

```bash
ollama rm qwen2.5:1.5b
```

## Scope and limitations

No customer data, source code, credentials, or Factory files. No agent framework, tool calling, shell execution, LAN exposure, automatic startup, or Factory integration. This phase does not evaluate coding or autonomous behavior. Do not download Gemma 4 12B in this experiment.
