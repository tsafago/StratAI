"""Run the full Strata App Host on loopback with a persistent user workspace."""

import errno
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

from desktop import ROOT, write


HOME = ROOT / "strata-web"
NODE = ROOT / "web-0.2.38/node/node"


class StrataWeb:
    process = None

    def start(self, url, model, label, health, key, cancel):
        state = HOME / "data/state.json"
        if not state.exists():
            # Setup already completed in GTK. Strata's "builtin" search is DuckDuckGo.
            write(state, json.dumps(dict(version=1, setup=dict(complete=True, flowVersion=2, step=4, history=[]),
                                         agentTools=dict(off=[], search=dict(provider="builtin")))))
        workspace = HOME / "workspace"
        workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", 8791))
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
                sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        instance = dict(model=model, apiModelId=health["model"], label=label, key=key,
                        context=health["max_context"], vision=health.get("images") is True)
        env = {k: os.environ[k] for k in ("USER", "HOME", "LANG", "SHELL", "PATH", "XDG_RUNTIME_DIR",
                                         "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS") if k in os.environ}
        with tempfile.TemporaryDirectory(dir=HOME) as tmp:
            ready = Path(tmp) / "ready"
            env.update(STRATA_HOME=str(HOME), STRATA_WORKSPACE=str(workspace), STRATA_SERVER_URL=url,
                       STRATA_BIND="127.0.0.1", STRATA_PORT=str(port), STRATA_REAL_ENGINE="1", STRATA_APP_VERSION="0.2.38",
                       STRATA_EXIT_WITH_PARENT="1", STRATAI_INSTANCE=json.dumps(instance), STRATAI_READY=str(ready))
            self.process = subprocess.Popen([NODE, ROOT / "web.mjs"], cwd=workspace, env=env, start_new_session=True,
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 45
            while self.process.poll() is None and time.monotonic() < deadline and not cancel.wait(.1):
                if ready.exists():
                    return f"http://127.0.0.1:{port}/"
            self.stop()
            raise RuntimeError("Cancelled." if cancel.is_set() else "Strata Web did not start. Retry or reinstall StratAI.")

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None
