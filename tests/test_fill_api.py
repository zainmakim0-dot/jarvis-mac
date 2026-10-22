"""Fill with Jarvis endpoints: POST /api/fill, the masked card endpoints, status, settings, guards."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from takeover_fakes import FakeScreen, script

from jarvis import db, store
from jarvis.agent import runner, screen
from jarvis.fill import card, watcher
from jarvis.server import app as appmod

H = {"X-Jarvis": "1"}
NUMBER = "4111111111111111"


@pytest.fixture
def client(monkeypatch):
    from jarvis import connectors, models
    monkeypatch.setattr(models, "available", lambda role: (True, f"test:{role}"))
    monkeypatch.setattr(connectors, "permissions", lambda: [])
    db.get()
    with TestClient(appmod.create_app(8777), base_url="http://127.0.0.1:8777") as c:
        yield c
    _settle()


def _settle():
    """No takeover worker may outlive its test (the next one would see 'already in control')."""
    import time
    for tid in runner.running():
        runner.cancel(tid)
    runner.shutdown(timeout=5)
    end = time.monotonic() + 5
    while runner.running() and time.monotonic() < end:
        time.sleep(0.02)


@pytest.fixture
def engine(monkeypatch, fake_llm):
    holder = {}
    monkeypatch.setattr(screen, "host_ready", lambda: (True, ""))

    def make(task):
        holder["ex"] = FakeScreen(app="Google Chrome", bundle_id="com.google.chrome", title="Checkout")
        holder["task"] = task
        return holder["ex"]
    monkeypatch.setattr(runner, "_make_executor", make)
    script(fake_llm, [])
    return holder


def _detected(**over):
    st = {"app": "Google Chrome", "bundle_id": "com.google.chrome", "pid": 77, "title": "Checkout — Example Shop",
          "host": "shop.example.com", "win_frame": (0, 0, 1000, 800), "ts": 1e12, "count": 3,
          "kinds": {"email": 1, "card_number": 1, "cvc": 1}, "has_card": True, "has_cvc": True,
          "fields": [{"kind": "email", "label": "Email"}, {"kind": "card_number", "label": "Card number"},
                     {"kind": "cvc", "label": "CVC"}], "first_frame": None}
    st.update(over)
    watcher._set(st)
    return st


def test_card_endpoints_never_return_the_number(client, fake_keychain, jarvis_home):
    assert client.get("/api/fill/card").json() == {"card": None}
    r = client.put("/api/fill/card", json={"number": "4111 1111 1111 1111", "name": "Zain Makim",
                                           "expiry": "8/29", "zip": "94110"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["card"] == {"brand": "Visa", "last4": "1111", "expiry": "08/29", "name": "Zain Makim",
                                "zip": "94110", "label": "Visa •••• 1111, exp 08/29"}
    got = client.get("/api/fill/card")
    assert got.json()["card"]["label"] == "Visa •••• 1111, exp 08/29" and NUMBER not in got.text
    assert json.loads(fake_keychain.items[(card.SERVICE, card.ACCOUNT)])["number"] == NUMBER
    acts = client.get("/api/activity").text
    assert "1111" in acts and NUMBER not in acts
    # the number lives only in the (fake) Keychain: not in the database, settings or logs
    db.reset_thread_connection()
    for p in jarvis_home.rglob("*"):
        if p.is_file():
            assert NUMBER.encode() not in p.read_bytes(), p
    r = client.delete("/api/fill/card", headers=H)
    assert r.json() == {"card": None, "deleted": True} and client.get("/api/fill/card").json() == {"card": None}
    assert client.delete("/api/fill/card", headers=H).json()["deleted"] is False


@pytest.mark.parametrize("body,status,msg", [
    ({"number": NUMBER, "name": "A", "expiry": "08/29", "cvc": "123"}, 400, "never stores the security code"),
    ({"number": NUMBER, "name": "A", "expiry": "08/29", "cvv": "123"}, 400, "never stores the security code"),
    ({"number": "4111 1111 1111 1112", "name": "A", "expiry": "08/29"}, 400, "doesn't look right"),
    ({"number": NUMBER, "name": "A", "expiry": "13/29"}, 400, "01–12"),
    ({"number": NUMBER, "expiry": "08/29"}, 400, "name on the card"),
    ({"number": NUMBER, "name": "A", "expiry": "08/29", "pin": "1"}, 400, "Unknown card field"),
    ({"number": 4111111111111111, "name": "A", "expiry": "08/29"}, 400, "must be text"),
])
def test_card_validation(client, body, status, msg):
    r = client.put("/api/fill/card", json=body, headers=H)
    assert r.status_code == status and msg in r.json()["error"]
    assert NUMBER not in r.text and "123" not in r.text
    assert card.load_card() is None


def test_card_endpoints_are_guarded(client):
    assert client.put("/api/fill/card", json={"number": NUMBER}).status_code == 403          # no X-Jarvis
    assert client.delete("/api/fill/card").status_code == 403
    assert client.post("/api/fill", json={}).status_code == 403
    bad = TestClient(appmod.create_app(8777), base_url="http://evil.example:8777")
    assert bad.get("/api/fill/card").status_code == 403


def test_keychain_failure_is_503(client, monkeypatch):
    class Broken(card.MemoryKeychain):
        def get(self, s, a):
            raise card.KeychainError("locked")

        def set(self, s, a, v):
            raise card.KeychainError("locked")
    card.set_keychain(Broken())
    r = client.put("/api/fill/card", json={"number": NUMBER, "name": "A B", "expiry": "08/29"}, headers=H)
    assert r.status_code == 503 and "Keychain" in r.json()["error"] and NUMBER not in r.text


def test_status_reports_counts_and_kinds_only(client):
    s = client.get("/api/status?full=false").json()["fill"]
    assert s == {"enabled": True, "button": True, "form_detected": False, "app": None,
                 "fields": {"count": 0, "kinds": {}}}
    _detected()
    s = client.get("/api/status?full=false").json()["fill"]
    assert s["form_detected"] is True and s["app"] == "Google Chrome"
    assert s["fields"] == {"count": 3, "kinds": {"email": 1, "card_number": 1, "cvc": 1}}
    assert "Checkout" not in json.dumps(s) and "shop.example.com" not in json.dumps(s)


def test_fill_settings_patch(client):
    r = client.patch("/api/settings", json={"fill": {"button": False}}, headers=H)
    assert r.status_code == 200 and r.json()["settings"]["fill"] == {"enabled": True, "button": False}
    assert client.patch("/api/settings", json={"fill": {"button": "no"}}, headers=H).status_code == 400
    assert client.get("/api/status?full=false").json()["fill"]["button"] is False


def test_post_fill_starts_a_browser_only_takeover(client, engine):
    card.save_card(NUMBER, "Zain Makim", "08/29")
    _detected()
    r = client.post("/api/fill", json={}, headers=H)
    assert r.status_code == 201, r.text
    t = r.json()
    assert t["kind"] == "takeover" and t["title"] == "Fill the form in Google Chrome on shop.example.com"
    p = t["params"]
    assert p["app"] == "Google Chrome" and p["fill"] is True and p["host"] == "shop.example.com"
    assert p["card"] is True and p["cvc"] is True
    assert p["goal"].startswith("Fill in the form on the current page in Google Chrome (‘Checkout — Example Shop’)")
    assert "“Card number” = card number" in p["goal"] and NUMBER not in json.dumps(t)
    # the browser restriction reaches the executor
    import time
    for _ in range(100):
        if "task" in engine:
            break
        time.sleep(0.02)
    assert engine["task"]["params"]["app"] == "Google Chrome"
    runner.cancel(t["id"])


def test_post_fill_for_the_previous_app(client, engine):
    _detected()
    watcher._set(None)                      # the user opened Jarvis: the browser isn't in front any more
    r = client.post("/api/fill", json={"app": "Google Chrome"}, headers=H)
    assert r.status_code == 201 and "Checkout — Example Shop" in r.json()["params"]["goal"]


def test_post_fill_without_a_form(client, engine):
    r = client.post("/api/fill", json={}, headers=H)
    assert r.status_code == 409 and "doesn't see a form" in r.json()["error"]
    r = client.post("/api/fill", json={"app": "Notes"}, headers=H)
    assert r.status_code == 400 and "web browsers" in r.json()["error"]
    r = client.post("/api/fill", json={"app": "Safari"}, headers=H)       # asked explicitly: generic fill goal
    assert r.status_code == 201 and r.json()["params"]["app"] == "Safari"
    assert r.json()["params"]["goal"].startswith("Fill in the form on the current page in Safari with")


def test_post_fill_when_busy_or_off(client, engine, monkeypatch):
    _detected()
    monkeypatch.setattr(runner, "active_takeover", lambda: 41)
    r = client.post("/api/fill", json={}, headers=H)
    assert r.status_code == 409 and "already in control" in r.json()["error"]
    monkeypatch.setattr(runner, "active_takeover", lambda: None)
    client.patch("/api/settings", json={"fill": {"enabled": False}}, headers=H)
    r = client.post("/api/fill", json={}, headers=H)
    assert r.status_code == 409 and "turned off" in r.json()["error"]
    assert client.post("/api/fill", json={"app": 5}, headers=H).status_code == 400


def test_post_fill_outside_the_engine(client, monkeypatch):
    _detected()
    monkeypatch.setattr(runner, "active_takeover", lambda: None)
    monkeypatch.setattr(screen, "host_ready", lambda: (False, "Take Over runs inside the Jarvis engine"))
    r = client.post("/api/fill", json={}, headers=H)
    assert r.status_code == 503 and "inside the Jarvis engine" in r.json()["error"]
    assert store.tasks(limit=5) == []
