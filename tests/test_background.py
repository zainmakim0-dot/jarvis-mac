"""Background tasks: the router, the "task" kind, screen consent, concurrency caps, background desktop, API."""
from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from jarvis import db, store
from jarvis.agent import bgchrome, router, runner, workflows
from jarvis.agent.executor import Executor, NeedsForeground

H = {"X-Jarvis": "1"}


# ------------------------------------------------------------- router rules

@pytest.mark.parametrize("goal,mode,app", [
    ("add milk to my Reminders", "app", "Reminders"),
    ("remind me to call mom at 5", "app", "Reminders"),
    ("In Notes, make a note called Groceries", "app", "Notes"),
    ("make a note in notes about the meeting", "app", "Notes"),
    ("type hello into the TextEdit document", "app", "TextEdit"),
    ("open Finder and make a folder called Taxes", "app", "Finder"),
    ("add an event tomorrow at 3pm called Dentist", "app", "Calendar"),
    ("put lunch with Sam on my calendar for Friday", "app", "Calendar"),
    ("send an iMessage to Ann saying I am late", "app", "Messages"),
    ("create a spreadsheet in Numbers with my budget", "app", "Numbers"),
    ("change my wallpaper in System Settings", "app", "System Settings"),
    ("fill in the form at https://example.com/signup", "web", None),
    ("go to amazon.com and add AA batteries to my cart", "web", None),
    ("cancel my Netflix subscription", "web", None),
    ("book a hotel in Lisbon for next weekend", "web", None),
    ("update my LinkedIn headline", "web", None),
    ("in Chrome search for pasta recipes", "web", None),
    ("check the weather online", "web", None),
    ("summarise this page", "screen", None),
    ("fill this form with my details", "screen", None),
    ("In Safari, buy the thing on this tab", "screen", "Safari"),
    ("post a message in Slack saying hi", "screen", "Slack"),
])
def test_router_rules(goal, mode, app):
    r = router.rules(goal)
    assert r is not None and r["mode"] == mode, (goal, r)
    if app:
        assert r["app"] == app
    assert r["by"] == "rules"


def test_router_urls_and_explicit_params():
    assert router.rules("go to amazon.com now")["url"] == "https://amazon.com"
    assert router.rules("open report.pdf in Preview")["mode"] == "app"
    assert router.rules("anything", url="https://x.test")["mode"] == "web"
    assert router.rules("write hi", app="TextEdit") == {"mode": "app", "app": "TextEdit", "url": None,
                                                         "reason": "You named TextEdit", "by": "rules"}
    assert router.rules("do it", app="Slack")["mode"] == "screen"
    assert router.rules("buy a lamp", app="Safari")["mode"] == "web"
    assert router.rules("what's on this page", app="Safari")["mode"] == "screen"


def test_router_llm_fallback(fake_llm):
    goal = "email John the report"
    assert router.rules(goal) is None
    fake_llm.reply = lambda m, role, system, json: '{"mode": "app", "app": "mail", "url": null, "reason": "Mail app"}'
    r = router.route(goal)
    assert r == {"mode": "app", "app": "Mail", "url": None, "reason": "Mail app", "by": "llm"}
    assert fake_llm.calls[-1]["role"] == "fast" and fake_llm.calls[-1]["json"] is True
    fake_llm.reply = lambda m, role, system, json: '{"mode": "app", "app": "Google Chrome"}'
    assert router.route(goal)["mode"] == "web"
    fake_llm.reply = lambda m, role, system, json: '{"mode": "teleport"}'
    assert router.route(goal) == {"mode": "web", "app": None, "url": None,
                                  "reason": "Jarvis will try this in its own browser", "by": "default"}
    fake_llm.reply = lambda m, role, system, json: "not json"
    assert router.route(goal)["by"] == "default"


# ------------------------------------------------------------- the "task" kind

def test_task_kind_routes_and_titles(fake_llm):
    tid = workflows.create_workflow_task("task", {"goal": "add milk to my Reminders"})
    t = store.get_task(tid)
    assert t["params"]["mode"] == "app" and t["params"]["app"] == "Reminders" and t["status"] == "queued"
    assert runner._executor_kind(t) == "desktop" and t["title"].startswith("Reminders:")
    tid = workflows.create_workflow_task("task", {"goal": "sign up at example.org"})
    t = store.get_task(tid)
    assert runner._executor_kind(t) == "web" and workflows.start_url_for("task", t["params"]) == "https://example.org"
    with pytest.raises(ValueError):
        workflows.create_workflow_task("task", {"goal": "  "})


def test_screen_task_waits_for_consent_and_no_starts_nothing(fake_llm):
    tid = workflows.create_workflow_task("task", {"goal": "summarise this page"})
    t = store.get_task(tid)
    assert t["status"] == "awaiting_approval" and t["pending"]["type"] == "use_screen"
    assert t["pending"]["question"] == workflows.USE_SCREEN_QUESTION and runner._executor_kind(t) == "screen"
    runner.start_task(tid)                       # never starts by itself
    assert store.get_task(tid)["status"] == "awaiting_approval" and runner.running() == []
    assert runner.fail_interrupted_takeovers() == 0
    assert runner.approve(tid, False) == "rejected"
    assert "kept your screen" in store.get_task(tid)["result"]


def test_screen_consent_yes_starts_a_takeover(fake_llm, monkeypatch):
    from takeover_fakes import FakeScreen, script
    from jarvis.agent import screen
    monkeypatch.setattr(screen, "host_ready", lambda: (True, ""))
    made = []
    monkeypatch.setattr(runner, "_make_executor", lambda task: made.append(FakeScreen()) or made[-1])
    script(fake_llm, [])
    tid = workflows.create_workflow_task("task", {"goal": "summarise this page"})
    runner.approve(tid, True)
    end = time.monotonic() + 4
    while time.monotonic() < end and store.get_task(tid)["status"] not in runner.FINAL:
        time.sleep(0.02)
    assert store.get_task(tid)["status"] == "done" and made and made[0].started


# ------------------------------------------------------------- concurrency

class _SlowWeb(Executor):
    kind = "web"
    gate = threading.Event()

    def start(self, start_url=None):
        pass

    def observe(self):
        _SlowWeb.gate.wait(5)
        return "PAGE", {}

    def act(self, action, element, approved=False):
        return "ok"


def test_background_caps_queue_and_drain(fake_llm, monkeypatch):
    _SlowWeb.gate = threading.Event()
    monkeypatch.setattr(runner, "_make_executor", lambda task: _SlowWeb())
    fake_llm.reply = lambda m, role, system, js: json.dumps({"thought": "ok", "action": {"type": "done", "summary": "x"}})
    ids = [workflows.create_workflow_task("custom", {"goal": f"g{i}"}) for i in range(3)]
    for i in ids:
        runner.start_task(i)
    st = runner.background_state()
    assert st["working"] == 2 and st["queued"] == 1 and st["web"] == 2
    assert store.get_task(ids[2])["status"] == "queued" and "Waiting" in store.get_task(ids[2])["result"]
    _SlowWeb.gate.set()
    end = time.monotonic() + 6
    while time.monotonic() < end and any(store.get_task(i)["status"] != "done" for i in ids):
        time.sleep(0.05)
    assert [store.get_task(i)["status"] for i in ids] == ["done"] * 3
    assert runner.background_state()["active"] == 0


def test_background_executors_have_no_human_override():
    from jarvis.agent.desktop import DesktopExecutor
    from jarvis.agent.web import WebExecutor
    assert getattr(DesktopExecutor(app="TextEdit", background=True), "control", None) is None
    assert getattr(WebExecutor(headless=True), "control", None) is None


# ------------------------------------------------------------- background web pieces

def test_offscreen_and_onscreen_bounds():
    screens = [(0, 0, 1470, 956), (-1920, -200, 1920, 1080)]
    off = bgchrome.offscreen_bounds(screens, 1280, 960)
    assert off["left"] + off["width"] <= -1920 + bgchrome.PEEK          # left of every display
    on = bgchrome.onscreen_bounds(screens, 1280, 960)
    assert 0 <= on["left"] and on["left"] + on["width"] <= 1470


def test_chrome_args_keep_rendering_and_guard():
    a = bgchrome.chrome_args("/p", 1234)
    for f in ("--no-startup-window", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
              "--disable-background-timer-throttling", "--proxy-server=socks5://127.0.0.1:1234",
              "--proxy-bypass-list=<-loopback>", "--use-mock-keychain", "--user-data-dir=/p"):
        assert f in a
    assert "--headless=new" not in a and "--headless=new" in bgchrome.chrome_args("/p", 1, headless=True)


def test_focus_keeper_gives_the_focus_back():
    front = {"pid": 10}
    activated = []
    k = bgchrome.FocusKeeper(front=lambda: front["pid"], activate_=lambda p: activated.append(p) or True)
    assert k.user_pid == 10
    assert k.restore(99) is False and activated == []          # browser isn't in front: nothing to do
    front["pid"] = 99                                          # Chrome took the focus
    assert k.restore(99) is True and activated == [10]
    k.note(exclude=99)
    assert k.user_pid == 10                                    # the browser is never "your" app


def test_launch_uses_open_g_and_reads_the_port(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bgchrome, "kill_profile", lambda *a, **k: None)
    monkeypatch.setattr(bgchrome, "profile_pids", lambda *a, **k: [4321])

    def spawn(app, args):
        calls.append((app, args))
        (tmp_path / "DevToolsActivePort").write_text("5555\n/devtools/browser/abc\n")
    c = bgchrome.launch("/Applications/Google Chrome.app", tmp_path, 9000, spawn_=spawn)
    assert (c.port, c.pid, c.endpoint) == (5555, 4321, "http://127.0.0.1:5555")
    assert "--no-startup-window" in calls[0][1]


def test_proxy_refuses_the_browser_control_port():
    from jarvis.agent.netproxy import decide
    assert decide("127.0.0.1", 5555, {"127.0.0.1"}, {5555}) == (None, "the browser's own control port")
    assert decide("127.0.0.1", 8080, {"127.0.0.1"}, {5555})[0] is not None


def test_signin_question_becomes_a_signin_pause(fake_llm, monkeypatch):
    class BgWeb(Executor):
        kind = "web"
        background = True
        shown = []

        def start(self, start_url=None):
            pass

        def observe(self):
            return "URL: https://shop.test/login\nTITLE: Log in\nELEMENTS (0):", {}

        def current_url(self):
            return "https://shop.test/login"

        def show_window(self, activate=True):
            BgWeb.shown.append(activate)
            return True

        def hide_window(self):
            return True
    monkeypatch.setattr(runner, "_make_executor", lambda task: BgWeb())
    replies = [{"thought": "need login", "action": {"type": "ask_user", "question": "What is your password?"}}]
    fake_llm.reply = lambda m, role, system, js: json.dumps(replies.pop(0) if replies else
                                                            {"thought": "ok", "action": {"type": "done", "summary": "ok"}})
    tid = workflows.create_workflow_task("task", {"goal": "buy socks", "url": "https://shop.test"})
    assert runner.run_task(tid) == "awaiting_approval"
    p = store.get_task(tid)["pending"]
    assert p["type"] == "signin" and p["question"] == "Sign in to shop.test in Jarvis's browser, then press Resume"
    assert BgWeb.shown == [False]                               # on-screen, but never takes the focus
    assert runner.approve(tid, True) == "done"


# ------------------------------------------------------------- background desktop

class _AX:
    def __init__(self, keep):
        self.value, self.keep = "", keep

    def AXUIElementSetAttributeValue(self, el, attr, value):  # noqa: N802
        if attr == "AXValue" and self.keep:
            self.value = value
        return 0

    def AXUIElementCopyAttributeValue(self, el, attr, _):  # noqa: N802
        return (0, {"AXValue": self.value, "AXRole": "AXTextArea"}.get(attr))


def _bg_desktop(monkeypatch, keep):
    from jarvis.agent import desktop
    fake = _AX(keep)
    monkeypatch.setattr(desktop, "_ax", lambda: fake)
    ex = desktop.DesktopExecutor(app="TextEdit", background=True)
    ex.pid, ex.app_name = 4242, "TextEdit"
    ex._els = {1: object()}
    ex._elements = {1: {"ref": 1, "role": "textarea", "ax_role": "AXTextArea", "name": "Body"}}
    monkeypatch.setattr(ex, "_post_key", lambda *a, **k: None)
    monkeypatch.setattr(ex, "_type_text", lambda t: None)
    return ex, fake


def test_background_desktop_types_without_activating(monkeypatch):
    from jarvis.agent import desktop
    acts = []
    monkeypatch.setattr(desktop, "activate_pid", lambda p: acts.append(p))
    ex, fake = _bg_desktop(monkeypatch, keep=True)
    ex.act({"type": "type", "ref": 1, "text": "hello from Jarvis"}, ex._elements[1])
    assert fake.value == "hello from Jarvis" and acts == []


def test_background_desktop_ignored_input_asks_then_fronts_briefly(monkeypatch):
    from jarvis.agent import desktop
    acts, front = [], {"pid": 77}
    monkeypatch.setattr(desktop, "activate_pid", lambda p: acts.append(p) or front.update(pid=p) or True)
    monkeypatch.setattr(desktop, "frontmost_pid", lambda: front["pid"])
    ex, fake = _bg_desktop(monkeypatch, keep=False)
    with pytest.raises(NeedsForeground) as e:
        ex.act({"type": "type", "ref": 1, "text": "hi"}, ex._elements[1])
    assert e.value.app == "TextEdit" and acts == []             # never fronted silently
    ex.act({"type": "type", "ref": 1, "text": "hi", "foreground": True}, ex._elements[1], approved=True)
    assert acts == [4242, 77]                                   # in front for the step, then your app back


def test_background_desktop_opens_apps_with_open_g(monkeypatch):
    from jarvis.agent import desktop
    cmds = []
    monkeypatch.setattr(desktop.subprocess, "run", lambda cmd, **k: cmds.append(cmd) or
                        type("R", (), {"returncode": 1, "stderr": "nope"})())
    ex = desktop.DesktopExecutor(app="TextEdit", background=True)
    monkeypatch.setattr(ex, "_running_app", lambda name: None)
    with pytest.raises(desktop.ActionError):
        ex._attach("TextEdit", launch=True)
    assert cmds[0][:3] == ["open", "-g", "-a"]


def test_background_cursor_only_over_a_visible_target(monkeypatch):
    from jarvis.agent import desktop
    glides = []

    class Ov:
        pos = None

        def glide(self, *a):
            glides.append(a)

        def hide(self):
            glides.append("hide")
    ex = desktop.DesktopExecutor(app="TextEdit", background=True)
    ex.pid, ex.overlay = 1, Ov()
    monkeypatch.setattr(desktop, "visible_at", lambda x, y, pid: False)
    ex._show_cursor({"frame": [0, 0, 10, 10]}, "x")
    assert glides == ["hide"]
    monkeypatch.setattr(desktop, "visible_at", lambda x, y, pid: True)
    ex._show_cursor({"frame": [0, 0, 10, 10]}, "x")
    assert len(glides) == 2 and glides[1] != "hide"


def test_runner_turns_needs_foreground_into_an_approval(fake_llm, monkeypatch):
    class Desk(Executor):
        kind = "desktop"
        acts = []

        def start(self, start_url=None):
            pass

        def observe(self):
            return "APP: TextEdit\nELEMENTS (1):\n[1] textarea \"Body\"", {1: {"ref": 1, "role": "textarea", "name": "Body"}}

        def act(self, action, element, approved=False):
            Desk.acts.append((dict(action), approved))
            if not approved:
                raise NeedsForeground("TextEdit")
            return "Typed."
    monkeypatch.setattr(runner, "_make_executor", lambda task: Desk())
    replies = [{"thought": "type", "action": {"type": "type", "ref": 1, "text": "hello", "foreground": True}}]
    fake_llm.reply = lambda m, role, system, js: json.dumps(replies.pop(0) if replies else
                                                            {"thought": "ok", "action": {"type": "done", "summary": "ok"}})
    tid = workflows.create_workflow_task("task", {"goal": "type hello", "app": "TextEdit"})
    assert runner.run_task(tid) == "awaiting_approval"
    p = store.get_task(tid)["pending"]
    assert "needs TextEdit in front" in p["reason"]
    assert Desk.acts[0][0].get("foreground") is None            # the model can't ask for the front itself
    assert runner.approve(tid, True) == "done"
    assert Desk.acts[-1] == ({"type": "type", "ref": 1, "text": "hello", "foreground": True}, True)


# ------------------------------------------------------------- API + CLI

@pytest.fixture
def client(monkeypatch):
    from jarvis import connectors, models
    monkeypatch.setattr(models, "available", lambda role: (True, f"test:{role}"))
    monkeypatch.setattr(connectors, "permissions", lambda: [])
    db.get()
    from jarvis.server import app as appmod
    with TestClient(appmod.create_app(8777), base_url="http://127.0.0.1:8777") as c:
        yield c
    runner.shutdown(timeout=3)


def test_api_task_screen_watch_status(client, fake_llm):
    r = client.post("/api/tasks", json={"kind": "task", "params": {"goal": "summarise this page"}}, headers=H)
    assert r.status_code == 201, r.text
    t = r.json()
    assert t["params"]["mode"] == "screen" and t["status"] == "awaiting_approval"
    assert t["pending"]["type"] == "use_screen"
    assert client.post(f"/api/tasks/{t['id']}/watch", json={}, headers=H).status_code == 409
    assert client.post(f"/api/tasks/{t['id']}/watch", json={"show": "yes"}, headers=H).status_code == 400
    r = client.post(f"/api/tasks/{t['id']}/approve", json={"approved": False}, headers=H)
    assert r.json()["status"] == "rejected"
    s = client.get("/api/status?full=false").json()
    assert s["background"]["active"] == 0 and "queued" in s["background"]
    assert client.post("/api/tasks", json={"kind": "task", "params": {}}, headers=H).status_code == 400


def test_api_watch_uses_the_live_browser(client, monkeypatch):
    class Ex:
        browser_pid = 999

        def show_window(self, activate=True):
            return True

        def hide_window(self):
            return True
    tid = workflows.create_workflow_task("custom", {"goal": "x"})
    sess = runner._Session(tid)
    sess.executor, sess.kind = Ex(), "web"
    runner._registry[tid] = sess
    try:
        r = client.post(f"/api/tasks/{tid}/watch", json={"show": True}, headers=H)
        assert r.status_code == 200 and r.json() == {"task_id": tid, "shown": True, "pid": 999}
        assert client.post(f"/api/tasks/{tid}/watch", json={"show": False}, headers=H).json()["shown"] is False
    finally:
        runner._registry.pop(tid, None)


def test_cli_task_goal_posts_to_the_engine(monkeypatch, capsys):
    from jarvis import cli
    sent = []

    def api(method, path, body=None, timeout=15):
        sent.append((method, path, body))
        return 201, {"id": 7, "title": "Reminders: add milk", "status": "queued",
                     "params": {"mode": "app", "app": "Reminders", "route": {"reason": "You named Reminders"}}}
    monkeypatch.setattr(cli, "_api", api)
    cli.main(["task", "add", "milk", "to", "Reminders", "--no-wait"])
    assert sent == [("POST", "/api/tasks", {"kind": "task", "params": {"goal": "add milk to Reminders"}})]
    assert "in Reminders, in the background" in capsys.readouterr().out


def test_goal_urls_are_not_trusted_start_hosts(fake_llm):
    from jarvis import store
    from jarvis.agent import runner, workflows
    tid = workflows.create_workflow_task("task", {"goal": "open http://192.168.1.1/admin and change the wifi name"})
    t = store.get_task(tid)
    assert t["params"].get("url_from_goal") is True
    ex = runner._make_executor(t)
    assert ex.trust_start_host is False and ex.allowed_hosts == set()


def test_control_port_refused_by_resolved_address(monkeypatch):
    from jarvis.agent import netguard, netproxy
    monkeypatch.setattr(netguard, "_resolve", lambda h: ["127.0.0.1"])
    addrs, why = netproxy.decide("sneaky.example.com", 9222, {"sneaky.example.com"}, deny_loopback_ports={9222})
    assert addrs is None and "control port" in why
