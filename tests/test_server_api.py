"""Dashboard API: guards, every endpoint's happy path, validation and 503 degradation."""
from __future__ import annotations

import sys
import time

import pytest
from fastapi.testclient import TestClient

from jarvis import config, db, store
from jarvis.server import app as appmod

H = {"X-Jarvis": "1"}


@pytest.fixture
def client(monkeypatch):
    # Keep /api/status off the network and away from launchctl / TCC checks.
    from jarvis import connectors, models
    monkeypatch.setattr(models, "available", lambda role: (True, f"test:{role}"))
    monkeypatch.setattr(connectors, "permissions", lambda: [
        {"key": "full_disk_access", "name": "Full Disk Access", "ok": True, "detail": "", "settings_url": "x-apple.systempreferences:x"},
        {"key": "accessibility", "name": "Accessibility", "ok": False, "detail": "Not granted", "settings_url": "x-apple.systempreferences:y"},
    ])
    from jarvis.overnight import launchd
    monkeypatch.setattr(launchd, "status", lambda: {"installed": False, "loaded": False})
    db.get()  # create the database up front: two threads creating a brand-new WAL db at once can race
    with TestClient(appmod.create_app(8777), base_url="http://127.0.0.1:8777") as c:
        yield c


def _card(**kw) -> int:
    args = dict(kind="subscription", dedupe_key=f"k{time.time_ns()}", title="Netflix renews Friday", summary="£15.99",
                body_md="**Renews** soon", actions=[
                    {"label": "Cancel for me", "type": "task", "task": {"kind": "cancel_subscription", "params": {"service": "Netflix"}}},
                    {"label": "Keep", "type": "dismiss"},
                    {"label": "Open brief", "type": "open"},
                    {"label": "What do I pay?", "type": "ask", "question": "How much is Netflix?"},
                ], sources=[], due_ts=config.now() + 86400, priority=1)
    args.update(kw)
    return store.upsert_card(**args)


# ---------------------------------------------------------------- guards

def test_bad_host_is_refused(client):
    r = client.get("/api/status", headers={"Host": "evil.example:8777"})
    assert r.status_code == 403 and "Host" in r.json()["error"]


def test_localhost_host_is_allowed(client):
    assert client.get("/api/cards", headers={"Host": "localhost:8777"}).status_code == 200


def test_cross_origin_is_refused(client):
    r = client.get("/api/cards", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_unsafe_methods_need_x_jarvis(client):
    for method, path in [("post", "/api/ask"), ("put", "/api/profile"), ("patch", "/api/settings"),
                         ("delete", "/api/profile/x"), ("post", "/api/draft"), ("put", "/api/voice/notes")]:
        r = getattr(client, method)(path) if method == "delete" else getattr(client, method)(path, json={})
        assert r.status_code == 403, (method, path)
        assert r.json()["error"] == "Missing X-Jarvis header"


def test_security_headers_and_index(client):
    r = client.get("/")
    assert r.status_code == 200 and r.json()["name"] == "Jarvis"   # an API, not a web page
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert client.get("/static/app.js").status_code == 404


def test_unknown_api_is_json_404(client):
    r = client.get("/api/nope")
    assert r.status_code == 404 and "No such endpoint" in r.json()["error"]


def test_body_must_be_json_object(client):
    r = client.post("/api/ask", content=b"not json", headers=H)
    assert r.status_code == 400
    assert client.post("/api/ask", json=[1, 2], headers=H).status_code == 400


# ---------------------------------------------------------------- status, briefing, cards

def test_status(client):
    store.set_profile("name", "Maya Okafor", source="inferred")
    _card()
    tid = store.create_task("fill_form", "Fill", {}, status="awaiting_approval")
    s = client.get("/api/status").json()
    assert s["name"] == "Maya Okafor"
    assert s["counts"]["cards_open"] == 1 and s["counts"]["approvals"] == 1
    assert s["models"]["smart"]["ok"] is True
    assert s["permissions"][0]["key"] == "full_disk_access"
    assert s["launchd"]["ok"] is True and s["paused"] is False
    assert {x["name"] for x in s["sources"]} >= {"mail", "demo"}
    light = client.get("/api/status?full=false").json()
    assert "models" not in light and light["counts"]["approvals"] == 1
    assert tid


def test_status_degrades_when_permissions_module_missing(client, monkeypatch):
    from jarvis import connectors

    def boom():
        raise ImportError("no permissions")
    monkeypatch.setattr(connectors, "permissions", boom)
    s = client.get("/api/status?refresh=true").json()
    assert s["permissions"] is None and "not available" in s["permissions_error"]


def test_briefing_empty_and_full(client):
    b = client.get("/api/briefing").json()
    assert b["briefing"] is None and b["prepared"] == {"cards": [], "tasks": [], "artifacts": []}
    rid = store.start_run("overnight")
    store.finish_run(rid, "ok", {"items": 12})
    store.save_briefing("2026-10-21", "# Tuesday\n\n- Call with Dana at 10")
    _card()
    (config.artifacts_dir() / "itinerary.html").write_text("<h1>Trip</h1>")
    b = client.get("/api/briefing").json()
    assert b["briefing"]["body_md"].startswith("# Tuesday")
    assert b["last_run"]["status"] == "ok"
    assert len(b["prepared"]["cards"]) == 1
    assert b["prepared"]["artifacts"][0]["url"] == "/api/artifacts/itinerary.html"


def test_cards_list_and_status(client):
    cid = _card()
    cards = client.get("/api/cards").json()["cards"]
    assert cards[0]["id"] == cid and cards[0]["actions"][0]["label"] == "Cancel for me"
    assert client.post(f"/api/cards/{cid}/status", json={"status": "bogus"}, headers=H).status_code == 400
    assert client.post("/api/cards/999/status", json={"status": "done"}, headers=H).status_code == 404
    r = client.post(f"/api/cards/{cid}/status", json={"status": "done"}, headers=H)
    assert r.json()["status"] == "done"
    assert client.get("/api/cards").json()["cards"] == []
    assert len(client.get("/api/cards?status=all").json()["cards"]) == 1
    assert client.get("/api/cards?status=weird").status_code == 400
    assert client.get(f"/api/cards/{cid}").json()["id"] == cid


def test_card_actions(client, monkeypatch):
    from jarvis.agent import runner
    started = []
    monkeypatch.setattr(runner, "start_task", lambda tid: started.append(tid))
    cid = _card()
    r = client.post(f"/api/cards/{cid}/actions/0", headers=H).json()
    assert r["type"] == "task" and started == [r["task_id"]]
    t = store.get_task(r["task_id"])
    assert t["kind"] == "cancel_subscription" and t["card_id"] == cid
    r = client.post(f"/api/cards/{cid}/actions/2", headers=H).json()
    assert r["type"] == "open" and "Renews" in r["body_md"]
    import jarvis.intel.ask as askmod
    monkeypatch.setattr(askmod, "ask", lambda q, k=8: {"answer": f"About {q} [1]", "citations": []})
    r = client.post(f"/api/cards/{cid}/actions/3", headers=H).json()
    assert r["type"] == "ask" and "How much is Netflix?" in r["result"]["answer"]
    assert client.post(f"/api/cards/{cid}/actions/9", headers=H).status_code == 404
    r = client.post(f"/api/cards/{cid}/actions/1", headers=H).json()
    assert r["type"] == "dismiss" and r["card"]["status"] == "dismissed"


def test_card_task_action_503_when_agent_missing(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "jarvis.agent.runner", None)
    cid = _card()
    r = client.post(f"/api/cards/{cid}/actions/0", headers=H)
    assert r.status_code == 503 and "not available" in r.json()["error"]


# ---------------------------------------------------------------- search, ask, items

def test_search(client, monkeypatch):
    iid, _ = store.upsert_item(store.Item("demo", "e1", "email", "Flight to Lisbon", "TP1351 departs 08:10 " * 40, config.now()))
    import jarvis.intel.search as smod
    monkeypatch.setattr(smod, "search", lambda q, k=10: [{"item": store.get_item(iid), "score": 1.0, "snippet": "TP1351", "chunk_id": None}])
    r = client.get("/api/search?q=lisbon").json()
    assert r["hits"][0]["item"]["id"] == iid and len(r["hits"][0]["item"]["body"]) <= 300
    assert client.get("/api/search?q=%20").status_code == 400


def test_search_503_when_intel_missing(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "jarvis.intel.search", None)
    r = client.get("/api/search?q=x")
    assert r.status_code == 503 and r.json()["error"] == "Search is not available yet"


def test_ask(client, monkeypatch):
    import jarvis.intel.ask as askmod
    monkeypatch.setattr(askmod, "ask", lambda q, k=8: {"answer": "Friday [1]", "citations": [{"n": 1, "item_id": 3}]})
    r = client.post("/api/ask", json={"question": "When?"}, headers=H).json()
    assert r == {"question": "When?", "answer": "Friday [1]", "citations": [{"n": 1, "item_id": 3}]}
    assert client.post("/api/ask", json={"question": ""}, headers=H).status_code == 400
    assert client.post("/api/ask", json={"question": "x" * 4001}, headers=H).status_code == 400


def test_ask_503_when_model_unavailable(client, monkeypatch):
    import jarvis.intel.ask as askmod
    from jarvis.models import ModelUnavailable

    def down(q, k=8):
        raise ModelUnavailable("Ollama isn't running")
    monkeypatch.setattr(askmod, "ask", down)
    r = client.post("/api/ask", json={"question": "hi"}, headers=H)
    assert r.status_code == 503 and "Ollama isn't running" in r.json()["error"]


def test_ask_503_when_module_missing(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "jarvis.intel.ask", None)
    assert client.post("/api/ask", json={"question": "hi"}, headers=H).status_code == 503


def test_item(client):
    shot = config.artifacts_dir() / "shot.png"
    shot.write_bytes(b"\x89PNG")
    iid, _ = store.upsert_item(store.Item("demo", "s1", "screenshot", "Screenshot", "text", config.now(), url=str(shot)))
    store.add_extraction(iid, "receipt", {"merchant": "Pret", "amount": 4.5}, config.now())
    it = client.get(f"/api/items/{iid}").json()
    assert it["artifact_url"] == "/api/artifacts/shot.png"
    assert it["extractions"][0]["data"]["merchant"] == "Pret"
    assert client.get("/api/items/12345").status_code == 404


# ---------------------------------------------------------------- tasks

def test_tasks_list_get_and_screenshots(client):
    shot = config.artifacts_dir() / "tasks" / "1" / "step1.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"\x89PNG")
    tid = store.create_task("cancel_subscription", "Cancel Netflix", {"service": "Netflix"}, status="awaiting_approval")
    store.add_task_step(tid, "Found it", {"type": "click", "ref": 4}, "Page", str(shot))
    store.update_task(tid, pending={"type": "action", "action": {"type": "click", "ref": 9}, "reason": "cancel subscription",
                                    "screenshot": str(shot)}, artifacts=[{"label": "report", "path": "/etc/passwd"}])
    lst = client.get("/api/tasks").json()["tasks"]
    assert lst[0]["step_count"] == 1
    assert lst[0]["pending"]["screenshot_url"] == "/api/artifacts/tasks/1/step1.png"
    assert lst[0]["artifacts"][0]["url"] is None  # outside artifacts_dir: never linked
    t = client.get(f"/api/tasks/{tid}").json()
    assert t["steps"][0]["screenshot_url"] == "/api/artifacts/tasks/1/step1.png"
    assert client.get("/api/tasks/999").status_code == 404
    assert client.get("/api/tasks?status=done").json()["tasks"] == []


def test_new_task(client, monkeypatch):
    from jarvis.agent import runner
    started = []
    monkeypatch.setattr(runner, "start_task", lambda tid: started.append(tid))
    r = client.post("/api/tasks", json={"kind": "custom", "params": {"goal": "Find a train", "url": ""}}, headers=H)
    assert r.status_code == 201
    t = r.json()
    assert t["kind"] == "custom" and t["params"] == {"goal": "Find a train"} and started == [t["id"]]
    assert client.post("/api/tasks", json={"kind": "nope"}, headers=H).status_code == 400
    assert client.post("/api/tasks", json={"kind": "custom", "params": []}, headers=H).status_code == 400
    r = client.post("/api/tasks", json={"kind": "custom", "params": {}, "start": False}, headers=H)
    assert r.status_code == 400 and "goal" in r.json()["error"]  # custom needs a goal


def test_approve_and_cancel(client, monkeypatch):
    from jarvis.agent import runner
    calls = []

    def approve(task_id, approved, note=None, resume=True):
        calls.append((task_id, approved, note))
        store.update_task(task_id, status="running" if approved else "rejected", pending=None)
        return "running" if approved else "rejected"
    monkeypatch.setattr(runner, "approve", approve)
    monkeypatch.setattr(runner, "cancel", lambda tid: store.update_task(tid, status="cancelled"))
    tid = store.create_task("fill_form", "Fill", {}, status="awaiting_approval")
    assert client.post(f"/api/tasks/{tid}/approve", json={"approved": "yes"}, headers=H).status_code == 400
    r = client.post(f"/api/tasks/{tid}/approve", json={"approved": True, "note": " use work card "}, headers=H)
    assert r.status_code == 200 and r.json()["approve_result"] == "running"
    assert calls == [(tid, True, "use work card")]
    r = client.post(f"/api/tasks/{tid}/approve", json={"approved": True}, headers=H)
    assert r.status_code == 409
    r = client.post(f"/api/tasks/{tid}/cancel", headers=H)
    assert r.json()["status"] == "cancelled"
    assert client.post(f"/api/tasks/{tid}/cancel", headers=H).status_code == 409


def test_approve_503_when_agent_missing(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "jarvis.agent.runner", None)
    tid = store.create_task("fill_form", "Fill", {}, status="awaiting_approval")
    assert client.post(f"/api/tasks/{tid}/approve", json={"approved": True}, headers=H).status_code == 503


def test_workflows(client):
    wf = {w["kind"]: w for w in client.get("/api/workflows").json()["workflows"]}
    assert "book_travel" in wf and "check_in" in wf["book_travel"]["params"]


def test_workflows_503_when_missing(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "jarvis.agent.workflows", None)
    r = client.get("/api/workflows")
    assert r.status_code == 503 and r.json()["error"] == "Workflows is not available yet"


# ---------------------------------------------------------------- profile

def test_profile_crud(client):
    store.set_profile("phone", "+44 7700 900123", source="inferred")
    facts = client.get("/api/profile").json()["facts"]
    assert facts[0]["source"] == "inferred"
    r = client.put("/api/profile", json={"phone": "+44 7700 900999", "city": "London"}, headers=H).json()
    by = {f["key"]: f for f in r["facts"]}
    assert by["phone"]["source"] == "user" and by["city"]["value"] == "London"
    r = client.put("/api/profile", json={"city": ""}, headers=H).json()  # empty value deletes
    assert "city" not in {f["key"] for f in r["facts"]}
    assert client.put("/api/profile", json={}, headers=H).status_code == 400
    assert client.put("/api/profile", json={"x": True}, headers=H).status_code == 400
    assert client.put("/api/profile", json={"k" * 81: "v"}, headers=H).status_code == 400
    assert client.delete("/api/profile/phone", headers=H).json()["facts"] == []
    assert client.delete("/api/profile/phone", headers=H).status_code == 404


# ---------------------------------------------------------------- settings

def test_settings_get_and_patch(client):
    s = client.get("/api/settings").json()
    assert s["settings"]["server"]["port"] == 8777 and "doubletap" in s["defaults"]
    assert set(s["cloud_keys"]) == {"gemini", "openrouter", "anthropic"}
    r = client.patch("/api/settings", json={"overnight": {"window_start": "01:15"}, "sources": {"demo": True},
                                            "doubletap": {"key": "right_command", "interval_ms": 400}}, headers=H)
    assert r.status_code == 200
    eff = r.json()["settings"]
    assert eff["overnight"]["window_start"] == "01:15" and eff["overnight"]["window_end"] == "06:30"
    assert eff["doubletap"]["key"] == "right_command" and config.load_settings()["sources"]["demo"] is True
    assert any("Changed settings" in a["message"] for a in store.activity())


@pytest.mark.parametrize("patch,msg", [
    ({}, "Nothing to change"),
    ({"bogus": 1}, "Unknown setting: bogus"),
    ({"overnight": {"nope": 1}}, "Unknown setting: overnight.nope"),
    ({"allow_cloud": "yes"}, "allow_cloud must be true or false"),
    ({"overnight": {"window_start": "25:00"}}, "24-hour time"),
    ({"overnight": {"min_idle_minutes": -1}}, "non-negative"),
    ({"models": {"smart": "qwen"}}, "provider:model"),
    ({"models": {"smart": "aws:claude"}}, "provider:model"),
    ({"files": {"folders": ["~/a", 3]}}, "list of strings"),
    ({"server": {"host": "0.0.0.0"}}, "stay on this Mac"),
    ({"server": {"port": 80}}, "between 1024"),
    ({"doubletap": {"key": "caps_lock"}}, "doubletap.key must be one of"),
    ({"doubletap": {"model_role": "embed"}}, "fast, smart or agent"),
    ({"doubletap": {"interval_ms": 5000}}, "between 150 and 1500"),
    ({"overnight": "x"}, "overnight must be an object"),
])
def test_settings_validation(client, patch, msg):
    r = client.patch("/api/settings", json=patch, headers=H)
    assert r.status_code == 400 and msg in r.json()["error"]
    assert not config.settings_path().exists()


# ---------------------------------------------------------------- overnight, pause, runs, activity

def test_overnight_run_lifecycle(client, monkeypatch):
    import jarvis.overnight.pipeline as pl

    def fake_run(force=False, progress=None, should_stop=None):
        assert force is True
        progress("ingest: 3 new")
        rid = store.start_run("overnight")
        store.finish_run(rid, "ok", {"items": 3})
        return store.one("SELECT * FROM runs WHERE id=?", (rid,))
    monkeypatch.setattr(pl, "run_overnight", fake_run)
    r = client.post("/api/overnight/run", headers=H)
    assert r.status_code == 202
    for _ in range(100):
        cur = client.get("/api/runs/current").json()
        if not cur["running"]:
            break
        time.sleep(0.02)
    assert cur["result"] and cur["result"]["status"] == "ok", cur
    assert cur["lines"][0]["msg"] == "ingest: 3 new"
    runs = client.get("/api/runs").json()["runs"]
    assert runs[0]["stats"] == {"items": 3}
    assert client.get(f"/api/runs/{runs[0]['id']}").json()["status"] == "ok"
    assert client.get("/api/runs/999").status_code == 404
    assert client.post("/api/overnight/stop", headers=H).status_code == 409


def test_overnight_run_conflict_and_stop(client, monkeypatch):
    import threading
    import jarvis.overnight.pipeline as pl
    gate = threading.Event()

    def slow(force=False, progress=None, should_stop=None):
        while not should_stop():
            gate.wait(0.01)
        return {"status": "stopped"}
    monkeypatch.setattr(pl, "run_overnight", slow)
    assert client.post("/api/overnight/run", headers=H).status_code == 202
    assert client.post("/api/overnight/run", headers=H).status_code == 409
    assert client.post("/api/overnight/stop", headers=H).json()["stop_requested"] is True
    for _ in range(200):
        if not client.get("/api/runs/current").json()["running"]:
            break
        time.sleep(0.01)
    assert client.get("/api/runs/current").json()["result"] == {"status": "stopped"}


def test_overnight_run_503_when_pipeline_missing(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "jarvis.overnight.pipeline", None)
    r = client.post("/api/overnight/run", headers=H)
    assert r.status_code == 503 and "overnight pipeline" in r.json()["error"]


def test_pause_flag(client):
    assert client.get("/api/overnight/pause").json()["paused"] is False
    assert client.post("/api/overnight/pause", json={"paused": "x"}, headers=H).status_code == 400
    r = client.post("/api/overnight/pause", json={"paused": True}, headers=H).json()
    assert r["paused"] is True and r["info"]["by"] == "dashboard"
    assert (config.home() / "paused").exists()
    assert client.get("/api/status?full=false").json()["paused"] is True
    client.post("/api/overnight/pause", json={"paused": False}, headers=H)
    assert not (config.home() / "paused").exists()


def test_launch_agent_toggle(client, monkeypatch):
    from jarvis.overnight import launchd
    monkeypatch.setattr(launchd, "install", lambda: {"installed": True})
    monkeypatch.setattr(launchd, "uninstall", lambda: {"installed": False})
    r = client.post("/api/overnight/agent", json={"installed": True}, headers=H).json()
    assert r["result"] == {"installed": True} and r["launchd"]["ok"] is True
    assert client.post("/api/overnight/agent", json={}, headers=H).status_code == 400


def test_activity(client):
    store.log_activity("test", "Hello")
    assert client.get("/api/activity").json()["activity"][0]["message"] == "Hello"


# ---------------------------------------------------------------- artifacts

def test_artifacts_served_and_contained(client):
    (config.artifacts_dir() / "report.html").write_text("<h1>Report</h1>")
    (config.home() / "secret.txt").write_text("nope")
    r = client.get("/api/artifacts/report.html")
    assert r.status_code == 200 and "sandbox" in r.headers["content-security-policy"]
    for bad in ("../secret.txt", "..%2fsecret.txt", "%2e%2e/secret.txt", "../../etc/passwd", "missing.png", "/etc/passwd"):
        r = client.get(f"/api/artifacts/{bad}")
        assert r.status_code in (403, 404), bad
        assert "nope" not in r.text


def test_omniroute_switch(client, monkeypatch):
    from jarvis import config, models
    monkeypatch.setattr(models, "available", lambda role: (False, "OmniRoute isn't running"))
    h = {"X-Jarvis": "1"}
    r = client.post("/api/omniroute", json={"enabled": True}, headers=h).json()
    s = config.load_settings()
    assert r["enabled"] and s["allow_cloud"] is True
    assert s["models"]["smart"] == s["models"]["agent"] == "omniroute:auto"
    assert s["models"]["fast"].startswith("ollama:") and s["models"]["embed"].startswith("ollama:")   # overnight stays local
    assert r["running"] is False and "running" in r["detail"]
    r = client.post("/api/omniroute", json={"enabled": False}, headers=h).json()
    s = config.load_settings()
    assert not r["enabled"] and s["models"]["smart"] == config.DEFAULTS["models"]["smart"]
    assert s["allow_cloud"] is False                                       # consent goes back off with it
    assert client.post("/api/omniroute", json={"enabled": True, "model": "x; rm -rf"}, headers=h).status_code == 400


def test_omniroute_chat_without_key(monkeypatch):
    import httpx
    from jarvis import config, models
    config.save_settings({"allow_cloud": True, "models": {"smart": "omniroute:auto"}})
    seen = {}

    class R:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "yo"}}]}

    def post(url, json=None, timeout=None, headers=None):
        seen.update(url=url, body=json, headers=headers)
        return R()
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.delenv("OMNIROUTE_API_KEY", raising=False)
    assert models.chat([{"role": "user", "content": "hi"}], role="smart", json=True) == "yo"
    assert seen["url"].endswith("/chat/completions") and "127.0.0.1:20128" in seen["url"]
    assert "response_format" not in seen["body"] and not seen["headers"]


def test_omniroute_key_saved_owner_only(client):
    import os
    from jarvis import config
    h = {"X-Jarvis": "1"}
    assert client.post("/api/omniroute", json={"api_key": "bad key!"}, headers=h).status_code == 400
    r = client.post("/api/omniroute", json={"api_key": "sk-omni_abcdef123456"}, headers=h)
    assert r.status_code == 200 and r.json()["has_key"] and "sk-omni" not in r.text
    env = config.home() / ".env"
    assert "OMNIROUTE_API_KEY=sk-omni_abcdef123456" in env.read_text()
    assert oct(os.stat(env).st_mode & 0o777) == "0o600"


def test_omniroute_failure_falls_back_to_local(monkeypatch):
    import httpx
    from jarvis import config, models
    config.save_settings({"allow_cloud": True, "models": {"smart": "omniroute:auto"}})
    calls = []

    class R:
        def __init__(self, code, body):
            self.status_code, self._b, self.text = code, body, str(body)

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("x", request=httpx.Request("POST", "http://x"), response=self)

        def json(self):
            return self._b

    def post(url, json=None, timeout=None, headers=None):
        calls.append(url)
        if "20128" in url:
            return R(502, {"error": {"message": "no provider"}})
        return R(200, {"message": {"content": "from the Mac"}})
    monkeypatch.setattr(httpx, "post", post)
    assert models.chat([{"role": "user", "content": "hi"}], role="smart") == "from the Mac"
    assert "20128" in calls[0] and "/api/chat" in calls[1]
    assert models.last_fallback["to"].startswith("ollama:")
