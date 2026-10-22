"""Take Over in the runner: Esc / stop / human pause state transitions, approvals, the one-at-a-time
lock, restarts, the time limit — with a fake ScreenExecutor and the scripted fake model."""
from __future__ import annotations

import json
import threading
import time

import pytest
from takeover_fakes import FakeScreen, click, script

from jarvis import store
from jarvis.agent import runner, workflows
from jarvis.agent.executor import FocusChanged
from jarvis.agent.screen import ESC_KEYCODE, KEY_DOWN, MOUSE_MOVED


@pytest.fixture
def fake_screen(monkeypatch):
    holder = {}

    def make(task):
        ex = holder.get("next") or FakeScreen()
        holder["ex"] = ex
        holder["next"] = None
        return ex
    monkeypatch.setattr(runner, "_make_executor", make)
    yield holder
    runner.shutdown(timeout=3)


def _new(goal="In Calculator, compute 12 × 7", **params) -> int:
    return workflows.create_workflow_task("takeover", {"goal": goal, **params})


def _wait_final(tid, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        t = store.get_task(tid)
        if t["status"] in runner.FINAL and tid not in runner.running():
            return t
        time.sleep(0.02)
    return store.get_task(tid)


def _types(tid):
    return [(s.get("action") or {}).get("type") for s in store.get_task(tid)["steps"]]


def test_takeover_runs_to_done(fake_llm, fake_screen):
    script(fake_llm, [click(1, "Clicking 1"), click(2, "Clicking 2"), click(3), {"thought": "Typing nothing",
           "action": {"type": "click", "ref": 4}}])
    tid = _new()
    assert runner.run_task(tid) == "done"
    ex = fake_screen["ex"]
    assert [a["ref"] for a in ex.acts] == [1, 2, 3, 4] and ex.started and ex.closed
    assert ex.steps_shown[:2] == ["Clicking 1", "Clicking 2"]          # the pill announces each step
    t = store.get_task(tid)
    assert t["result"] == "84" and t["title"].startswith("Take over: In Calculator")
    assert all(s["action"].get("app") == "Calculator" for s in t["steps"] if s["action"]["type"] == "click")
    sys_prompt = fake_llm.calls[0]["system"]
    assert "Take Over" in sys_prompt and "real Mac" in fake_llm.calls[0]["messages"][0]["content"]
    assert "CURRENT SCREEN" in fake_llm.calls[0]["messages"][0]["content"]


def test_esc_stops_immediately(fake_llm, fake_screen):
    script(fake_llm, [click(1), click(2), click(3)])
    ex = fake_screen["next"] = FakeScreen()

    def on_act(fake, action):
        if action["ref"] == 2:     # the person presses Esc while Jarvis is about to click 2
            fake.control.handle_event(KEY_DOWN, ESC_KEYCODE)
    ex.on_act = on_act
    tid = _new()
    assert runner.run_task(tid) == "cancelled"
    t = _wait_final(tid)
    assert t["status"] == "cancelled" and t["result"] == "Stopped — you pressed Esc"
    assert [a["ref"] for a in ex.acts] == [1]          # nothing after Esc
    assert ex.closed


def test_esc_while_the_model_is_thinking(fake_llm, fake_screen):
    ex = fake_screen["next"] = FakeScreen()

    def thinking():
        ex.control.handle_event(KEY_DOWN, ESC_KEYCODE)
        time.sleep(0.2)            # the status flips before the model even answers
        assert store.get_task(tid)["status"] == "cancelled"
        return click(1)
    script(fake_llm, [thinking])
    tid = _new()
    assert runner.run_task(tid) == "cancelled"
    assert ex.acts == [] and store.get_task(tid)["result"] == "Stopped — you pressed Esc"


def test_human_mouse_pauses_then_resume_continues(fake_llm, fake_screen):
    script(fake_llm, [click(1), click(1), click(2)])
    ex = fake_screen["next"] = FakeScreen()
    moved = {"done": False}

    def on_act(fake, action):
        if not moved["done"]:
            moved["done"] = True
            fake.control.handle_event(MOUSE_MOVED, dx=30, dy=4)
    ex.on_act = on_act
    tid = _new()
    assert runner.run_task(tid) == "awaiting_approval"
    t = store.get_task(tid)
    assert t["pending"]["type"] == "paused" and t["pending"]["reason"] == "You moved the mouse — Jarvis paused"
    assert ex.acts == [] and ex.parks[-1]["type"] == "paused" and ex.control.mode == "parked"
    st = runner.takeover_state()
    assert st["active"] and st["task_id"] == tid and st["waiting"]
    # moving the mouse while paused does nothing
    assert ex.control.handle_event(MOUSE_MOVED, dx=80) is None
    assert runner.approve(tid, True) == "done"          # Resume
    assert ex.resumes and [a["ref"] for a in ex.acts] == [1, 2]
    types = _types(tid)
    assert "paused" in types and "resumed" in types
    # bookkeeping steps don't eat the step budget
    assert runner._model_steps(store.get_task(tid)["steps"]) == len(types) - 2


def test_pause_while_the_model_is_thinking_does_nothing(fake_llm, fake_screen):
    ex = fake_screen["next"] = FakeScreen()

    def thinking():
        ex.control.handle_event(MOUSE_MOVED, dx=50)
        return click(5)
    script(fake_llm, [thinking])
    tid = _new()
    assert runner.run_task(tid) == "awaiting_approval"
    assert store.get_task(tid)["pending"]["type"] == "paused" and ex.acts == []
    runner.cancel(tid)


def test_stop_while_paused(fake_llm, fake_screen):
    ex = fake_screen["next"] = FakeScreen()
    script(fake_llm, [lambda: (ex.control.request_pause("You paused Jarvis"), click(1))[1]])
    tid = _new()
    assert runner.run_task(tid) == "awaiting_approval"
    assert runner.approve(tid, False) == "cancelled"        # Stop on the pill / in Tasks
    t = _wait_final(tid)
    assert t["status"] == "cancelled" and t["result"] == "Stopped by you." and ex.acts == []


def test_stop_takeover_from_the_menu_bar(fake_llm, fake_screen):
    script(fake_llm, [{"thought": "Asking", "action": {"type": "ask_user", "question": "Which app?"}}])
    tid = _new()
    assert runner.run_task(tid) == "awaiting_approval"
    assert runner.stop_takeover() == tid
    t = _wait_final(tid)
    assert t["status"] == "cancelled" and t["result"] == "Stopped by you."
    assert runner.stop_takeover() is None and not runner.takeover_state()["active"]


def test_pause_takeover_request(fake_llm, fake_screen):
    ex = fake_screen["next"] = FakeScreen()
    gate = threading.Event()

    def slow():
        gate.wait(2)
        return click(1)
    script(fake_llm, [slow])
    tid = _new()
    runner.start_task(tid)
    end = time.monotonic() + 2
    while ex.control.mode != "active" and time.monotonic() < end:
        time.sleep(0.01)
    assert runner.pause_takeover() == tid
    gate.set()
    end = time.monotonic() + 3
    while store.get_task(tid)["status"] != "awaiting_approval" and time.monotonic() < end:
        time.sleep(0.02)
    assert store.get_task(tid)["pending"]["reason"] == "You paused Jarvis" and ex.acts == []
    runner.cancel(tid)


def test_consequential_click_waits_for_approval_on_screen(fake_llm, fake_screen):
    script(fake_llm, [click(5, "Clicking Delete")])
    tid = _new()
    assert runner.run_task(tid) == "awaiting_approval"
    ex = fake_screen["ex"]
    t = store.get_task(tid)
    assert t["pending"]["type"] == "action" and "Delete" in t["pending"]["reason"]
    assert t["pending"]["summary"] == "Click “Delete” in Calculator" and t["pending"]["app"] == "Calculator"
    assert ex.parks[-1]["type"] == "action" and ex.acts == []
    assert runner.approve(tid, True) == "done"
    assert ex.acts[0]["ref"] == 5 and ex.acts[0]["approved"] is True and ex.resumes


def test_reject_on_screen(fake_llm, fake_screen):
    script(fake_llm, [click(5)])
    tid = _new()
    assert runner.run_task(tid) == "awaiting_approval"
    assert runner.approve(tid, False, "no") == "rejected"
    assert fake_screen["ex"].acts == []


def test_secure_field_becomes_a_question(fake_llm, fake_screen):
    script(fake_llm, [{"thought": "Typing the password", "action": {"type": "type", "ref": 6, "text": "hunter2"}}])
    tid = _new()
    assert runner.run_task(tid) == "awaiting_approval"
    t = store.get_task(tid)
    assert t["pending"]["type"] == "question" and "doesn't type passwords" in t["pending"]["question"]
    assert "hunter2" not in json.dumps(t["pending"]) and fake_screen["ex"].acts == []
    runner.cancel(tid)


def test_return_needs_approval(fake_llm, fake_screen):
    script(fake_llm, [{"thought": "Pressing Return", "action": {"type": "press", "key": "Return"}}])
    tid = _new()
    assert runner.run_task(tid) == "awaiting_approval"
    assert "Return" in store.get_task(tid)["pending"]["reason"] or "Enter" in store.get_task(tid)["pending"]["reason"]
    runner.cancel(tid)


@pytest.mark.parametrize("app,bundle,title,every", [
    ("Terminal", "com.apple.Terminal", "zsh", True),            # can run code: every action
    ("System Settings", "com.apple.systempreferences", "General", False),   # first action only
    ("Jarvis", "local.jarvis", "", True),
    ("1Password", "com.1password.1password", "Vault", True),
    ("System Settings", "com.apple.systempreferences", "Privacy & Security", True),
])
def test_sensitive_apps_in_takeover(fake_llm, fake_screen, app, bundle, title, every):
    fake_screen["next"] = FakeScreen(app=app, bundle_id=bundle, title=title)
    script(fake_llm, [click(1), click(2)])
    tid = _new()
    assert runner.run_task(tid) == "awaiting_approval"
    assert store.get_task(tid)["pending"]["type"] == "action"
    st = runner.approve(tid, True)
    if every:     # the second action asks again
        assert st == "awaiting_approval" and store.get_task(tid)["pending"]["action"]["ref"] == 2
        runner.cancel(tid)
    else:         # one approval per app
        assert st == "done"


def test_focus_change_reobserves_without_counting_errors(fake_llm, fake_screen):
    ex = fake_screen["next"] = FakeScreen()
    ex.raise_once = FocusChanged("Not done: Messages came to the front. Jarvis looks at the screen again before acting.")
    script(fake_llm, [click(1), click(1)])
    tid = _new()
    assert runner.run_task(tid) == "done"
    t = store.get_task(tid)
    assert "Messages came to the front" in t["steps"][0]["observation"]
    assert [a["ref"] for a in ex.acts] == [1]


def test_only_one_takeover_at_a_time(fake_llm, fake_screen):
    script(fake_llm, [{"thought": "Asking", "action": {"type": "ask_user", "question": "Which one?"}}])
    first = _new()
    assert runner.run_task(first) == "awaiting_approval"
    assert runner.active_takeover() == first
    second = _new("Open Safari")
    with pytest.raises(runner.TakeoverBusy, match=f"#{first}"):
        runner.start_task(second)
    assert store.get_task(second)["status"] == "queued"
    runner.cancel(first)
    _wait_final(first)
    assert runner.active_takeover() is None


def test_takeover_is_not_replayed_after_a_restart(fake_llm, fake_screen):
    tid = _new()
    store.update_task(tid, status="awaiting_approval", pending={"type": "action", "action": {"type": "click", "ref": 5}})
    assert runner.approve(tid, True) == "failed"
    assert "Interrupted" in store.get_task(tid)["result"]
    t2 = _new()
    store.update_task(t2, status="running")
    other = workflows.create_workflow_task("custom", {"goal": "x"})
    store.update_task(other, status="running")
    assert runner.fail_interrupted_takeovers() == 1
    assert store.get_task(t2)["status"] == "failed" and store.get_task(other)["status"] == "running"
    t3 = _new()
    store.update_task(t3, status="awaiting_approval", pending={"type": "paused"})
    assert runner.approve(t3, False) == "cancelled"


def test_time_limit(fake_llm, fake_screen, monkeypatch):
    monkeypatch.setattr(runner, "_takeover_minutes", lambda: 0.0)
    script(fake_llm, [click(1)])
    tid = _new()
    assert runner.run_task(tid) == "failed"
    assert "Take Over limit" in store.get_task(tid)["result"] and fake_screen["ex"].acts == []


def test_keyboard_param_and_app_param_reach_the_executor(monkeypatch):
    tid = _new(app="Calculator", allow_keyboard=False)
    ex = runner._make_executor(store.get_task(tid))
    assert ex.kind == "screen" and ex.only_app == "Calculator" and ex.allow_keyboard is False
    assert runner._make_executor(store.get_task(_new())).allow_keyboard is True
