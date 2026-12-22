"""Opt-in smoke checks after ./install.sh, with no model or engine downloads."""

from base64 import b64decode
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stratai"))

from desktop import APP_ID, DEFAULTS, GLIMMER, QWEN, ROOT, WEB_APPS
from benchmark import score
from engine import CONTROL, command
from opencode import BINARY, OpenCode, environment, profile
from web import StrataWeb


PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


class Stream(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path in ("/v1/status", "/v1/models"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(dict(service="strata", model=self.server.model, max_context=262144,
                                             data=[dict(id=self.server.model)])).encode())
            return
        if self.path != "/v1/telemetry":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"schema_version": 1, "instance": {"id": "fixture"},
                                     "model": {"loaded": True, "id": QWEN, "context": 32768}}).encode())

    def do_POST(self):
        self.server.auth = self.headers.get("Authorization")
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
    def test_terminal_progress_bridge(self):
        # Exercise the pinned parser, printer hook and real resume ledger, not a network download.
        run = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import launch
from strata_cli import cli
from strata_cli.launch import cmd, runner
from strata_cli.launch.catalog import Catalog
target = Path(sys.argv[2])
def fixture():
    cmd._printer(True)(runner.Event('engine', 'Downloading the engine', 12))
    assert json.loads(target.read_text()) == ['Downloading engine', 12]
    part = target.with_name('weights.part')
    with part.open('wb') as f:
        f.truncate(1000)
    part.with_suffix('.part.chunks').write_text(json.dumps(dict(total=1000, chunk=100, done=[[0, 2], [8, 10]])))
    mcp = Catalog().mcp
    prog = mcp.install_progress(['=== Step 5: Download ==='])
    mcp.combined_progress(prog, dict(files=[dict(path=str(part.with_suffix('')), bytes=1000)]))
    assert json.loads(target.read_text())[1] == 40
    prog = mcp.install_progress(['=== Step 7: Settings ===', 'mmproj: 0.5 / 2.0 GB (25%)'])
    mcp.combined_progress(prog, {})
cli.main = fixture
del sys.argv[1]
launch.main()
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "progress.json"
            subprocess.run([CONTROL / "python/bin/python3", "-s", "-c", run, ROOT, path],
                           cwd=CONTROL, timeout=20, check=True)
            self.assertEqual(json.loads(path.read_text()), ["Downloading picture reader · 0.50 of 2.00 GB", 25])

    def test_full_strata_web(self):
        with HTTPServer(("127.0.0.1", 0), Stream) as server, tempfile.TemporaryDirectory() as home, \
                patch("web.HOME", Path(home)):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            service = StrataWeb()
            try:
                cases = [(QWEN, QWEN, "Low", "low", True), (GLIMMER, GLIMMER, "X-High", "xhigh", False),
                         ("q2_0", "qwen3.8-flash-next-q2_0", "Medium", "medium", True)]
                for name, model, level, expected, images in cases:
                    server.requests = []
                    server.model = model
                    url = service.start(f"http://127.0.0.1:{server.server_port}", name, model,
                                        dict(model=model, max_context=262144, images=images),
                                        "fixture-key", threading.Event())
                    with urlopen(url, timeout=5) as page:
                        token = re.search(r'name="strata-token" content="([^"]+)"', page.read().decode())[1]

                    def request(path, body=None, method=None):
                        req = Request(url + "api/" + path, json.dumps(body).encode() if body else None,
                                      {"x-strata-token": token, "Content-Type": "application/json"}, method=method)
                        with urlopen(req, timeout=45) as response:
                            return response.read().decode()

                    native = json.loads(request("native"))
                    self.assertNotIn("fixture-key", str(native))
                    instance, = native["instances"]
                    self.assertEqual((instance["vision"], instance["context"], native["defaultId"]),
                                     (images, 262144, name))
                    self.assertTrue(json.loads(request("setup"))["complete"])
                    tools = json.loads(request("agent/tools"))
                    self.assertEqual(tools["search"], dict(provider="builtin", keySet=False))
                    search_enabled = next(g["enabled"] for g in tools["groups"] if g["id"] == "search")
                    self.assertEqual(search_enabled, name == QWEN)
                    self.assertEqual(json.loads(request("agent/status"))["routes"][0]["modelId"], model)
                    body = dict(message="Say local-ok", sessionId="test-" + model, thinking=level,
                                nativeModelId=name, mode="manual")
                    result = request("chat/stream", body)
                    self.assertIn("local-ok", result)
                    self.assertEqual(server.auth, "Bearer fixture-key")
                    has_search = any(t["function"]["name"] == "web_search" for t in server.requests[0][1]["tools"])
                    self.assertEqual(has_search, search_enabled)
                    body.update(mode="chat", images=[dict(url="data:image/png;base64," + PIXEL)])
                    if not images:
                        with self.assertRaises(HTTPError) as rejected:
                            request("chat/stream", body)
                        self.assertEqual(rejected.exception.code, 409)
                        del body["images"]
                    self.assertIn("local-ok", request("chat/stream", body))
                    path, sent = server.requests[-1]
                    self.assertEqual((path, sent["model"]), ("/v1/chat/completions", model))
                    self.assertEqual(sent["reasoning_effort"], expected)
                    self.assertEqual("image_url" in str(sent["messages"]), images)
                    if search_enabled:
                        request("agent/tools", {"groups": {"search": False}}, "PUT")
                    service.stop()
            finally:
                service.stop()
                server.shutdown()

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

    def test_real_opencode_streaming(self):
        with HTTPServer(("127.0.0.1", 0), Stream) as server, tempfile.TemporaryDirectory() as home:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                picture = Path(home) / "pixel.png"
                picture.write_bytes(b64decode(PIXEL))
                for model, level in [(QWEN, "low"), (GLIMMER, "xhigh")]:
                    server.requests = []
                    config = profile(f"http://127.0.0.1:{server.server_port}", model, 262144, images=True,
                                     efforts=["low", "high", "xhigh"])
                    result = subprocess.run([BINARY, "run", "--standalone", "--title", "Local", "--file", picture,
                                             "--model", config["model"] + "#" + level, "Say local-ok"],
                                            cwd=home, env=environment(config, "", Path(home)),
                                            capture_output=True, text=True, timeout=60, check=True)
                    self.assertIn("local-ok", result.stdout)
                    self.assertTrue(server.requests[0][1]["tools"])
                    self.assertIn("image_url", str(server.requests[0][1]["messages"]))
                    self.assertEqual(server.requests[0][1]["reasoning_effort"], level)
                    for url, req in server.requests:
                        self.assertEqual(url, "/v1/chat/completions")
                        self.assertTrue(req["stream"])
                        self.assertEqual(req["model"], model)
                        self.assertLessEqual(req["max_completion_tokens"], 65536)
                with patch("opencode.HOME", Path(home)):
                    service = OpenCode()
                    try:
                        self.assertRegex(service.start(config, "", threading.Event()),
                                         r"^http://127\.0\.0\.1:\d+/auth/connect/[\w-]+$")
                    finally:
                        service.stop()
            finally:
                server.shutdown()

    def test_first_run(self):
        from main import App, GLib, Gtk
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
            result["icons"] = all(Gtk.IconTheme.get_default().has_icon(i) for i in
                                  [APP_ID, *(i for _, i in WEB_APPS.values())])
            result["contexts"] = {p["settings"]["context"] for p in app.plans.values()}
            result["vision"] = [p["settings"]["vision"] for p in app.plans.values()]
            app.report("Downloading model · 5.50 of 11.00 GB", 50)
            app.show_details()
            app.activity.close()
            app.show_details()
            result["progress"] = (app.progress.get_fraction(), "50%" in app.log.get_text(),
                                  app.controller.cancel.is_set())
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
                app.run(["stratai", "--opencode"])
        self.assertEqual(result, dict(pages=3, checked={QWEN, GLIMMER}, visible=True, unload=False,
                                      icons=True, contexts={262144}, vision=["on", "on"], progress=(.5, True, False),
                                      headers=[("Startup", 1), ("Strata", 2), ("Models", 0)],
                                      plans={QWEN: "GSQ-RCO-Q4_K_S", GLIMMER: "GSQ-RCO-IQ2_XS"}))
