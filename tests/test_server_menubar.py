"""Menu bar helpers (the AppKit part only runs in `sentient menubar`)."""
from __future__ import annotations

import socket
import sys
import time
import types

from sentient import config, db, store
from sentient.server import menubar, pause


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_counts_badge_and_summary():
    db.get()
    assert menubar.counts() == {"cards": 0, "approvals": 0, "running": 0}
    assert menubar.badge({"cards": 0, "approvals": 0}) == ""
    assert menubar.summary({"cards": 0, "approvals": 0, "running": 0}) == "Nothing needs you right now"
    store.upsert_card("subscription", "a", "A")
    store.upsert_card("travel", "b", "B")
    store.create_task("fill_form", "F", {}, status="awaiting_approval")
    store.create_task("custom", "C", {}, status="running")
    c = menubar.counts()
    assert c == {"cards": 2, "approvals": 1, "running": 1}
    assert menubar.badge(c) == " 3"
    assert menubar.summary(c) == "1 step waiting for approval, 2 Sidekick cards, 1 task running"


def test_pause_flag_file():
    assert pause.is_paused() is False and pause.paused_info() is None
    pause.set_paused(True, by="menubar")
    assert (config.home() / "paused").exists() and pause.paused_info()["by"] == "menubar"
    pause.set_paused(False)
    assert not pause.is_paused()
    pause.set_paused(False)  # idempotent


def test_dashboard_url_and_port_check():
    assert menubar.dashboard_url() == "http://127.0.0.1:8777/"
    assert menubar.dashboard_url(9000) == "http://127.0.0.1:9000/"
    port = _free_port()
    assert menubar.port_listening(port) is False


def test_server_host_starts_the_dashboard_in_process():
    db.get()
    port = _free_port()
    host = menubar.ServerHost()
    try:
        assert host.ensure(port) is True
        import httpx
        r = httpx.get(f"http://127.0.0.1:{port}/api/cards", timeout=5)
        assert r.status_code == 200 and r.json()["cards"] == []
        t = host.thread
        assert host.ensure(port) is True and host.thread is t  # already listening: no second server
    finally:
        if host.server is not None:
            host.server.should_exit = True
            host.thread.join(5)


def test_open_dashboard_uses_opener(monkeypatch):
    opened = []

    class Host:
        def ensure(self, port):
            return True
    config.save_settings({"server": {"port": 8999}})
    assert menubar.open_dashboard(Host(), opener=opened.append) is True
    assert opened == ["http://127.0.0.1:8999/"]


def test_overnight_runner(monkeypatch):
    db.get()
    mod = types.ModuleType("sentient.overnight.pipeline")
    mod.run_overnight = lambda force=False, **kw: {"status": "ok", "force": force}
    monkeypatch.setitem(sys.modules, "sentient.overnight.pipeline", mod)
    r = menubar.OvernightRunner()
    assert r.start() == "Running overnight now…"
    r.thread.join(5)
    assert r.message == "Last run: ok" and not r.running()


def test_overnight_runner_without_pipeline(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentient.overnight.pipeline", None)
    r = menubar.OvernightRunner()
    assert "isn't installed" in r.start() and r.thread is None


def test_doubletap_host_attach_toggle_and_errors(monkeypatch):
    class Handle:
        error = None
        handle = object()
        stopped = False

        def stop(self):
            Handle.stopped = True
    mod = types.ModuleType("sentient.doubletap.app")
    mod.attach = lambda: Handle()
    monkeypatch.setitem(sys.modules, "sentient.doubletap.app", mod)
    dt = menubar.DoubleTapHost()
    assert dt.enabled() is True and dt.attach() is True and dt.running()
    assert dt.menu_title() == "Double Tap: on"
    dt.set_enabled(False)
    assert Handle.stopped and config.load_settings()["doubletap"]["enabled"] is False
    assert dt.menu_title() == "Double Tap: off" and not dt.running()

    class Broken:
        error = "Accessibility permission is missing"
        handle = None
    mod.attach = lambda: Broken()
    dt2 = menubar.DoubleTapHost()
    assert dt2.set_enabled(True) is False
    assert dt2.menu_title() == "Double Tap unavailable: Accessibility permission is missing"


def test_doubletap_host_when_module_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentient.doubletap.app", None)
    dt = menubar.DoubleTapHost()
    assert dt.attach() is False
    assert dt.menu_title().startswith("Double Tap unavailable: not installed")


def test_doubletap_host_when_attach_raises(monkeypatch):
    mod = types.ModuleType("sentient.doubletap.app")

    def attach():
        raise RuntimeError("no event tap")
    mod.attach = attach
    monkeypatch.setitem(sys.modules, "sentient.doubletap.app", mod)
    dt = menubar.DoubleTapHost()
    assert dt.attach() is False and dt.menu_title() == "Double Tap unavailable: no event tap"


def test_module_imports_without_appkit_side_effects():
    # main() is the only place AppKit is touched; importing must be cheap and safe.
    assert callable(menubar.main)
    assert "AppKit" not in menubar.__dict__
    time.sleep(0)
