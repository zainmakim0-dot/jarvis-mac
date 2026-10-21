"""Sentient in the menu bar: a small glyph with the count of things waiting for you.

    sentient menubar

One accessory process (no Dock icon) that
  * shows open Sidekick cards + agent steps waiting for approval (polled from the DB every 20s),
  * opens the dashboard, starting the server in-process if nothing is listening on the port,
  * runs the overnight pipeline on demand, and pauses / resumes scheduled runs (home()/paused),
  * hosts Double Tap (`doubletap.app.attach()`) when settings.doubletap.enabled.

Every other part of Sentient is imported lazily; if one is missing the menu says so instead of
crashing. AppKit is only imported inside main(), so the helpers below are testable anywhere.
"""
from __future__ import annotations

import socket
import threading
import time
import webbrowser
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
            self.thread = threading.Thread(target=self.server.run, name="sentient-server", daemon=True)
            self.thread.start()
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if port_listening(port):
                return True
            time.sleep(0.1)
        self.error = "The dashboard didn't start in time"
        return False


def open_dashboard(host: ServerHost, opener=webbrowser.open) -> bool:
    port = int(config.load_settings()["server"]["port"])
    ok = host.ensure(port)
    if ok:
        opener(dashboard_url(port))
    return ok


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
        self.thread = threading.Thread(target=target, name="sentient-overnight", daemon=True)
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


# ---------------------------------------------------------------- the app

def main() -> None:
    try:
        import objc  # type: ignore
        from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory, NSImage,  # type: ignore
                            NSMenu, NSMenuItem, NSStatusBar, NSVariableStatusItemLength)
        from Foundation import NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer  # type: ignore
    except ImportError as e:
        raise SystemExit(f"The menu bar app needs pyobjc (AppKit): {e}")

    server = ServerHost()
    overnight = OvernightRunner()
    doubletap = DoubleTapHost()

    class Controller(NSObject):  # type: ignore[misc, valid-type]
        def init(self):  # noqa: D401 — pyobjc initialiser
            self = objc.super(Controller, self).init()
            if self is None:
                return None
            self.status_item = None
            self.items: dict = {}
            self.last: dict = {}
            return self

        # ---- setup
        def applicationDidFinishLaunching_(self, _note) -> None:
            bar = NSStatusBar.systemStatusBar()
            self.status_item = bar.statusItemWithLength_(NSVariableStatusItemLength)
            button = self.status_item.button()
            img = None
            try:
                img = NSImage.imageWithSystemSymbolName_accessibilityDescription_("sun.horizon", "Sentient")
            except Exception:  # noqa: BLE001 — older macOS
                img = None
            if img is not None:
                img.setTemplate_(True)
                button.setImage_(img)
                button.setImagePosition_(2)  # NSImageLeft
            else:
                button.setTitle_("◒")
            menu = NSMenu.alloc().init()
            menu.setAutoenablesItems_(False)
            menu.setDelegate_(self)

            def add(key: str, title: str, action: str | None, shortcut: str = "") -> Any:
                it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, shortcut)
                if action:
                    it.setTarget_(self)
                else:
                    it.setEnabled_(False)
                menu.addItem_(it)
                self.items[key] = it
                return it

            add("summary", "…", None)
            add("note", "", None).setHidden_(True)
            menu.addItem_(NSMenuItem.separatorItem())
            add("open", "Open Sentient", "openDashboard:", "o")
            menu.addItem_(NSMenuItem.separatorItem())
            add("run", "Run overnight now", "runOvernight:")
            add("pause", "Pause overnight", "togglePause:")
            add("doubletap", "Double Tap: off", "toggleDoubleTap:")
            menu.addItem_(NSMenuItem.separatorItem())
            add("quit", "Quit Sentient", "quit:", "q")
            self.status_item.setMenu_(menu)

            if doubletap.enabled():
                doubletap.attach()
            self.refresh_(None)
            timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
                POLL_SECONDS, self, "refresh:", None, True)
            NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)

        # ---- state → menu
        def refresh_(self, _timer) -> None:
            try:
                c = counts()
            except Exception:  # noqa: BLE001
                c = {"cards": 0, "approvals": 0, "running": 0}
            self.last = c
            button = self.status_item.button() if self.status_item else None
            if button is not None:
                button.setTitle_(badge(c) if button.image() is not None else "◒" + badge(c))
                button.setToolTip_("Sentient: " + summary(c))
            self.items["summary"].setTitle_(summary(c))
            note = server.error or overnight.message
            self.items["note"].setTitle_(note or "")
            self.items["note"].setHidden_(not note)
            self.items["run"].setTitle_("Overnight run in progress…" if overnight.running() else "Run overnight now")
            self.items["run"].setEnabled_(not overnight.running())
            self.items["pause"].setState_(1 if pause.is_paused() else 0)
            self.items["pause"].setTitle_("Overnight paused" if pause.is_paused() else "Pause overnight")
            self.items["doubletap"].setTitle_(doubletap.menu_title())
            self.items["doubletap"].setState_(1 if doubletap.enabled() and doubletap.running() else 0)

        def menuNeedsUpdate_(self, _menu) -> None:
            self.refresh_(None)

        # ---- actions
        def openDashboard_(self, _sender) -> None:
            def go() -> None:
                if open_dashboard(server):
                    server.error = None
                db.reset_thread_connection()
            threading.Thread(target=go, name="sentient-open", daemon=True).start()

        def runOvernight_(self, _sender) -> None:
            overnight.start()
            self.refresh_(None)

        def togglePause_(self, _sender) -> None:
            pause.set_paused(not pause.is_paused(), by="menubar")
            try:
                store.log_activity("overnight", "Paused overnight runs" if pause.is_paused()
                                   else "Resumed overnight runs", {"from": "menubar"})
            except Exception:  # noqa: BLE001
                pass
            self.refresh_(None)

        def toggleDoubleTap_(self, _sender) -> None:
            doubletap.set_enabled(not doubletap.enabled())
            self.refresh_(None)

        def quit_(self, _sender) -> None:
            doubletap.detach()
            if server.server is not None:
                server.server.should_exit = True
            NSApplication.sharedApplication().terminate_(None)

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    controller = Controller.alloc().init()
    app.setDelegate_(controller)
    print(f"Sentient is in your menu bar. Dashboard: {dashboard_url()}")
    try:
        from PyObjCTools import AppHelper  # type: ignore
        AppHelper.runEventLoop(installInterrupt=True)
    except ImportError:
        app.run()


if __name__ == "__main__":
    main()
