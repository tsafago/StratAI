"""Opt-in smoke checks after ./install.sh, with no model or engine downloads."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stratai"))

from desktop import DEFAULTS, INK, QWEN, write
from benchmark import score
from engine import CONTROL
from harness import DSH, environment, profile


class Stream(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path != "/v1/telemetry":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"schema_version": 1, "instance": {"id": "fixture"},
                                     "model": {"loaded": True, "id": QWEN, "context": 32768}}).encode())

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, request))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        time.sleep(.01)
        for delta, reason in [({"role": "assistant", "content": "local-ok"}, None), ({}, "stop")]:
            data = dict(id="chatcmpl-1", object="chat.completion.chunk", created=1, model=request.get("model", QWEN),
                        choices=[dict(index=0, delta=delta, finish_reason=reason)])
            self.wfile.write(("data: " + json.dumps(data) + "\n\n").encode())
        self.wfile.write(b'data: {"choices":[],"usage":{"completion_tokens":2,"prompt_tokens":20,"total_tokens":22}}\n\n')
        self.wfile.write(b"data: [DONE]\n\n")


@unittest.skipUnless(os.environ.get("STRATAI_SMOKE"), "requires installed runtimes and a test desktop")
class LinuxTests(unittest.TestCase):
    def test_real_benchmark_format(self):
        with HTTPServer(("127.0.0.1", 0), Stream) as server, tempfile.TemporaryDirectory() as tmp:
            server.requests = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                out = Path(tmp) / "benchmark"
                result = subprocess.run([CONTROL / "bin/strata", "bench", "run", "--suite", "serving-smoke",
                                         "--concurrency", "2", "--repeat", "3", "--out", out, "--url",
                                         f"http://127.0.0.1:{server.server_port}", "--output", "json"],
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertGreater(score(json.loads((out / "results.json").read_text())).rate, 0)
                self.assertEqual({r["max_tokens"] for _, r in server.requests}, {32, 96})
            finally:
                server.shutdown()

    def test_real_harness_streaming(self):
        with HTTPServer(("127.0.0.1", 0), Stream) as server, tempfile.TemporaryDirectory() as home:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for model in (QWEN, INK):
                    server.requests = []
                    path = Path(home) / "profile.yml"
                    write(path, json.dumps(profile(f"http://127.0.0.1:{server.server_port}", model, 32768)))
                    result = subprocess.run([*DSH, "headless", "--patch", str(path), "Say local-ok"],
                                            cwd=home, env={**environment(""), "DSH_HOME": home},
                                            capture_output=True, text=True, timeout=60, check=True)
                    self.assertIn("local-ok", result.stdout)
                    self.assertTrue(server.requests[0][1]["tools"])
                    for url, req in server.requests:
                        self.assertEqual(url, "/v1/chat/completions")
                        self.assertTrue(req["stream"])
                        self.assertEqual(req["model"], model)
            finally:
                server.shutdown()

    def test_first_run(self):
        from main import App, GLib
        app = App()
        result = {}

        def inspect():
            if app.busy:
                return True
            result["pages"] = app.pages.get_n_pages()
            result["checked"] = {n for n, check in app.checks.items() if check.get_active()}
            result["plans"] = {n: plan["model"]["model"] for n, plan in app.plans.items()}
            result["unload"] = app.tray_menu.get_children()[3].get_sensitive()
            result["visible"] = app.window.get_visible()
            app.cfg["setup"] = True
            app.render()
            result["headers"] = []
            for index in (1, 2, 0):
                app.nav.select_row(app.nav.get_row_at_index(index))
                result["headers"].append((app.header.get_title(), app.pages.get_current_page()))
            app.finish()
            return False

        GLib.timeout_add(300, inspect)
        GLib.timeout_add_seconds(60, app.quit)
        with tempfile.TemporaryDirectory() as config, tempfile.TemporaryDirectory() as runtime:
            env = dict(os.environ, XDG_CONFIG_HOME=config, XDG_RUNTIME_DIR=runtime)
            with patch.dict(os.environ, env), patch("main.settings", return_value=dict(DEFAULTS)):
                app.run(["stratai", "--harness"])
        self.assertEqual(result, dict(pages=3, checked={QWEN, INK}, visible=True, unload=False,
                                      headers=[("Startup", 1), ("Strata", 2), ("Models", 0)],
                                      plans={QWEN: "GSQ-RCO-Q4_K_S", INK: "SQ-10"}))
