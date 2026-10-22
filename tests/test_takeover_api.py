"""Take Over endpoints: start / stop / pause / resume, the one-at-a-time lock, status, guards."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from takeover_fakes import FakeScreen, click, script

from jarvis import db, store
from jarvis.agent import runner, screen
from jarvis.server import app as appmod

H = {"X-Jarvis": "1"}


@pytest.fixture
def client(monkeypatch):
    from jarvis import connectors, models
    monkeypatch.setattr(models, "available", lambda role: (True, f"test:{role}"))
    monkeypatch.setattr(connectors, "permissions", lambda: [])
    db.get()
    with TestClient(appmod.create_app(8777), base_url="http://127.0.0.1:8777") as c:
        yield c
    runner.shutdown(timeout=3)


@pytest.fixture
def engine(monkeypatch):
    """Pretend we're inside the engine (AppKit loop running) and use the fake executor."""
    holder = {}
    monkeypatch.setattr(screen, "host_ready", lambda: (True, ""))

    def make(task):
        holder["ex"] = holder.pop("next", None) or FakeScreen()
        return holder["ex"]
    monkeypatch.setattr(runner, "_make_executor", make)
    return holder


def _wait(tid, pred, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        t = store.get_task(tid)
        if pred(t):
            return t
        time.sleep(0.02)
    return store.get_task(tid)


ASK = {"thought": "Asking", "action": {"type": "ask_user", "question": "Which one?"}}


def test_takeover_needs_x_jarvis_and_a_goal(client):
    assert client.post("/api/takeover", json={"goal": "x"}).status_code == 403
    for body in ({}, {"goal": ""}, {"goal": "   "}, {"goal": 5}, {"goal": "x" * 1001},
                 {"goal": "ok", "allow_keyboard": "no"}, {"goal": "ok", "app": 7}):
        r = client.post("/api/takeover", json=body, headers=H)
        assert r.status_code == 400, body


def test_takeover_outside_the_engine_is_503(client):
    r = client.post("/api/takeover", json={"goal": "In Calculator, compute 12 × 7"}, headers=H)
    assert r.status_code == 503 and "Jarvis" in r.json()["error"]
    assert store.tasks() == []          # nothing was created


def test_status_has_takeover_block(client):
    s = client.get("/api/status?full=false").json()
    assert s["takeover"]["active"] is False and s["takeover"]["task_id"] is None
    assert client.get("/api/takeover").json()["active"] is False


def test_start_lock_stop(client, engine, fake_llm):
    script(fake_llm, [ASK])
    r = client.post("/api/takeover", json={"goal": "In Calculator, compute 12 × 7", "app": "Calculator",
                                           "allow_keyboard": False}, headers=H)
    assert r.status_code == 201, r.text
    t = r.json()
    assert t["kind"] == "takeover" and t["params"] == {"goal": "In Calculator, compute 12 × 7", "app": "Calculator",
                                                       "allow_keyboard": False}
    tid = t["id"]
    _wait(tid, lambda x: x["status"] == "awaiting_approval")
    s = client.get("/api/status?full=false").json()["takeover"]
    assert s["active"] and s["task_id"] == tid and s["waiting"]
    # one at a time — through both entry points
    r2 = client.post("/api/takeover", json={"goal": "Open Safari"}, headers=H)
    assert r2.status_code == 409 and f"#{tid}" in r2.json()["error"]
    r3 = client.post("/api/tasks", json={"kind": "takeover", "params": {"goal": "Open Safari"}}, headers=H)
    assert r3.status_code == 409
    assert len(store.tasks()) == 1
    r = client.post("/api/takeover/stop", headers=H)
    assert r.status_code == 200 and r.json()["id"] == tid
    t = _wait(tid, lambda x: x["status"] == "cancelled" and tid not in runner.running())
    assert t["status"] == "cancelled" and t["result"] == "Stopped by you."
    assert client.post("/api/takeover/stop", headers=H).status_code == 409
    assert client.post("/api/takeover/pause", headers=H).status_code == 409


def test_pause_and_resume_endpoints(client, engine, fake_llm):
    ex = engine["next"] = FakeScreen()
    moved = {"n": 0}

    def on_act(fake, action):
        moved["n"] += 1
        if moved["n"] == 1:
            fake.control.handle_event(screen.MOUSE_MOVED, dx=40)
    ex.on_act = on_act
    script(fake_llm, [click(1), click(2)])
    tid = client.post("/api/takeover", json={"goal": "compute"}, headers=H).json()["id"]
    t = _wait(tid, lambda x: x["status"] == "awaiting_approval")
    assert t["pending"]["type"] == "paused"
    s = client.get("/api/status?full=false").json()["takeover"]
    assert s["active"] and s["task_id"] == tid
    r = client.post(f"/api/tasks/{tid}/resume", headers=H)
    assert r.status_code == 200
    t = _wait(tid, lambda x: x["status"] == "done")
    assert t["status"] == "done" and [a["ref"] for a in ex.acts] == [2]
    assert client.post(f"/api/tasks/{tid}/resume", headers=H).status_code == 409


def test_resume_only_for_paused_tasks(client, engine, fake_llm):
    script(fake_llm, [ASK])
    tid = client.post("/api/takeover", json={"goal": "compute"}, headers=H).json()["id"]
    _wait(tid, lambda x: x["status"] == "awaiting_approval")
    assert client.post(f"/api/tasks/{tid}/resume", headers=H).status_code == 409      # a question, not a pause
    assert client.post("/api/tasks/999/resume", headers=H).status_code == 404
    client.post(f"/api/tasks/{tid}/cancel", headers=H)


def test_pause_endpoint(client, engine, fake_llm):
    import threading
    gate = threading.Event()
    ex = engine["next"] = FakeScreen()

    def slow():
        gate.wait(2)
        return click(1)
    script(fake_llm, [slow])
    tid = client.post("/api/takeover", json={"goal": "compute"}, headers=H).json()["id"]
    end = time.monotonic() + 2
    while ex.control.mode != "active" and time.monotonic() < end:
        time.sleep(0.01)
    r = client.post("/api/takeover/pause", headers=H)
    assert r.status_code == 200 and r.json()["task_id"] == tid
    gate.set()
    t = _wait(tid, lambda x: x["status"] == "awaiting_approval")
    assert t["pending"]["type"] == "paused" and ex.acts == []
    client.post("/api/takeover/stop", headers=H)


def test_workflows_lists_takeover(client):
    wf = {w["kind"]: w for w in client.get("/api/workflows").json()["workflows"]}
    assert wf["takeover"]["params"] == ["goal"]
