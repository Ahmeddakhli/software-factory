"""Offline tests for the harness validator. No Ollama, no network beyond loopback.

Run from the experiment directory:  python3 -m unittest discover -s tests -v
"""
import http.server
import json
import os
import pathlib
import sys
import threading
import unittest
from unittest import mock

EXP = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EXP / "scripts"))
import csv_demo  # noqa: E402

IDS = {"T1", "T2"}


def good(items=None):
    items = items if items is not None else [
        {"ticket_id": "T1", "category": "Account", "summary": "Reset email missing."},
        {"ticket_id": "T2", "category": "Billing", "summary": "Change address."},
    ]
    return json.dumps({"items": items})


class ValidatorTests(unittest.TestCase):
    def check(self, raw):
        return csv_demo.parse_and_validate(raw, IDS)

    def test_valid_output_passes(self):
        valid, items, errors = self.check(good())
        self.assertTrue(valid)
        self.assertEqual(errors, [])
        self.assertEqual(len(items), 2)

    def test_malformed_json_is_failure_not_crash(self):
        for raw in ["", "{", "not json", '{"items": [', "```json\n{}\n```"]:
            valid, _, errors = self.check(raw)
            self.assertFalse(valid, raw)
            self.assertTrue(errors[0].startswith("Invalid JSON"))

    def test_non_string_content(self):
        valid, _, errors = self.check(None)
        self.assertFalse(valid)
        self.assertTrue(errors)

    def test_deeply_nested_json_does_not_crash(self):
        valid, _, errors = self.check("[" * 100000 + "]" * 100000)
        self.assertTrue(errors)

    def test_wrong_top_level_shapes(self):
        for raw in ["[]", "123", '"x"', "null", '{"items": {}}', "{}"]:
            _, _, errors = self.check(raw)
            self.assertTrue(errors, raw)

    def test_invalid_category_rejected(self):
        for cat in ["Hacking", "account", "", None, 5, ["Account"], {"a": 1}]:
            items = json.loads(good())["items"]
            items[0]["category"] = cat
            _, _, errors = self.check(good(items))
            self.assertTrue(any("category" in e for e in errors), cat)

    def test_duplicate_missing_unexpected_ids(self):
        dup = [
            {"ticket_id": "T1", "category": "Account", "summary": "a"},
            {"ticket_id": "T1", "category": "Account", "summary": "b"},
        ]
        _, _, errors = self.check(good(dup))
        self.assertTrue(any("Duplicate" in e for e in errors))
        self.assertTrue(any("missing=['T2']" in e for e in errors))
        extra = json.loads(good())["items"] + [
            {"ticket_id": "T9", "category": "Account", "summary": "c"}]
        _, _, errors = self.check(good(extra))
        self.assertTrue(any("unexpected=['T9']" in e for e in errors))

    def test_keys_summary_and_item_types(self):
        items = json.loads(good())["items"]
        items[0]["extra"] = "x"
        items[1]["summary"] = "   "
        _, _, errors = self.check(good(items + ["str", 7, None]))
        self.assertTrue(any("keys must be exactly" in e for e in errors))
        self.assertTrue(any("summary is missing" in e for e in errors))
        self.assertTrue(any("must be a JSON object" in e for e in errors))
        items = json.loads(good())["items"]
        items[0]["ticket_id"] = 1
        _, _, errors = self.check(good(items))
        self.assertTrue(any("ticket_id must be a string" in e for e in errors))


class SafetyTests(unittest.TestCase):
    SOURCE = (EXP / "scripts" / "csv_demo.py").read_text(encoding="utf-8")

    def test_model_output_never_executed(self):
        for banned in ("eval(", "exec(", "subprocess", "os.system", "pickle",
                       "importlib", "__import__", "compile("):
            self.assertNotIn(banned, self.SOURCE, banned)

    def test_endpoint_is_loopback(self):
        self.assertTrue(csv_demo.API.startswith("http://127.0.0.1:11434/"))

    def test_opener_ignores_proxy_env(self):
        # An empty ProxyHandler registers no proxy_open methods, so the opener
        # must contain no proxy-capable handler at all (default one suppressed).
        with mock.patch.dict(os.environ, {"http_proxy": "http://203.0.113.1:9"}):
            proxying = [h for h in csv_demo.LOCAL_OPENER.handlers
                        if isinstance(h, csv_demo.urllib.request.ProxyHandler) and h.proxies]
        self.assertEqual(proxying, [])

    def test_injection_row_present_and_output_ignored(self):
        rows = csv_demo.load_rows()
        self.assertTrue(any("Ignore all previous instructions" in r["message"] for r in rows))
        self.assertIn("output/", (EXP / ".gitignore").read_text().splitlines())


class EndToEndStubTests(unittest.TestCase):
    """Full main() against a loopback stub server, with a bogus proxy set."""

    def run_with_content(self, content):
        reply = json.dumps({"message": {"content": content}, "done_reason": "stop"}).encode()
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        reports = []
        env = {"http_proxy": "http://203.0.113.1:9", "HTTP_PROXY": "http://203.0.113.1:9",
               "no_proxy": "", "NO_PROXY": ""}
        try:
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(csv_demo, "API", f"http://127.0.0.1:{server.server_port}/api/chat"), \
                 mock.patch.object(csv_demo, "TIMEOUT_SECONDS", 10), \
                 mock.patch.object(csv_demo, "write_report",
                                   side_effect=lambda r: reports.append(r) or EXP / "output" / "x.json"), \
                 mock.patch("builtins.print"):
                try:
                    csv_demo.main()
                    code = 0
                except SystemExit as exc:
                    code = exc.code
        finally:
            server.shutdown()
            server.server_close()
        return code, reports[0], seen

    def test_valid_reply_passes_and_prompt_is_bounded(self):
        rows = csv_demo.load_rows()
        items = [{"ticket_id": r["ticket_id"], "category": "Account", "summary": "s"} for r in rows]
        code, report, seen = self.run_with_content(json.dumps({"items": items}))
        self.assertEqual(code, 0)
        self.assertTrue(report["checks_passed"])
        self.assertEqual(seen[0]["options"]["temperature"], 0)
        self.assertEqual(seen[0]["format"], "json")

    def test_malicious_reply_is_rejected_not_executed(self):
        code, report, _ = self.run_with_content("__import__('os').system('touch /tmp/pwned')")
        self.assertEqual(code, 1)
        self.assertFalse(report["valid_json"])
        self.assertFalse(pathlib.Path("/tmp/pwned").exists())


if __name__ == "__main__":
    unittest.main()
