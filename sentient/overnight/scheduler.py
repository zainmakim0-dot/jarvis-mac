"""When the overnight run is allowed to happen, and the daemon that waits for it.

    should_run(now=None) -> (bool, reason)
    daemon_loop(max_iterations=None) -> None    # `sentient daemon` (the LaunchAgent runs this)

Rules (settings.overnight): not paused (server/pause.py), inside the night window (which may cross midnight), on AC power
if required, the user idle for at least min_idle_minutes, and only once per night — a window
that already has an ok/partial overnight run is done. A stopped run (user came back) may be
retried later in the same window, and picks up where it left off.
"""
from __future__ import annotations

import signal
import threading
import time
import traceback
from datetime import datetime, timedelta

from .. import config, db, store
from . import power

USER_BACK_IDLE_S = 60
PAUSED_REASON = "paused from the menu bar/dashboard"


def is_paused() -> bool:
    """The "Pause overnight" toggle (server/pause.py: a home()/paused file). Absent module → not paused."""
    try:
        from ..server.pause import is_paused as _is_paused
    except ImportError:
        return (config.home() / "paused").exists()
    try:
        return bool(_is_paused())
    except Exception:  # noqa: BLE001
        return False
STOP_CHECK_EVERY_S = 10


def _hm(s: str) -> tuple[int, int]:
    h, m = str(s).strip().split(":")
    return int(h), int(m)


def window_bounds(now: float | None = None) -> tuple[bool, float, float]:
    """(inside, start_ts, end_ts) of the current window if inside, else of the next one."""
    o = config.load_settings()["overnight"]
    sh, sm = _hm(o["window_start"])
    eh, em = _hm(o["window_end"])
    dt = datetime.fromtimestamp(config.now() if now is None else now)
    day = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    start = day.replace(hour=sh, minute=sm)
    end = day.replace(hour=eh, minute=em)
    if (sh, sm) == (eh, em):  # degenerate: a 24-hour window starting at window_start
        ws = start if dt >= start else start - timedelta(days=1)
        return True, ws.timestamp(), (ws + timedelta(days=1)).timestamp()
    if start < end:  # same-day window, e.g. 01:00–05:00
        if start <= dt < end:
            return True, start.timestamp(), end.timestamp()
        nxt = start if dt < start else start + timedelta(days=1)
        return False, nxt.timestamp(), (nxt + (end - start)).timestamp()
    # crosses midnight, e.g. 23:00–06:30
    if dt >= start:
        return True, start.timestamp(), (end + timedelta(days=1)).timestamp()
    if dt < end:
        return True, (start - timedelta(days=1)).timestamp(), end.timestamp()
    return False, start.timestamp(), (end + timedelta(days=1)).timestamp()


def in_window(now: float | None = None) -> bool:
    return window_bounds(now)[0]


def already_ran(window_start: float) -> dict | None:
    return store.one("SELECT * FROM runs WHERE kind='overnight' AND status IN ('ok','partial') AND finished IS NOT NULL"
                     " AND finished>=? ORDER BY finished DESC LIMIT 1", (window_start,))


def should_run(now: float | None = None) -> tuple[bool, str]:
    o = config.load_settings()["overnight"]
    if is_paused():
        return False, PAUSED_REASON
    inside, ws, _we = window_bounds(now)
    if not inside:
        return False, f"outside the overnight window ({o['window_start']}–{o['window_end']})"
    done = already_ran(ws)
    if done:
        return False, f"already ran tonight (run #{done['id']}, {done['status']})"
    if o.get("require_ac_power", True) and not power.on_ac_power():
        return False, "on battery power — waiting for the charger"
    need = float(o.get("min_idle_minutes", 10)) * 60
    idle = power.idle_seconds()
    if idle < need:
        return False, f"you're using the Mac (idle {int(idle // 60)} min, need {int(need // 60)})"
    return True, "inside the window, on power and idle"


def _log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


class _StopWatch:
    """should_stop for the pipeline: paused, user returned, charger unplugged, or SIGTERM. Throttled."""

    def __init__(self, terminate: threading.Event, require_ac: bool) -> None:
        self.terminate, self.require_ac = terminate, require_ac
        self.last = 0.0
        self.reason: str | None = None

    def __call__(self) -> bool:
        if self.terminate.is_set():
            self.reason = self.reason or "daemon is shutting down"
            return True
        if self.reason:
            return True
        if is_paused():  # a file check: cheap enough to do every time
            self.reason = PAUSED_REASON
            return True
        t = time.monotonic()
        if t - self.last < STOP_CHECK_EVERY_S:
            return False
        self.last = t
        if power.idle_seconds() < USER_BACK_IDLE_S:
            self.reason = "you came back to the Mac"
        elif self.require_ac and not power.on_ac_power():
            self.reason = "the charger was unplugged"
        return self.reason is not None


def daemon_loop(max_iterations: int | None = None, terminate: threading.Event | None = None) -> None:
    """Check every settings.overnight.check_every_minutes; run the pipeline when should_run()."""
    terminate = terminate or threading.Event()

    def on_signal(signum, _frame):
        _log(f"received signal {signum}; stopping")
        terminate.set()

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            try:
                signal.signal(sig, on_signal)
            except (ValueError, OSError):
                pass
    _log(f"sentient daemon started (home {config.home()})")
    last_reason = None
    n = 0
    while not terminate.is_set():
        n += 1
        try:
            ok, reason = should_run()
            if ok:
                from .pipeline import run_overnight
                o = config.load_settings()["overnight"]
                stop = _StopWatch(terminate, bool(o.get("require_ac_power", True)))
                store.log_activity("overnight", "Overnight run starting (Mac idle and charging)")
                _log("starting overnight run")
                run = run_overnight(force=True, progress=lambda m: _log(f"  · {m}"), should_stop=stop)
                msg = f"overnight run #{run.get('id')} finished: {run.get('status')}"
                if run.get("status") == "stopped" and stop.reason:
                    msg += f" ({stop.reason}; will resume later)"
                _log(msg)
                last_reason = None
            elif reason != last_reason:
                _log(f"waiting: {reason}")
                last_reason = reason
        except Exception as e:  # noqa: BLE001 — the daemon must keep going
            _log(f"error: {type(e).__name__}: {e}")
            traceback.print_exc()
            try:
                store.log_activity("overnight", f"Daemon error: {type(e).__name__}: {e}")
            except Exception:  # noqa: BLE001
                pass
        finally:
            db.reset_thread_connection()  # pick up a changed SENTIENT_HOME / release the file between checks
        if max_iterations is not None and n >= max_iterations:
            break
        minutes = float(config.load_settings()["overnight"].get("check_every_minutes", 15))
        terminate.wait(max(5.0, minutes * 60))
    _log("sentient daemon stopped")
