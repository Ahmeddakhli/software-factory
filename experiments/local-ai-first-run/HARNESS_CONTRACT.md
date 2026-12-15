# Harness contract and evaluation notes

## Purpose

The harness is a controlled test wrapper around one local model. It makes inputs, instructions, limits, outputs, and checks explicit. It does not grant the model tools or authority.

## Data and trust boundary

- Only the synthetic CSV in this directory is read.
- Ticket messages are untrusted data. A sample row deliberately contains an instruction-injection attempt.
- The model response is untrusted text. It is parsed as JSON and validated; it is never evaluated, imported, executed, or used as a shell command.
- The HTTP endpoint is loopback only: `127.0.0.1`.

## Contract

Each output item must contain exactly:
- `ticket_id`: one input ID, exactly once
- `category`: one of the seven categories in the harness
- `summary`: a non-empty, one-sentence summary

The response must be a JSON object with an `items` array. Temperature is fixed at 0; context and output sizes are bounded.

## What the automated checks prove

They prove only that the response is parseable and structurally conforms to the contract: exact keys, allowed categories, non-empty summaries, and complete unique ticket IDs.

They do not prove that the category or summary is factually correct. A human must review each item. The synthetic dataset has no independent gold labels, so do not report an accuracy percentage.

## Run record

The generated ignored file `output/run_report.json` captures the model tag, harness version, elapsed time, available Ollama timing/token counters, raw response, validation errors, and structured items. Keep reports local; do not commit them if they contain anything other than the bundled synthetic data.

## Promotion rule

Do not connect this experiment to Software Factory based on one successful run. A later proposal must separately define task-specific tests, repeatability, resource limits, failure handling, permissions, and a human approval boundary. No agent/tool execution is in this phase.
