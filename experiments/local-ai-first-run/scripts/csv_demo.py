#!/usr/bin/env python3
"""Send only the bundled synthetic CSV to a local Ollama instance."""
import csv
import json
import pathlib
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
MODEL = "qwen2.5:1.5b"
API = "http://127.0.0.1:11434/api/chat"

def main():
    source = ROOT / "data" / "sample_tickets.csv"
    out_dir = ROOT / "output"
    out_dir.mkdir(exist_ok=True)
    with source.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise SystemExit("No sample rows found.")
    payload_text = json.dumps(rows, ensure_ascii=False)
    prompt = (
        "Classify every support ticket. Return JSON only as an array. "
        "Each item must contain ticket_id, category, and one-sentence summary. "
        "Use concise categories such as Account, Payments, Billing, Mobile App, "
        "Performance, Subscription, or Reporting. Include every input ticket "
        "exactly once; do not invent tickets. Input JSON:\n" + payload_text
    )
    body = json.dumps({
        "model": MODEL,
        "stream": False,
        "messages": [
            {"role": "system", "content": "You classify synthetic support tickets carefully."},
            {"role": "user", "content": prompt}
        ],
        "options": {"temperature": 0}
    }).encode("utf-8")
    req = urllib.request.Request(API, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=600) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise SystemExit(
            "Cannot reach Ollama at 127.0.0.1:11434. Ensure Ollama is running and "
            "the model is downloaded. Details: " + str(exc)
        )
    answer = result.get("message", {}).get("content", "")
    output = out_dir / "classification_raw.txt"
    output.write_text(answer + "\n", encoding="utf-8")
    print(f"Input rows: {len(rows)}")
    print(f"Model: {MODEL}")
    print(f"Response saved to: {output.relative_to(ROOT)}")
    print("\n--- Model response ---\n")
    print(answer)
    print("\nReview manually: a successful HTTP response does not prove every row was classified correctly.")

if __name__ == "__main__":
    main()
