# Full setup guide — Debian 12

This guide is intentionally copy/paste friendly. You do not need to write code or edit project files. Run commands from the cloned repository root.

## 0. Download the experiment

Open a terminal:

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates python3
git clone --branch experiment/local-ai-first-run --single-branch https://github.com/Ahmeddakhli/software-factory.git
cd software-factory/experiments/local-ai-first-run
```

If the repository is already cloned, use `cd ~/Documents/software-factory`, then `git switch experiment/local-ai-first-run`, then `cd experiments/local-ai-first-run`.

## 1. Check the laptop before downloading a model

```bash
bash ./preflight.sh
```

Do not continue if the script reports less than 5 GiB available RAM, less than 12 GiB free disk, or the machine is already swapping heavily / unresponsive. The historical profile was 15.4 GiB RAM and Intel Iris Xe integrated graphics; the current free memory and disk are unknown until this command runs.

## 2. Install Ollama

Official Linux instructions: https://ollama.com/download/linux

Review the installer page, then run the official installer:

```bash
curl -fsSL https://ollama.com/install.sh -o /tmp/ollama-install.sh
less /tmp/ollama-install.sh
sh /tmp/ollama-install.sh
```

This installs system software and may configure a system service; it requires sudo. If you prefer not to install a service, stop here and ask for the manual/no-service route. Verify:

```bash
ollama --version
systemctl status ollama --no-pager
```

## 3. Download and run the first model

Start with the small text model Qwen2.5 1.5B (Q4_K_M, about 986 MB in the Ollama library). Official model page: https://ollama.com/library/qwen2.5:1.5b

```bash
ollama pull qwen2.5:1.5b
ollama run qwen2.5:1.5b
```

At the model prompt, paste:

```text
أجب بالعربية: اشرح في ثلاث نقاط ما الفرق بين تشغيل نموذج محلياً واستخدام API سحابي.
```

Then test arithmetic:

```text
A shop sold 12 items Monday, 9 Tuesday, and 15 Wednesday. What is the total and daily average? Show the calculation.
```

Expected arithmetic: total 36; average 12. Type `/bye` to exit.

## 4. Run the included CSV experiment (no coding)

From this directory:

```bash
python3 scripts/csv_demo.py
```

The script sends the included synthetic support tickets to the local Ollama API at 127.0.0.1 only, asks the model to classify them, and saves its raw response under `output/`. It does not read personal files or connect to Software Factory. Inspect the result manually; model output is not ground truth.

## 5. Optional: verify local service and model

```bash
ollama list
curl --fail http://127.0.0.1:11434/api/tags
```

The API must remain bound to localhost for this experiment. Do not expose port 11434 to the LAN or internet.

## 6. Stop and clean up

Exit the chat with `/bye`. To stop the background service:

```bash
sudo systemctl stop ollama
```

To remove the downloaded model later (this deletes its local model files):

```bash
ollama rm qwen2.5:1.5b
```

Do not remove Ollama itself unless you explicitly want to uninstall the runner.

## What success means

Success means only that a small local text model runs and completes a tiny synthetic classification task. It does not prove 12B performance, reliable coding, agent/tool-use capability, or readiness for Software Factory integration. The laptop is CPU-first for this test; expect slower generation than a machine with a dedicated supported GPU.
