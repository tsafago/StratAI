"""On-demand, loopback-only DeepSeek Harness process and profile."""

import json
import os
import queue
import re
import signal
import socket
import subprocess
import textwrap
import threading
import time
from urllib.parse import urlsplit

from desktop import ROOT, write


HOME = ROOT / "dsh"
MODULES = ROOT / "harness/node_modules/@deepseek-ai"
DSH = [str(ROOT / "node"), str(MODULES / "dsh/lib/bin.js")]


def profile(url, model, context, images=False):
    budget = min(32768, int(context * 0.30))
    headroom = max(512, min(65536, (context - budget) // 8))
    provider = dict(displayName="Strata", api="openai-completions",
                    apiKeyEnv="STRATAI_LOCAL_KEY", baseURL=url + "/v1",
                    compat={"supportsStore": False},
                    models=[dict(id=model, contextWindow=context, maxTokens=budget,
                                 input=["text", "image"] if images else ["text"])])
    return [
        {"id": "agent-default-model", "config": {"provider": "stratai", "model": model}},
        {"id": "llm-pi-ai", "config": {"providers": {"stratai": provider}}},
        {"id": "llm-deepseek", "disabled": True},
        {"id": "llm-deepseek-account", "disabled": True},
        {"id": "compaction-basic", "config": {"headroomTokens": headroom, "maxTokens": headroom}},
    ]


def web_patch(rows):
    # Web presets isolate compaction. Preserve the shipped plugin lists and !!js expressions.
    policy = json.dumps(rows[-1]["config"])
    patch = "".join("- " + json.dumps(row) + "\n" for row in rows)
    patch += "- " + json.dumps({"id": "workspace-controller",
                                "config": {"documentsDirectory": str(ROOT / "workspaces")}}) + "\n"
    for name in ("standard", "chat", "minimal", "ptc", "cordis"):
        source = (MODULES / f"dsh-web-app/presets/{name}.patch.yml").read_text()
        start = source.index(f"    - id: preset-{name}")
        entry = textwrap.dedent(source[start:])
        entry, count = re.subn(r"(?m)^( +)name: '@deepseek-ai/dsh-compaction-basic'$",
                               rf"\g<0>\n\g<1>config: {policy}", entry)
        if count != 1:
            raise RuntimeError("Unexpected Harness preset. Reinstall StratAI.")
        patch += entry + "\n"
    return patch


def environment(key):
    env = {k: os.environ[k] for k in ("HOME", "USER", "LANG", "SHELL", "PATH", "XDG_RUNTIME_DIR",
                                      "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")
           if k in os.environ}
    env.update(DSH_HOME=str(HOME), STRATAI_LOCAL_KEY=key or "local",
               NO_PROXY="*", PATH=str((ROOT / "node").resolve().parent) + ":" + env["PATH"])
    return env


class Harness:
    process = None
    url = None

    def start(self, rows, key, cancel):
        if self.process and self.process.poll() is None:
            return self.url
        patch = HOME / "stratai.patch.yml"
        write(patch, web_patch(rows))
        workspace = ROOT / "workspaces"
        workspace.mkdir(mode=0o700, exist_ok=True)
        lines = queue.Queue()
        proc = self.process = subprocess.Popen(
            [*DSH, "web", "--patch", str(patch), "--host", "127.0.0.1", "--port", "0", "--no-open"],
            cwd=workspace, env=environment(key), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True, text=True, errors="replace")

        def read():
            with proc.stdout:
                for line in proc.stdout:
                    found = re.search(r"http://127\.0\.0\.1:\d+/(?:\?token=[\w.~-]+)?", line)
                    if found:
                        lines.put(found.group())

        threading.Thread(target=read, daemon=True).start()
        deadline = time.monotonic() + 60
        while proc.poll() is None and time.monotonic() < deadline and not cancel.is_set():
            try:
                url = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            port = urlsplit(url).port
            if port and proc.poll() is None:
                with socket.create_connection(("127.0.0.1", port), timeout=3):
                    self.url = url
                    return url
        self.stop()
        raise RuntimeError("Harness did not start. Retry or reinstall StratAI.")

    def stop(self):
        proc = self.process
        if proc and proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        self.process = self.url = None
