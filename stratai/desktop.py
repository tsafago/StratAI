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
APP_ID = "io.github.tsafago.StratAI"
WEB_APPS = {"strata": ("Strata Web", APP_ID + ".Strata"), "opencode": ("OpenCode Web", APP_ID + ".OpenCode")}
START = CONFIG / "autostart" / (APP_ID + ".desktop")
QWEN = "qwen4-35b-a3b-gsq-rco-q4_k_s"
INK = "inkling-2-mini-sq-10"
GLIMMER = "glimmer-gsq-rco-iq2_xs"
DEFAULT_CONTEXT = 262144
DEFAULTS = dict(setup=False, models=[QWEN, GLIMMER], startup=True, initial=QWEN,
                host="0.0.0.0", port=8080, key=False, device="auto", tuning={}, inference={})


def write(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        f.write(text)
    os.replace(f.name, path)


def settings():
    saved = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    cfg = dict(DEFAULTS, tuning={}, inference={}, models=DEFAULTS["models"].copy())
    cfg.update(saved)
    if "inference" not in saved and cfg["models"] == [QWEN, INK] and cfg["initial"] != INK:
        cfg["models"] = [QWEN, GLIMMER]
    return cfg


def exec_line(flag):
    path = str(ROOT / "main.py").replace("%", "%%")
    for c in '\\`"$':
        path = path.replace(c, "\\\\" + ("\\\\" if c == "\\" else c))
    return f'Exec=/usr/bin/python3 "{path}"{flag}'


def launcher(name, flag, icon):
    return (f"[Desktop Entry]\nType=Application\nName={name}\nIcon={icon}\nStartupWMClass={icon}\n"
            f"{exec_line(flag)}\nTerminal=false\nCategories=Utility;\n")


def autostart(enabled):
    if enabled:
        write(START, launcher("StratAI", " --login", APP_ID))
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


def install_launchers():
    apps = DATA / "applications"
    write(apps / (APP_ID + ".desktop"), launcher("StratAI", "", APP_ID))
    for mode, (title, identity) in WEB_APPS.items():
        write(apps / (identity + ".desktop"), launcher(title, " --" + mode, identity))
    autostart(settings()["startup"])
    for old, flag in ((apps / "stratai.desktop", ""), (apps / "stratai-harness.desktop", " --harness"),
                      (START.with_name("stratai.desktop"), " --login")):
        if old.is_file() and exec_line(flag) in old.read_text().splitlines():
            old.unlink()


if __name__ == "__main__":
    install_launchers()
