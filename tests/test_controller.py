from dataclasses import replace
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stratai"))

import benchmark
from desktop import DEFAULTS, GLIMMER, QWEN, INK, secret, settings
from engine import Cancelled, Controller, command, require_space, space
from launch import transfer
from opencode import environment, profile


class Endpoint(BaseHTTPRequestHandler):
    def do_GET(self):
        model = self.server.model
        if self.path == "/health":
            body = dict(loaded=self.server.loaded, service="strata", model=model, api_key=False, max_context=self.server.context)
        else:
            body = {"data": [{"id": self.server.listed, "status": {"value": "loaded"}}]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *_):
        pass


class Fake(Controller):
    def probe(self):
        pass

    def __init__(self, cfg):
        super().__init__(cfg, lambda _: None)
        self.events = []
        self.server = None
        self.missing = self.wrong = False
        self.info = dict(models={}, devices={"amd:0": "Radeon", "nvidia:0,1": "Pair"},
                         cpu={}, ram=64, cards=[], vendor=None, kernel="linux")
        for n, build in [(INK, "SQ-10"), (QWEN, "GSQ-RCO-Q4_K_S")]:
            self.info["models"][n] = dict(family=n.removesuffix("-" + build.lower()), build=build,
                                          contexts=[8192, 32768, 262144], efforts=["low", "xhigh"] if n == QWEN else [],
                                          label=n, expected=n, path=str(self.run), extra=0, installed=True)

    def cli(self, *args, **kwargs):
        if "--status" in args:
            other = dict(profile="launch-unrelated", state="ready", host="127.0.0.1", port=9999)
            return {"running": [other] + ([self.row] if self.server else [])}
        if "--stop" in args:
            if self.server:
                assert self.row["profile"] == "launch-" + args[args.index("--preset") + 1]
                self.events.append(("stop", self.server.model))
                self.server.shutdown()
                self.server.server_close()
                self.server = None
            return
        build = args[args.index("--model") + 1]
        name = INK if build == "SQ-10" else QWEN
        port = int(args[args.index("--port") + 1])
        access = args[args.index("--access") + 1]
        context = int(args[args.index("--context") + 1])
        effort = args[args.index("--effort") + 1] if "--effort" in args else None
        if "--plan" in args:
            return {"plan": {"model": {"family": self.model(name)["family"], "model": build},
                             "settings": dict(access=access, port=port, listen=None, no_key="--no-api-key" in args,
                                              context=context, effort=effort),
                             "download": {"gb": int(self.missing), "parts": [], "engine_usable": True}}}
        host = "127.0.0.1" if access == "local" else "0.0.0.0"
        self.events.append(("start", name, host))
        self.row = dict(profile="launch-" + args[args.index("--save-preset") + 1], state="ready", port=port, host=host)
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Endpoint)
        self.server.loaded = True
        self.server.context = context
        self.server.model = name
        self.server.listed = "other" if self.wrong else name
        threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        return self.row


class ControllerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runtime = patch.dict(os.environ, XDG_RUNTIME_DIR=tmp.name)
        runtime.start()
        self.addCleanup(runtime.stop)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.c = Fake(dict(DEFAULTS, setup=True, port=sock.getsockname()[1], tuning={}))
        self.addCleanup(self.c.stop)

    def test_setup_switch_and_release(self):
        c = self.c
        c.setup([QWEN, INK])
        self.assertEqual(c.active, QWEN)
        c.load(INK)
        self.assertEqual(c.events, [("start", INK, "127.0.0.1"), ("stop", INK),
                                    ("start", QWEN, "0.0.0.0"), ("stop", QWEN), ("start", INK, "0.0.0.0")])
        c.stop()
        self.assertIsNone(c.active)
        self.assertFalse(c.marker.exists())

    def test_occupied_port_and_missing_files_preserve_running_model(self):
        c = self.c
        c.load(INK)
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                c.load(QWEN, cfg=dict(c.cfg, port=other.getsockname()[1]))
        c.missing = True
        with self.assertRaisesRegex(RuntimeError, "missing"):
            c.load(QWEN)
        self.assertEqual(c.active, INK)
        self.assertEqual(len(c.events), 1)

    def test_wrong_identity_and_lost_engine(self):
        c = self.c
        c.wrong = True
        with self.assertRaisesRegex(RuntimeError, "wrong model"):
            c.load(QWEN)
        self.assertIsNone(c.active)
        c.wrong = False
        c.load(INK)
        c.server.loaded = False
        with self.assertRaisesRegex(RuntimeError, "no longer serving"):
            c.reconcile()
        self.assertIsNone(c.active)

    def test_unexpected_network_plan_preserves_running_model(self):
        c = self.c
        c.load(INK)
        plan = c.plan(QWEN, c.cfg)
        plan["settings"]["access"] = "lan"
        with patch.object(c, "cli", return_value={"plan": plan}):
            with self.assertRaisesRegex(RuntimeError, "different address"):
                c.load(QWEN, cfg=dict(c.cfg, host="127.0.0.1"))
        self.assertTrue(c.confirm())
        self.assertEqual(c.active, INK)

    def test_reserved_or_multiple_keys_rejected_before_storage(self):
        with patch("desktop.subprocess.run") as run:
            for key in ("none", "NONE", "first,second", " ", "key\n"):
                with self.assertRaises(ValueError):
                    secret("store", key)
            run.assert_not_called()

    def test_key_is_not_in_args_and_never_falls_back(self):
        c = self.c
        cfg = dict(c.cfg, host="192.168.1.2", key=True, device="nvidia:0,1")
        with patch("engine.secret", side_effect=RuntimeError("locked")):
            with self.assertRaisesRegex(RuntimeError, "locked"):
                c.launch_args(QWEN, cfg)
        with patch("engine.secret", return_value="test-private-value"):
            args = c.launch_args(QWEN, cfg)
        self.assertNotIn("test-private-value", args)
        self.assertNotIn("--no-api-key", args)
        self.assertIn("--listen", args)
        self.assertIn("--api-key-env", args)
        self.assertIn("0,1", args)
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            c.launch_args(INK, dict(cfg, device="amd:0,nvidia:1"))

    def test_json_status_and_cancellation(self):
        c = self.c
        output = command([sys.executable, "-c", 'print(\'{"ok":true,"running":[]}\\nextra row\')'],
                         c.run, c.env, c.cancel, 5)
        self.assertEqual(output["running"], [])
        c.cancel.set()
        with self.assertRaises(Cancelled):
            command([sys.executable, "-c", "import time;time.sleep(30)"], c.run, c.env, c.cancel, 5)

    def test_disk_and_machine_identity(self):
        c = self.c
        c.model(QWEN).update(extra=23.5, installed=False)
        plan = {"download": dict(gb=43.6, engine_usable=False, parts=[])}
        disks = space([(c.model(QWEN), plan), (c.model(INK), plan)])
        self.assertEqual(len(disks), 1)
        disks[0]["free"] = 105
        with self.assertRaisesRegex(RuntimeError, "disk space"):
            require_space(disks)
        key = c.fingerprint(QWEN)
        c.cfg["device"] = "amd:0"
        self.assertNotEqual(key, c.fingerprint(QWEN))

    def test_per_model_context_effort_and_web_limits(self):
        c = self.c
        old = c.fingerprint(QWEN)
        for name in (QWEN, INK):
            self.assertEqual(c.plan(name, c.cfg)["settings"]["context"], 262144)
        c.cfg["inference"] = {QWEN: dict(context=32768, effort="xhigh")}
        self.assertNotEqual(old, c.fingerprint(QWEN))
        self.assertEqual(c.plan(QWEN, c.cfg)["settings"]["effort"], "xhigh")
        self.assertEqual(c.inference(INK, c.cfg), (262144, None))
        c.load(QWEN)
        with patch.object(c.services["strata"], "start") as start:
            c.open_web("strata")
            self.assertEqual(start.call_args.args[:2], (f"http://127.0.0.1:{c.cfg['port']}", QWEN))
            self.assertEqual(start.call_args.args[3]["max_context"], 32768)
        with patch.object(c.services["opencode"], "start") as start:
            c.open_web("opencode")
            config = start.call_args.args[0]
            self.assertTrue(config["compaction"]["auto"])
            limits = config["providers"]["strata"]["models"][QWEN]["limit"]
            self.assertEqual(limits, dict(context=32768, input=24576, output=8192))
        c.cfg["inference"][INK] = dict(context=32768, effort="low")
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            c.load(INK)
        self.assertTrue(c.confirm())
        config = profile("http://127.0.0.1:8080", INK, 262144, output=16000)
        self.assertEqual(config["providers"]["strata"]["models"][INK]["limit"]["output"], 16000)
        env = environment(config, "test-value", c.run)
        self.assertNotIn("test-value", env["OPENCODE_CONFIG_CONTENT"])

    def test_upgrade_preserves_custom_list_and_sign_in_choices(self):
        path = self.c.run / "settings.json"
        with patch("desktop.SETTINGS", path):
            for initial, models, expected in [(None, [QWEN, INK], [QWEN, GLIMMER]),
                                               (INK, [QWEN, INK], [QWEN, INK]),
                                               (None, [INK], [INK])]:
                path.write_text(json.dumps(dict(setup=True, startup=False, initial=initial, models=models)))
                cfg = settings()
                self.assertEqual((cfg["models"], cfg["startup"], cfg["initial"]), (expected, False, initial))

    def test_resumed_transfer_counts_completed_ranges_not_sparse_length(self):
        root = self.c.run
        (root / "first").write_bytes(b"1" * 100)
        with (root / "second.part").open("wb") as part:
            part.truncate(900)
        job = {"files": [dict(path=str(root / "first"), bytes=100), dict(path=str(root / "second"), bytes=900)]}
        self.assertEqual(transfer({}, job, lambda _: 200, lambda _: 0)[2], 30)
        event = {"download": dict(file="second", done_gb=400 / 1e9)}
        self.assertEqual(transfer(event, job, lambda _: 200, lambda _: 0)[2], 50)
        (root / "second.part").rename(root / "second")
        self.assertEqual(transfer({}, job, lambda _: 0, lambda _: 0)[2], 100)
        self.assertIsNone(transfer({}, {}, lambda _: None, lambda _: 0))

    def test_benchmark_restores_baseline_on_cancel(self):
        c = self.c
        c.load(QWEN)
        base = benchmark.Score(40, .5, 1.0, 1, .7, ())
        with patch("benchmark.measure", side_effect=[base, Cancelled("cancel")]):
            with self.assertRaises(Cancelled):
                benchmark.compare(c)
        self.assertTrue(c.confirm())
        self.assertEqual(c.events[-1], ("start", QWEN, "0.0.0.0"))
        self.assertEqual(c.cfg["tuning"], {})

    def test_noisy_faster_candidate_rejected(self):
        base = benchmark.Score(40, .5, 1.0, 1, .7, ())
        faster = replace(base, rate=45)
        self.assertTrue(faster.better(base))
        for score in [replace(faster, spread=7), replace(faster, first=.7), replace(faster, memory=1),
                      replace(faster, rate=41), replace(faster, mixed_first=1.5)]:
            self.assertFalse(score.better(base))
