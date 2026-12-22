"""Per-user paths, settings and desktop integration."""

import json
import os
from pathlib import Path
import subprocess
import tempfile


HOME = Path.home()
DATA = Path(os.getenv("XDG_DATA_HOME") or HOME / ".local/share")
ROOT = DATA / "stratai"
CONFIG = Path(os.getenv("XDG_CONFIG_HOME") or HOME / ".config")
SETTINGS = CONFIG / "stratai/settings.json"
START = CONFIG / "autostart/stratai.desktop"
QWEN = "qwen4-35b-a3b-gsq-rco-q4_k_s"
INK = "inkling-2-mini-sq-10"
DEFAULTS = dict(setup=False, models=[QWEN, INK], startup=True, initial=QWEN,
                host="0.0.0.0", port=8080, key=False, device="auto", tuning={})


def write(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        f.write(text)
    os.replace(f.name, path)


def settings():
    return {**DEFAULTS, **json.loads(SETTINGS.read_text())} if SETTINGS.exists() else {
        **DEFAULTS, "tuning": {}, "models": DEFAULTS["models"].copy()}


def launcher(name, flag, icon):
    path = str(ROOT / "main.py").replace("%", "%%")
    for c in '\\`"$':
        path = path.replace(c, "\\\\" + ("\\\\" if c == "\\" else c))
    return (f"[Desktop Entry]\nType=Application\nName={name}\nIcon={icon}\n"
            f'Exec=/usr/bin/python3 "{path}"{flag}\nTerminal=false\nCategories=Utility;\n')


def autostart(enabled):
    if enabled:
        write(START, launcher("StratAI", " --login", "computer"))
    else:
        START.unlink(missing_ok=True)


def save(cfg):
    autostart(cfg["startup"])
    write(SETTINGS, json.dumps(cfg, indent=2) + "\n")


def validate_key(value):
    if (not value or not value.isascii() or not value.isprintable() or "," in value
            or value != value.strip() or value.lower() == "none"):
        raise ValueError("Use one printable API key without commas or surrounding spaces. 'none' is reserved.")
    return value


def secret(action, value=None):
    args = ["secret-tool", action]
    if action == "store":
        validate_key(value)
        args.append("--label=StratAI model API")
    result = subprocess.run([*args, "application", "stratai", "purpose", "inference"],
                            input=value or "", capture_output=True, text=True, timeout=45)
    if result.returncode or (action == "lookup" and not result.stdout):
        raise RuntimeError("Unlock your desktop keyring or configure a Secret Service provider.")
    if action == "lookup":
        return validate_key(result.stdout.rstrip("\n"))


if __name__ == "__main__":
    apps = DATA / "applications"
    write(apps / "stratai.desktop", launcher("StratAI", "", "computer"))
    write(apps / "stratai-harness.desktop", launcher("DeepSeek Harness", " --harness", "utilities-terminal"))
    autostart(settings()["startup"])
