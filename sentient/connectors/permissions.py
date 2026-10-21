"""The permissions checklist shown on the Knowledge page.

    checklist() -> [{key, name, ok, detail, settings_url}]

Every probe is read-only, never prompts the user, runs in parallel with a hard deadline
(< 2s total) and never raises. Results are cached for CACHE_SECONDS.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from ._util import host_app

PANE = "x-apple.systempreferences:com.apple.preference.security?"
URLS = {
    "full_disk_access": PANE + "Privacy_AllFiles",
    "accessibility": PANE + "Privacy_Accessibility",
    "screen_recording": PANE + "Privacy_ScreenCapture",
    "calendars": PANE + "Privacy_Calendars",
    "automation_notes": PANE + "Privacy_Automation",
    "ollama": "https://ollama.com/download",
}
NAMES = {
    "full_disk_access": "Full Disk Access (Mail, Messages)",
    "accessibility": "Accessibility (Double Tap, desktop agent)",
    "screen_recording": "Screen Recording (agent screenshots)",
    "calendars": "Calendars",
    "automation_notes": "Automation → Notes",
    "ollama": "Ollama (on-device models)",
}
ORDER = list(NAMES)

CACHE_SECONDS = 60
DEADLINE = 1.8

# overridable for tests
FDA_PROBES = [Path("~/Library/Messages/chat.db").expanduser(),
              Path("~/Library/Application Support/com.apple.TCC/TCC.db").expanduser()]
MAIL_ROOT = Path("~/Library/Mail").expanduser()

_cache: dict = {"t": 0.0, "ttl": 0.0, "items": None}
_lock = threading.Lock()


def _entry(key: str, ok: bool | None, detail: str) -> dict:
    """`ok` is always a bool (unknown counts as not ok); `status` tells unknown apart."""
    status = "granted" if ok else ("unknown" if ok is None else "missing")
    return {"key": key, "name": NAMES[key], "ok": bool(ok), "status": status, "detail": detail,
            "settings_url": URLS[key]}


# ---------------------------------------------------------------- probes

def _probe_fda() -> tuple[bool | None, str]:
    import sqlite3
    from urllib.parse import quote
    probes = list(FDA_PROBES)
    try:
        for v in sorted(MAIL_ROOT.glob("V*"), reverse=True):
            probes.insert(1, v / "MailData" / "Envelope Index")
            break
    except PermissionError:
        return False, f"{host_app()} can't read ~/Library/Mail — add it under Full Disk Access"
    except OSError:
        pass
    saw_any = False
    for p in probes:
        try:
            with open(p, "rb") as f:
                f.read(16)
            saw_any = True
            if p.suffix == ".db" or p.name == "Envelope Index":
                c = sqlite3.connect(f"file:{quote(str(p))}?mode=ro", uri=True, timeout=0.5)
                try:
                    c.execute("SELECT count(*) FROM sqlite_master").fetchone()
                finally:
                    c.close()
            return True, f"granted to {host_app()}"
        except FileNotFoundError:
            continue
        except PermissionError:
            return False, f"not granted — add {host_app()} under Full Disk Access, then restart it"
        except sqlite3.OperationalError as e:
            if "authorization denied" in str(e).lower() or "unable to open" in str(e).lower():
                return False, f"not granted — add {host_app()} under Full Disk Access, then restart it"
            return True, f"granted to {host_app()}"  # readable file; db busy is fine
    if not saw_any:
        return None, "unknown — no Mail/Messages data on this Mac to test with"
    return False, "not granted"


def _probe_accessibility() -> tuple[bool | None, str]:
    from ApplicationServices import AXIsProcessTrusted
    return (True, f"granted to {host_app()}") if AXIsProcessTrusted() else \
        (False, f"not granted — add {host_app()} under Accessibility")


def _probe_screen() -> tuple[bool | None, str]:
    import Quartz
    if not hasattr(Quartz, "CGPreflightScreenCaptureAccess"):
        return None, "unknown on this macOS version"
    return (True, f"granted to {host_app()}") if Quartz.CGPreflightScreenCaptureAccess() else \
        (False, f"not granted — add {host_app()} under Screen Recording")


def _probe_calendars() -> tuple[bool | None, str]:
    import EventKit
    st = int(EventKit.EKEventStore.authorizationStatusForEntityType_(EventKit.EKEntityTypeEvent))
    return {
        0: (None, "not asked yet — Sentient asks the first time it reads your calendar"),
        1: (False, "restricted by a device policy"),
        2: (False, f"denied — allow {host_app()} under Calendars (Full Access)"),
        3: (True, "full access granted"),
        4: (False, "add-only access — switch to Full Access under Calendars"),
    }.get(st, (None, f"unknown status {st}"))


class _AEDesc(ctypes.Structure):
    _fields_ = [("descriptorType", ctypes.c_uint32), ("dataHandle", ctypes.c_void_p)]


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


def automation_status(bundle_id: str) -> int:
    """AEDeterminePermissionToAutomateTarget without prompting: 0 granted, -1743 denied,
    -1744 would need consent (not asked yet), -600 target not running."""
    cs = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    cs.AECreateDesc.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long, ctypes.POINTER(_AEDesc)]
    cs.AECreateDesc.restype = ctypes.c_int16
    cs.AEDeterminePermissionToAutomateTarget.argtypes = [ctypes.POINTER(_AEDesc), ctypes.c_uint32,
                                                         ctypes.c_uint32, ctypes.c_bool]
    cs.AEDeterminePermissionToAutomateTarget.restype = ctypes.c_int32
    cs.AEDisposeDesc.argtypes = [ctypes.POINTER(_AEDesc)]
    desc = _AEDesc()
    bid = bundle_id.encode()
    err = cs.AECreateDesc(_fourcc("bund"), bid, len(bid), ctypes.byref(desc))
    if err != 0:
        raise OSError(f"AECreateDesc failed: {err}")
    try:
        return int(cs.AEDeterminePermissionToAutomateTarget(ctypes.byref(desc), _fourcc("****"), _fourcc("****"),
                                                           False))
    finally:
        cs.AEDisposeDesc(ctypes.byref(desc))


def _probe_notes() -> tuple[bool | None, str]:
    st = automation_status("com.apple.Notes")
    if st == 0:
        return True, f"{host_app()} may read Notes"
    if st == -1743:
        return False, f"denied — allow {host_app()} → Notes under Automation"
    if st == -1744:
        return None, "not asked yet — macOS asks the first time Sentient reads Notes"
    if st == -600:
        return None, "unknown — asked on first use (Notes isn't running right now)"
    return None, f"unknown (status {st}) — asked on first use"


def _probe_ollama() -> tuple[bool | None, str]:
    import json
    import urllib.request
    url = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    if not url.startswith("http"):
        url = "http://" + url
    try:
        with urllib.request.urlopen(f"{url}/api/tags", timeout=1.2) as r:
            models = [m.get("name") for m in json.loads(r.read() or b"{}").get("models", [])]
    except Exception:  # noqa: BLE001
        return False, "Ollama isn't running — open the Ollama app or run `ollama serve`"
    if not models:
        return False, "Ollama is running but has no models — run `ollama pull qwen2.5:7b`"
    return True, f"running with {len(models)} model{'s' if len(models) != 1 else ''}"


PROBES = {
    "full_disk_access": _probe_fda,
    "accessibility": _probe_accessibility,
    "screen_recording": _probe_screen,
    "calendars": _probe_calendars,
    "automation_notes": _probe_notes,
    "ollama": _probe_ollama,
}


def _safe(key: str):
    try:
        ok, detail = PROBES[key]()
        return _entry(key, ok, detail)
    except Exception as e:  # noqa: BLE001
        return _entry(key, None, f"couldn't check ({type(e).__name__}: {e})")


_pool = ThreadPoolExecutor(max_workers=len(ORDER), thread_name_prefix="perm")


def checklist(force: bool = False) -> list[dict]:
    """[{key, name, ok, status, detail, settings_url}] in a fixed order."""
    try:
        with _lock:
            if not force and _cache["items"] is not None and time.time() - _cache["t"] < _cache["ttl"]:
                return [dict(x) for x in _cache["items"]]
        futs = {k: _pool.submit(_safe, k) for k in ORDER}
        wait(list(futs.values()), timeout=DEADLINE)
        out = []
        complete = True
        for k in ORDER:
            f = futs[k]
            if f.done():
                out.append(f.result())
            else:
                complete = False
                out.append(_entry(k, None, "still checking — try again in a moment"))
        with _lock:
            _cache.update(t=time.time(), ttl=CACHE_SECONDS if complete else 5.0, items=out)
        return [dict(x) for x in out]
    except Exception as e:  # noqa: BLE001 — never break the dashboard
        return [_entry(k, None, f"couldn't check ({e})") for k in ORDER]


# Importing this submodule binds `sentient.connectors.permissions` to the module, shadowing
# the package-level `permissions()` function. Make the module itself callable so
# `connectors.permissions()` keeps working however it was imported.
class _CallableModule(__import__("types").ModuleType):
    def __call__(self, *args, **kwargs) -> list[dict]:
        return checklist(*args, **kwargs)


__import__("sys").modules[__name__].__class__ = _CallableModule
