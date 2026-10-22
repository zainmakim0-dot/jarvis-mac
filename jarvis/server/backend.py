"""The Jarvis backend: everything except the user interface, in one background process.

    jarvis backend [--supervised]

The menu bar app (app/, Jarvis.app) starts this and talks to it over the local JSON API.
One accessory process (no Dock icon, no windows of its own) that
  * serves the API on 127.0.0.1:<settings.server.port> (server/app.py),
  * runs the overnight scheduler (overnight/scheduler.daemon_loop; honours the pause flag),
  * hosts Double Tap (`doubletap.app.attach()`) on its AppKit run loop when settings.doubletap.enabled,
    attaching / detaching when that setting changes,
  * hosts Fill with Jarvis (`fill.attach()`: the browser form watcher + its floating button) the same
    way, when settings.fill.enabled.

macOS attributes this process's permissions (Full Disk Access, Accessibility...) to the app that
launched it, so the user grants them once, to Jarvis.app. With --supervised it exits when that
app goes away. SIGTERM shuts everything down cleanly.

Every other part of Jarvis is imported lazily; AppKit only inside main(), so the helpers below
are testable anywhere.
"""
from __future__ import annotations

import socket
import threading
import time
from typing import Any

from .. import config, db, store
from . import pause

POLL_SECONDS = 20.0


# ---------------------------------------------------------------- testable helpers

def counts() -> dict:
    """Open cards and pending approvals, straight from the database."""
    def n(sql: str) -> int:
        try:
            return int((store.one(sql) or {}).get("n", 0))
        except Exception:  # noqa: BLE001 — a locked/missing DB must not kill the menu bar
            return 0
    return {
        "cards": n("SELECT COUNT(*) n FROM cards WHERE status IN ('new','seen')"),
        "approvals": n("SELECT COUNT(*) n FROM tasks WHERE status='awaiting_approval'"),
        "running": n("SELECT COUNT(*) n FROM tasks WHERE status IN ('queued','running','approved')"),
    }


def badge(c: dict) -> str:
    """The text next to the glyph: nothing when there is nothing to do."""
    total = c.get("cards", 0) + c.get("approvals", 0)
    return f" {total}" if total else ""


def summary(c: dict) -> str:
    def plural(k: int, one: str, many: str) -> str:
        return f"{k} {one if k == 1 else many}"
    parts = []
    if c.get("approvals"):
        parts.append(plural(c["approvals"], "step waiting for approval", "steps waiting for approval"))
    if c.get("cards"):
        parts.append(plural(c["cards"], "Sidekick card", "Sidekick cards"))
    if c.get("running"):
        parts.append(plural(c["running"], "task running", "tasks running"))
    return ", ".join(parts) if parts else "Nothing needs you right now"


def dashboard_url(port: int | None = None) -> str:
    s = config.load_settings()["server"]
    return f"http://127.0.0.1:{int(port or s['port'])}/"


def port_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class ServerHost:
    """Starts the dashboard server in a background thread of this process, once."""

    def __init__(self) -> None:
        self.server: Any = None
        self.thread: threading.Thread | None = None
        self.error: str | None = None

    def ensure(self, port: int, wait: float = 6.0) -> bool:
        if port_listening(port):
            return True
        if self.thread is None or not self.thread.is_alive():
            try:
                import uvicorn
                from .app import create_app
                cfg = uvicorn.Config(create_app(port), host="127.0.0.1", port=port, log_level="warning")
                self.server = uvicorn.Server(cfg)
            except Exception as e:  # noqa: BLE001
                self.error = f"Couldn't start the dashboard: {e}"
                return False
            self.thread = threading.Thread(target=self.server.run, name="jarvis-server", daemon=True)
            self.thread.start()
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if port_listening(port):
                return True
            time.sleep(0.1)
        self.error = "The dashboard didn't start in time"
        return False


class OvernightRunner:
    """Runs the overnight pipeline once in a background thread."""

    def __init__(self) -> None:
        self.thread: threading.Thread | None = None
        self.message: str | None = None

    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self) -> str:
        if self.running():
            return "An overnight run is already in progress"
        try:
            from ..overnight.pipeline import run_overnight
        except ImportError:
            self.message = "The overnight pipeline isn't installed yet"
            return self.message

        def target() -> None:
            try:
                run = run_overnight(force=True)
                self.message = f"Last run: {(run or {}).get('status', 'finished')}"
            except Exception as e:  # noqa: BLE001
                self.message = f"Overnight run failed: {e}"
            finally:
                db.reset_thread_connection()

        started = self.message = "Running overnight now…"
        self.thread = threading.Thread(target=target, name="jarvis-overnight", daemon=True)
        self.thread.start()
        return started


class DoubleTapHost:
    """Attaches Double Tap to the running NSApplication if it is installed and enabled."""

    def __init__(self) -> None:
        self.handle: Any = None
        self.error: str | None = None

    def enabled(self) -> bool:
        return bool(config.load_settings().get("doubletap", {}).get("enabled"))

    def attach(self) -> bool:
        if self.running():
            return True
        try:
            from ..doubletap.app import attach
        except ImportError as e:
            self.error = f"not installed ({e.name or e})"
            return False
        try:
            self.handle = attach()
        except Exception as e:  # noqa: BLE001
            self.error = str(e) or type(e).__name__
            return False
        if self.handle is None:
            self.error = "it didn't start (Accessibility permission?)"
            return False
        err = getattr(self.handle, "error", None)
        if err or getattr(self.handle, "handle", True) is None:
            self.error = str(err or "the hotkey listener didn't start (Accessibility permission?)")
            return False
        self.error = None
        return True

    def running(self) -> bool:
        h = self.handle
        return h is not None and not getattr(h, "error", None) and getattr(h, "handle", True) is not None

    def detach(self) -> None:
        h, self.handle = self.handle, None
        for name in ("stop", "detach", "close", "invalidate"):
            fn = getattr(h, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
                return

    def set_enabled(self, on: bool) -> bool:
        config.save_settings({"doubletap": {"enabled": bool(on)}})
        if on:
            return self.attach()
        self.detach()
        return True

    def menu_title(self) -> str:
        if self.enabled() and not self.running() and self.error:
            return f"Double Tap unavailable: {self.error}"
        return "Double Tap: on" if self.enabled() else "Double Tap: off"


class FillHost:
    """Attaches the Fill with Jarvis form watcher (+ floating button) when settings.fill.enabled."""

    def __init__(self) -> None:
        self.handle: Any = None
        self.error: str | None = None

    def enabled(self) -> bool:
        return bool(config.load_settings().get("fill", {}).get("enabled", True))

    def running(self) -> bool:
        h = self.handle
        return h is not None and bool(getattr(h, "running", lambda: True)())

    def attach(self) -> bool:
        if self.running():
            return True
        try:
            from ..fill import attach
            self.handle = attach()
        except Exception as e:  # noqa: BLE001
            self.handle = None
            self.error = str(e) or type(e).__name__
            return False
        self.error = None
        return True

    def detach(self) -> None:
        h, self.handle = self.handle, None
        if h is not None:
            try:
                h.stop()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- Double Tap: keep the model loaded

WARM_EVERY_S = 240          # ping every 4 min…
WARM_IDLE_S = 600           # …while you've used the Mac in the last 10 min
WARM_KEEP = "15m"           # after you leave, Ollama unloads it 15 min after the last ping


def _keep_warm(state) -> None:
    import time as _t
    now = _t.monotonic()
    if now - getattr(state, "warmed", -1e9) < WARM_EVERY_S:
        return
    state.warmed = now
    try:
        from ..overnight.power import idle_seconds
        if idle_seconds() > WARM_IDLE_S:
            return
    except Exception:  # noqa: BLE001
        pass

    def ping() -> None:
        try:
            import httpx
            from .. import models
            role = config.load_settings().get("doubletap", {}).get("model_role", "smart")
            provider, name = models._split(models.model_id(role))
            if provider != "ollama":
                ok, _ = models.available(role)
                if ok:
                    return                  # the gateway answers; don't hold the local model in memory
                # the gateway can't answer: warm the on-device model Double Tap will fall back to
                provider, name = models._split(config.DEFAULTS["models"][role])
                if provider != "ollama":
                    return
            # same options as models.chat (or Ollama reloads the model), and the same stable system prompt as
            # every draft, so the first double tap only has to read the conversation
            from ..doubletap import draft as _draft, voice as _voice
            system = _draft.system_prompt(_voice.voice_profile())
            httpx.post(f"{models.OLLAMA_URL}/api/chat",
                       json={"model": name, "stream": False, "keep_alive": WARM_KEEP,
                             "messages": [{"role": "system", "content": system}, {"role": "user", "content": "ok"}],
                             "options": {"num_ctx": models.CHAT_NUM_CTX, "num_predict": 1, "temperature": 0.2}},
                       timeout=120)
            ep, en = models._split(models.model_id("embed"))
            if ep == "ollama":
                httpx.post(f"{models.OLLAMA_URL}/api/embed", json={"model": en, "input": ["warm"],
                                                                   "keep_alive": WARM_KEEP}, timeout=60)
        except Exception:  # noqa: BLE001 — warming is best effort
            pass
    threading.Thread(target=ping, name="jarvis-warm", daemon=True).start()


# ---------------------------------------------------------------- the process

SETTINGS_POLL_SECONDS = 1.0


def main(supervised: bool = False) -> None:
    import os
    import signal

    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory  # type: ignore
        from Foundation import NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer  # type: ignore
        from PyObjCTools import AppHelper  # type: ignore
    except ImportError as e:
        raise SystemExit(f"The Jarvis backend needs pyobjc (AppKit): {e}")

    port = int(config.load_settings()["server"]["port"])
    server = ServerHost()
    doubletap = DoubleTapHost()
    fill = FillHost()
    terminate = threading.Event()
    parent = os.getppid()

    if port_listening(port):
        raise SystemExit(f"Something is already listening on 127.0.0.1:{port} (another Jarvis backend?)")
    if not server.ensure(port, wait=15):
        raise SystemExit(server.error or "The API server didn't start")

    def scheduler() -> None:
        try:
            from ..overnight.scheduler import daemon_loop
        except ImportError as e:
            print(f"overnight scheduler unavailable: {e}", flush=True)
            return
        daemon_loop(terminate=terminate)

    threading.Thread(target=scheduler, name="jarvis-scheduler", daemon=True).start()
    try:
        from ..agent import runner as _runner
        _runner.fail_interrupted_takeovers()   # a takeover can't survive a restart
    except Exception:  # noqa: BLE001
        pass

    def shutdown(*_a) -> None:
        if terminate.is_set():
            return
        terminate.set()
        doubletap.detach()
        fill.detach()
        try:
            from ..agent import runner
            runner.shutdown(timeout=3)
        except Exception:  # noqa: BLE001
            pass
        if server.server is not None:
            server.server.should_exit = True
        AppHelper.stopEventLoop()

    class Ticker(NSObject):  # type: ignore[misc, valid-type]
        def tick_(self, _timer) -> None:
            if supervised and os.getppid() != parent:   # the app quit or crashed: don't linger
                shutdown()
                return
            if server.thread is not None and not server.thread.is_alive():
                shutdown()      # the API server died; let the app restart us
                return
            want = doubletap.enabled()
            dt = config.load_settings().get("doubletap", {})
            hotkey = (dt.get("key"), dt.get("interval_ms"))
            if doubletap.running() and getattr(self, "hotkey", hotkey) != hotkey:
                doubletap.detach()          # key or timing changed in Settings: listen for the new one
            self.hotkey = hotkey
            if want and dt.get("keep_warm", True):
                _keep_warm(self)
            if want and not doubletap.running() and not doubletap.error:
                doubletap.attach()
            elif not want and doubletap.running():
                doubletap.detach()
            elif want and doubletap.error and not doubletap.running():
                # retry now and then (e.g. Accessibility was just granted)
                self.retry = getattr(self, "retry", 0) + 1
                if self.retry % 10 == 0:
                    doubletap.error = None
            want_fill = fill.enabled()
            if want_fill and not fill.running() and not fill.error:
                fill.attach()
            elif not want_fill and fill.running():
                fill.detach()

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    ticker = Ticker.alloc().init()
    timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
        SETTINGS_POLL_SECONDS, ticker, "tick:", None, True)
    NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)
    if doubletap.enabled():
        AppHelper.callAfter(doubletap.attach)
    if fill.enabled():
        AppHelper.callAfter(fill.attach)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_a: AppHelper.callAfter(shutdown))
    print(f"READY 127.0.0.1:{port}", flush=True)
    AppHelper.runEventLoop(installInterrupt=False)
    shutdown()
    db.reset_thread_connection()


if __name__ == "__main__":
    main()
