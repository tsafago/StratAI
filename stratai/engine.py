"""One serialized owner for model acquisition, launch, readiness and teardown."""

import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time

from desktop import DEFAULT_CONTEXT, GLIMMER, QWEN, ROOT, secret, write
from opencode import OpenCode, profile
from web import StrataWeb


CONTROL = ROOT / "strata-0.2.38"
FEED = "https://github.com/Niko1221/Strata/releases/download/v0.2.38/strata-feed.json"


class Cancelled(RuntimeError):
    pass


def endpoint(cfg):
    address = ipaddress.IPv4Address(cfg["host"])
    if address.is_multicast or address.is_reserved or not 1 <= cfg["port"] <= 65535:
        raise ValueError("Choose a local IPv4 address and port from 1 to 65535.")
    return "127.0.0.1" if address.is_unspecified else str(address), cfg["port"]


def check_port(cfg, owned=None):
    endpoint(cfg)
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            # Validate the interface even when the old model still holds the destination port.
            port = 0 if owned and owned["port"] == cfg["port"] else cfg["port"]
            sock.bind((cfg["host"], port))
        except OSError as e:
            raise RuntimeError(f"{cfg['host']}:{cfg['port']} unavailable: {e.strerror}. Check Strata settings.") from e


def api(cfg, path, key, body=None):
    conn = http.client.HTTPConnection(*endpoint(cfg), timeout=60 if body else 3)
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        conn.request("POST" if body else "GET", path, json.dumps(body) if body else None, headers)
        resp = conn.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"Strata {path} returned HTTP {resp.status}. Check access settings.")
        return json.load(resp)
    finally:
        conn.close()


def space(plans):
    disks = {}
    for model, plan in plans:
        path = Path(model["path"])
        while not path.exists():
            path = path.parent
        disk = disks.setdefault(path.stat().st_dev, dict(free=shutil.disk_usage(path).free / 1e9,
                                                         download=0, prepare=0, engine=0))
        download = plan["download"]
        if download["gb"] is None:
            raise RuntimeError("Strata could not estimate the download. Check the model folder.")
        disk["download"] += download["gb"]
        if not model["installed"] or any(p["kind"] == "weights" for p in download["parts"]):
            disk["prepare"] += model["extra"]
        if not download["engine_usable"]:
            disk["engine"] = 3
    return list(disks.values())


def estimate(disks):
    messages = []
    for d in disks:
        messages.append(f"{d['download']:.1f} GB download + {d['prepare']:.1f} GB preparation"
                        + (" + 3 GB engine reserve" if d["engine"] else "") + f"; {d['free']:.1f} GB free.")
    return "\n".join(messages)


def require_space(disks):
    for disk in disks:
        if disk["free"] < disk["download"] + disk["prepare"] + disk["engine"]:
            raise RuntimeError("Not enough disk space. " + estimate(disks))


def command(args, cwd, env, cancel, timeout, plain=False, tick=None):
    with subprocess.Popen(args, cwd=cwd, env=env, text=True, errors="replace", stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as proc:
        deadline = time.monotonic() + timeout
        while True:
            try:
                out, err = proc.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if not cancel.is_set() and time.monotonic() < deadline:
                    if tick:
                        tick()
                    continue
                os.killpg(proc.pid, signal.SIGINT)
                try:
                    proc.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate()
                if cancel.is_set():
                    raise Cancelled("Cancelled.")
                raise RuntimeError("Strata timed out. Check the driver and available memory.")
    if plain and not proc.returncode:
        return
    # Terminal 0.2.38 appends human-readable rows after --status --output json.
    try:
        result, _ = json.JSONDecoder().raw_decode(out.lstrip())
    except ValueError:
        result = {}
    if proc.returncode or not result or not result.get("ok", True):
        error = result.get("error")
        message = (error.get("message") if isinstance(error, dict) else error) or err.strip() or "Check the Strata installation."
        if env.get("STRATAI_KEY"):
            message = message.replace(env["STRATAI_KEY"], "[redacted]")
        raise RuntimeError(message[-500:])
    return result


class Controller:
    def __init__(self, cfg, notify):
        self.cfg, self.notify = cfg, notify
        self.cancel = threading.Event()
        self.services = {"opencode": OpenCode(), "strata": StrataWeb()}
        self.active = self.record = None
        self.info = {}
        self.key = ""
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if not runtime or Path(runtime).stat().st_uid != os.getuid() or Path(runtime).stat().st_mode & 0o077:
            raise RuntimeError("Sign in to a desktop session with a private XDG_RUNTIME_DIR.")
        self.run = Path(runtime) / "stratai"
        self.run.mkdir(mode=0o700, exist_ok=True)
        self.marker = self.run / "owner.json"
        if self.marker.exists():
            self.record = json.loads(self.marker.read_text())
        # Terminal saves both presets and run configs, including any key. Keep them in session RAM.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("STRATA_", "PYTHON"))}
        self.env.update(XDG_STATE_HOME=str(self.run), STRATA_PROFILE_DIR=str(self.run / "profiles"),
                        STRATA_LAUNCH_PRESET_DIR=str(self.run / "presets"),
                        STRATA_RUNTIME_DIR=str(self.run / "runtime"))

    def cli(self, *args, plain=False, timeout=120, cleanup=False, tick=None):
        env = {**self.env, "STRATAI_KEY": self.key}
        if "--gpu" in args:
            # --backend persists a choice in Strata's shared settings. Scope it to this process instead.
            vendor = self.cfg["device"].split(":")[0]
            env["STRATA_ENGINE_BACKEND"] = {"amd": "hip", "nvidia": "cuda", "intel": "sycl"}[vendor]
        argv = [*args, *([] if plain else ["--output", "json"])]
        if "--save-preset" in args:
            with tempfile.TemporaryDirectory(dir=self.run) as directory:
                progress = Path(directory) / "progress.json"
                previous = None

                def update():
                    nonlocal previous
                    if progress.exists():
                        event = json.loads(progress.read_text())
                        if event != previous:
                            self.notify(*event)
                            previous = event

                return command([CONTROL / "python/bin/python3", "-s", ROOT / "launch.py", progress, *argv],
                               CONTROL, env, self.cancel, timeout, tick=update)
        return command([CONTROL / "bin/strata", *argv], CONTROL, env,
                       threading.Event() if cleanup else self.cancel, timeout, plain, tick)

    def probe(self):
        self.info = command([str(CONTROL / "python/bin/python3"), str(ROOT / "probe.py")],
                            CONTROL, self.env, self.cancel, 90)
        for model, label in ((QWEN, "Qwen4-35B-A3B GSQ-RCO-Q4_K_S"),
                             (GLIMMER, "Muse-Glimmer 1.5 30B GSQ-RCO-IQ2_XS")):
            if model in self.info["models"]:
                self.info["models"][model]["label"] = label

    def model(self, name):
        if name not in self.info["models"]:
            raise RuntimeError(f"{name} is unavailable in this Strata catalog. Choose another model.")
        return self.info["models"][name]

    def inference(self, name, cfg):
        model = self.model(name)
        choices = model["contexts"]
        saved = cfg["inference"].get(name, {})
        context = saved.get("context", max(n for n in choices if n <= DEFAULT_CONTEXT))
        effort = saved.get("effort")
        if context not in choices or (effort is not None and effort not in model["efforts"]):
            raise ValueError("Unsupported context or thinking level. Review the model settings.")
        return context, effort

    def fingerprint(self, name, cfg=None):
        cfg = cfg or self.cfg
        cards = [[g.get(k) for k in ("vendor", "index", "name", "arch", "driver", "vram_gb")]
                 for g in self.info["cards"]]
        identity = [name, cfg["device"], cards, self.info["cpu"], self.info["ram"], self.info.get("engines"),
                    self.info["kernel"], socket.gethostname(), CONTROL.name, *self.inference(name, cfg)]
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def launch_args(self, name, cfg, option=None):
        m = self.model(name)
        context, effort = self.inference(name, cfg)
        args = ["launch", "--no-tui", "--yes", "--family", m["family"], "--model", m["build"],
                "--port", str(cfg["port"]), "--context", str(context), "--parallel", "1", "--feed", FEED]
        if effort:
            args += ["--thinking" if m["family"] == "ling-3.2-air" else "--effort", effort]
        endpoint(cfg)
        host = cfg["host"]
        if host in ("0.0.0.0", "127.0.0.1"):
            args += ["--access", "lan" if host == "0.0.0.0" else "local"]
        else:
            args += ["--listen", host]
        if cfg["key"]:
            if not self.key:
                self.key = secret("lookup")
            args += ["--api-key-env", "STRATAI_KEY"]
        else:
            args += ["--no-api-key"]
        if cfg["device"] != "auto":
            if cfg["device"] not in self.info["devices"]:
                raise RuntimeError("Selected graphics cards are unavailable. Choose Automatic in Strata settings.")
            args += ["--gpu", cfg["device"].split(":")[1]]
        if option is None:
            option = cfg["tuning"].get(self.fingerprint(name, cfg))
        if option == "prefill":
            args += ["--set", "prefill=2048"]
        elif option == "draft":
            sidecar = m["family"] in ("glimmer", "nemochonk", "ling-3.2-air", "qwen4-35b-a3b")
            args += ["--mtp" if sidecar else "--drafting", "off"]
        elif option == "rdna2":
            args += ["--set", "STRATA_RDNA2_PERF=0"]
        return args

    def plan(self, name, cfg, option=None):
        plan = self.cli(*self.launch_args(name, cfg, option), "--plan")["plan"]
        model = self.model(name)
        if (plan["model"]["family"], plan["model"]["model"]) != (model["family"], model["build"]):
            raise RuntimeError("Strata selected a different build. Launch cancelled.")
        settings = plan["settings"]
        context, effort = self.inference(name, cfg)
        field = "thinking" if model["family"] == "ling-3.2-air" else "effort"
        if settings["context"] != context or (effort and settings.get(field) != effort):
            raise RuntimeError("Strata planned a different context or thinking level. Review model settings.")
        host = {"local": "127.0.0.1", "lan": "0.0.0.0", "address": settings["listen"]}.get(settings["access"])
        if (host, settings["port"], settings["no_key"]) != (cfg["host"], cfg["port"], not cfg["key"]):
            raise RuntimeError("Strata planned a different address or authentication mode. Launch cancelled.")
        return plan

    def status(self):
        name = self.record["preset"]
        rows = self.cli("launch", "--status", "--preset", name, cleanup=True)["running"]
        return next((row for row in rows if row["profile"] == "launch-" + name), None)

    def confirm(self):
        row = self.status()
        if not row or row["state"] != "ready":
            return False
        cfg = self.record
        if (row["host"], row["port"]) != (cfg["host"], cfg["port"]):
            raise RuntimeError("Strata reported a different listening address.")
        expected = cfg["expected"]
        health = api(cfg, "/health", self.key)
        if not health.get("loaded"):
            return False
        models = api(cfg, "/v1/models", self.key)["data"]
        loaded = next((m for m in models if m["id"] == expected and m.get("status", {}).get("value") == "loaded"
                       and not m.get("alias_of")), None)
        if (health.get("service") != "strata" or health.get("model") != expected
                or health.get("api_key") != cfg["key"] or not loaded):
            raise RuntimeError("Strata returned the wrong model or authentication mode.")
        self.output_limit = loaded.get("limit", {}).get("output")
        self.health = health
        self.active = cfg["name"]
        return True

    def reconcile(self):
        if not self.record:
            return
        if (not self.cfg["setup"] or self.record.get("temporary")
                or any(self.record[k] != self.cfg[k] for k in ("host", "port", "key"))):
            self.stop()
            return
        if self.record["key"] and not self.key:
            self.key = secret("lookup")
        if self.confirm():
            return
        self.stop()
        raise RuntimeError("The previous model is no longer serving. Select a model to reload it.")

    def stop(self):
        for service in self.services.values():
            service.stop()
        if not self.record:
            return
        self.notify("Unloading model...")
        self.cli("launch", "--stop", "--preset", self.record["preset"], plain=True, cleanup=True, timeout=210)
        if self.status():
            raise RuntimeError("Strata has not released the model. Retry Unload.")
        preset = self.record["preset"]
        for path in (self.run / "presets" / f"{preset}.json",
                     self.run / "strata/launch" / f"{preset}.json",
                     self.run / "profiles" / f"launch-{preset}.json"):
            path.unlink(missing_ok=True)
        self.active = self.record = None
        self.marker.unlink(missing_ok=True)
        self.key = ""

    def load(self, name, *, approved=False, cfg=None, option=None):
        cfg = cfg or self.cfg
        model = self.model(name)
        self.notify("Checking " + model["label"] + "...")
        plan = self.plan(name, cfg, option)
        require_space(space([(model, plan)]))
        if not approved and (plan["download"]["gb"] or not plan["download"]["engine_usable"]):
            raise RuntimeError("Files are missing. Use Install in Models to confirm the download.")
        check_port(cfg, self.record)
        if self.cancel.is_set():
            raise Cancelled("Cancelled.")
        self.stop()
        check_port(cfg)
        args = self.launch_args(name, cfg, option)
        preset = "stratai-" + os.urandom(8).hex()
        self.record = dict(preset=preset, name=name, expected=model["expected"],
                           host=cfg["host"], port=cfg["port"], key=cfg["key"], temporary=option is not None)
        try:
            write(self.marker, json.dumps(self.record))
            self.notify(("Downloading and preparing " if plan["download"]["gb"] else "Loading ")
                        + model["label"] + "...")
            result = self.cli(*args, "--save-preset", preset, timeout=86400)
            if result.get("serving") is False or result.get("profile") != "launch-" + preset or result.get("reused"):
                raise RuntimeError(result.get("message") or "Strata did not start a new owned server.")
            self.notify("Checking model readiness...")
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if self.cancel.is_set():
                    raise Cancelled("Cancelled.")
                if self.confirm():
                    model["installed"] = True
                    return
                time.sleep(1)
            raise RuntimeError("Strata started but the requested model did not become ready.")
        except BaseException:
            self.stop()
            raise

    def setup(self, names):
        local = {**self.cfg, "host": "127.0.0.1", "key": False}
        require_space(space([(self.model(n), self.plan(n, local)) for n in names]))
        first = self.cfg["initial"] if self.cfg["initial"] in names else None
        for name in names:
            if name != first:
                self.load(name, approved=True, cfg=local)
                self.stop()
        if first:
            self.load(first, approved=True)

    def open_web(self, mode):
        if not self.active or not self.confirm():
            raise RuntimeError("Choose a model in Models first.")
        host, port = endpoint(self.record)
        url = f"http://{host}:{port}"
        service = self.services[mode]
        service.stop()
        if mode == "strata":
            return service.start(url, self.active, self.model(self.active)["label"], self.health, self.key, self.cancel)
        _, effort = self.inference(self.active, self.cfg)
        config = profile(url, self.record["expected"], self.health["max_context"],
                         self.health.get("images") is True, self.output_limit, self.model(self.active)["efforts"], effort)
        return service.start(config, self.key, self.cancel)
