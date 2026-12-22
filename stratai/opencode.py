"""Private, on-demand OpenCode Web server using the current Strata model."""

from base64 import b64encode
import http.client
import json
import os
import queue
import re
import secrets
import signal
import subprocess
import threading
import time

from desktop import ROOT


BINARY = ROOT / "opencode-2.6.7"
HOME = ROOT / "opencode"


def profile(url, model, context, images=False, output=None, efforts=(), effort=None):
    # OpenCode needs an explicit input limit to compact. Leave room for the summary itself.
    budget = min(output or context, max(4096, context // 4), context // 2)
    limits = dict(context=context, input=context - budget, output=budget)
    entry = dict(name=model, type="chat", limit=limits, compatibility={"reasoningField": "reasoning_content"},
                 capabilities=dict(tools=True, input=["text", "image"] if images else ["text"], output=["text"]))
    if model.startswith("qwen3.8-"):
        efforts = ("off", "low", "medium", "high")
    if efforts:
        # Otherwise OpenCode infers generic variants, including Medium for Qwen4.
        words = {"off": "none", "on": "high"}
        entry["variants"] = [dict(id=e, body=dict(reasoning_effort=words.get(e, e))) for e in efforts]
        if effort:
            entry["body"] = dict(reasoning_effort=words.get(effort, effort))
    provider = dict(name="Strata (local)", package="@opencode/ai/providers/openai-compatible",
                    settings=dict(baseURL=url + "/v1", apiKey="{env:STRATAI_LOCAL_KEY}"), models={model: entry})
    return dict(model="strata/" + model, providers={"strata": provider}, update="disable", share="disabled",
                policies=[dict(action="provider.use", resource="*", effect="deny"),
                          dict(action="provider.use", resource="strata", effect="allow")],
                compaction=dict(auto=True, buffer=context // 4))


def environment(config, key, home):
    env = {k: os.environ[k] for k in ("USER", "LANG", "SHELL", "PATH", "XDG_RUNTIME_DIR") if k in os.environ}
    env.update(HOME=str(home), OPENCODE_CONFIG_CONTENT=json.dumps(config), STRATAI_LOCAL_KEY=key or "local",
               OPENCODE_SERVER_PASSWORD=secrets.token_urlsafe(32), NO_PROXY="127.0.0.1,localhost")
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        env[f"XDG_{name}_HOME"] = str(home / name.lower())
    return env


def pairing_url(port, password):
    auth = b64encode(("opencode:" + password).encode()).decode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", "/api/pair", headers={"Authorization": "Basic " + auth})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"OpenCode pairing failed (HTTP {response.status}).")
        code = json.load(response)["code"]
        if not re.fullmatch(r"[\w-]+", code):
            raise RuntimeError("OpenCode returned an invalid pairing code.")
        return f"http://127.0.0.1:{port}/auth/connect/{code}"
    finally:
        conn.close()


class OpenCode:
    process = None

    def start(self, config, key, cancel):
        workspace = HOME / "workspace"
        workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
        env = environment(config, key, HOME)
        proc = self.process = subprocess.Popen(
            [BINARY, "serve", "--hostname", "127.0.0.1", "--port", "0"], cwd=workspace, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True, text=True, errors="replace")
        ports = queue.Queue()

        def read():
            with proc.stdout:
                for line in proc.stdout:
                    match = re.fullmatch(r"server listening on http://127\.0\.0\.1:(\d+)/?", line.strip())
                    if match:
                        ports.put(int(match[1]))

        threading.Thread(target=read, daemon=True).start()
        deadline = time.monotonic() + 60
        try:
            while proc.poll() is None and time.monotonic() < deadline and not cancel.is_set():
                try:
                    port = ports.get(timeout=0.2)
                except queue.Empty:
                    continue
                return pairing_url(port, env["OPENCODE_SERVER_PASSWORD"])
            raise RuntimeError("Cancelled." if cancel.is_set() else "OpenCode did not start. Retry or reinstall StratAI.")
        except Exception:
            self.stop()
            raise

    def stop(self):
        proc = self.process
        if proc and proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        self.process = None
