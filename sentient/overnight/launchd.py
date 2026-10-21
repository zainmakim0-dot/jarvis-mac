"""The LaunchAgent that starts `sentient daemon` at login.

    install() -> dict      # writes ~/Library/LaunchAgents/com.sentient.daemon.plist and loads it
    uninstall() -> dict    # unloads it and removes the plist
    status() -> dict       # {"installed", "loaded", "pid", "state", "path", "label", "program"}

Uses `launchctl bootstrap/bootout gui/<uid>` and falls back to the legacy `load`/`unload`.
Tests point LAUNCH_AGENTS_DIR at a temp dir and replace `_launchctl`.
"""
from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

from .. import config

LABEL = "com.sentient.daemon"
LAUNCH_AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"


def plist_path() -> Path:
    return Path(LAUNCH_AGENTS_DIR) / f"{LABEL}.plist"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str) -> tuple[int, str]:
    try:
        r = subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


def program_arguments() -> list[str]:
    exe = config.PROJECT_ROOT / ".venv" / "bin" / "sentient"
    if exe.exists():
        return [str(exe), "daemon"]
    return [sys.executable, "-m", "sentient.cli", "daemon"]


def plist_dict() -> dict:
    logs = config.home() / "logs"
    env = {"PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
           "PYTHONUNBUFFERED": "1"}
    for k in ("SENTIENT_HOME", "OLLAMA_HOST"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return {
        "Label": LABEL,
        "ProgramArguments": program_arguments(),
        "WorkingDirectory": str(config.PROJECT_ROOT),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 60,
        "ProcessType": "Adaptive",
        "StandardOutPath": str(logs / "daemon.log"),
        "StandardErrorPath": str(logs / "daemon.err.log"),
        "EnvironmentVariables": env,
    }


def install() -> dict:
    p = plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    (config.home() / "logs").mkdir(parents=True, exist_ok=True)
    with p.open("wb") as f:
        plistlib.dump(plist_dict(), f)
    # replace a previously loaded copy, then load
    _launchctl("bootout", f"{_domain()}/{LABEL}")
    code, out = _launchctl("bootstrap", _domain(), str(p))
    method = "bootstrap"
    if code != 0:
        code2, out2 = _launchctl("load", "-w", str(p))
        method = "load"
        if code2 == 0:
            code, out = 0, out2
        else:
            out = f"{out}; {out2}".strip("; ")
    st = status()
    return {**st, "ok": code == 0 or st["loaded"], "method": method, "detail": out or "loaded"}


def uninstall() -> dict:
    p = plist_path()
    code, out = _launchctl("bootout", f"{_domain()}/{LABEL}")
    if code != 0 and p.exists():
        code, out2 = _launchctl("unload", "-w", str(p))
        out = f"{out}; {out2}".strip("; ")
    existed = p.exists()
    if existed:
        p.unlink()
    st = status()
    return {**st, "ok": not st["installed"], "removed": existed, "detail": out or "unloaded"}


def status() -> dict:
    p = plist_path()
    out = {"label": LABEL, "path": str(p), "installed": p.exists(), "loaded": False, "pid": None, "state": None,
           "program": None}
    if p.exists():
        try:
            with p.open("rb") as f:
                out["program"] = " ".join(plistlib.load(f).get("ProgramArguments") or [])
        except Exception:  # noqa: BLE001
            pass
    code, text = _launchctl("print", f"{_domain()}/{LABEL}")
    if code == 0:
        out["loaded"] = True
        m = re.search(r"^\s*pid = (\d+)", text, re.M)
        out["pid"] = int(m.group(1)) if m else None
        m = re.search(r"^\s*state = (\S+)", text, re.M)
        out["state"] = m.group(1) if m else None
        return out
    code, text = _launchctl("list", LABEL)
    if code == 0:
        out["loaded"] = True
        m = re.search(r'"PID"\s*=\s*(\d+);', text)
        out["pid"] = int(m.group(1)) if m else None
        out["state"] = "running" if out["pid"] else "waiting"
    return out
