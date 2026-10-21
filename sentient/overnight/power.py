"""Power and idle state of this Mac.

    on_ac_power() -> bool        # desktops (no battery) count as AC
    idle_seconds() -> float      # seconds since the last keyboard/mouse/trackpad input
    battery() -> dict            # {"ac", "present", "percent", "state", "remaining", "source"}
"""
from __future__ import annotations

import re
import subprocess


def _run(cmd: list[str], timeout: float = 10) -> str | None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def parse_pmset(text: str | None) -> dict:
    """Parse `pmset -g batt` output."""
    out = {"ac": True, "present": False, "percent": None, "state": None, "remaining": None, "source": None}
    if not text:
        out["source"] = "unknown"
        return out
    m = re.search(r"Now drawing from '([^']+)'", text)
    if m:
        out["source"] = m.group(1)
    b = re.search(r"InternalBattery[^\n]*?(\d{1,3})%;\s*([^;]+);\s*([^\n]*)", text)
    if b:
        out["present"] = True
        out["percent"] = int(b.group(1))
        out["state"] = b.group(2).strip()
        rem = re.search(r"(\d+:\d{2}) remaining", b.group(3))
        out["remaining"] = rem.group(1) if rem else None
    if out["source"]:
        out["ac"] = "AC" in out["source"]          # 'AC Power' vs 'Battery Power' / 'UPS Power'
    else:
        out["ac"] = not out["present"] or (out["state"] or "").lower() in ("charging", "charged", "ac attached", "finishing charge")
    return out


def battery() -> dict:
    return parse_pmset(_run(["pmset", "-g", "batt"]))


def on_ac_power() -> bool:
    return bool(battery()["ac"])


def parse_ioreg_idle(text: str | None) -> float | None:
    if not text:
        return None
    m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', text)
    return int(m.group(1)) / 1e9 if m else None


def idle_seconds() -> float:
    """0.0 if it can't be determined (so we never assume the user is away)."""
    v = parse_ioreg_idle(_run(["ioreg", "-c", "IOHIDSystem", "-d", "4", "-r", "-k", "HIDIdleTime"]))
    if v is None:
        v = parse_ioreg_idle(_run(["ioreg", "-c", "IOHIDSystem"]))
    return float(v or 0.0)
