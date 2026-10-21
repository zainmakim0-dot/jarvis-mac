"""Double Tap endpoints, with a fake doubletap package injected into sys.modules."""
from __future__ import annotations

import json
import os
import sys
import time
import types
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from sentient import config, db
from sentient.server import app as appmod

H = {"X-Sentient": "1"}


@dataclass
class FakeContext:
    app: str = ""
    window_title: str = ""
    recipient: str = ""
    thread_text: str = ""
    kind: str = "other"
    field_text: str = ""
    already_typed: str = ""


class FakeDoubleTap:
    def __init__(self, with_set_notes: bool = True):
        self.calls: list = []
        self.profile = {"counts": {"email": 4, "message": 9}, "stats": {"email": {"n": 4}}, "guide": "Short and warm.",
                        "notes": ""}
        ctxmod = types.ModuleType("sentient.doubletap.context")
        ctxmod.Context = FakeContext
        draftmod = types.ModuleType("sentient.doubletap.draft")

        def draft_reply(ctx, instructions=None, stream=None):
            self.calls.append((ctx, instructions))
            return {"text": f"Sure, {ctx.recipient or 'there'}!", "recipient": ctx.recipient, "kind": ctx.kind,
                    "examples_used": 3, "kb_hits": [], "model": "ollama:test", "ms": 12}
        draftmod.draft_reply = draft_reply
        voicemod = types.ModuleType("sentient.doubletap.voice")
        voicemod.voice_profile = lambda: dict(self.profile)

        def build():
            self.profile = dict(self.profile, guide="Rebuilt guide.")
            return dict(self.profile)
        voicemod.build_voice_profile = build
        if with_set_notes:
            def set_notes(notes):
                self.profile = dict(self.profile, notes=notes)
                return dict(self.profile)
            voicemod.set_notes = set_notes
        else:  # behaves like the real module: reads voice.json
            voicemod.voice_profile = lambda: json.loads((config.home() / "voice.json").read_text())
        self.modules = {"sentient.doubletap.context": ctxmod, "sentient.doubletap.draft": draftmod,
                        "sentient.doubletap.voice": voicemod}


@pytest.fixture
def client(monkeypatch):
    from sentient import connectors
    monkeypatch.setattr(connectors, "permissions", lambda: [
        {"key": "accessibility", "name": "Accessibility", "ok": True, "detail": "Granted", "settings_url": "x"}])
    db.get()
    with TestClient(appmod.create_app(8777), base_url="http://127.0.0.1:8777") as c:
        yield c


@pytest.fixture
def fake_dt(monkeypatch):
    f = FakeDoubleTap()
    for name, mod in f.modules.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return f


def test_draft_builds_context_from_body(client, fake_dt):
    r = client.post("/api/draft", json={"thread": "Can we move to Thursday?", "recipient": "Dana", "kind": "email",
                                        "instructions": "say yes", "field_text": "Hi Dana,"}, headers=H)
    assert r.status_code == 200
    assert r.json()["text"] == "Sure, Dana!" and r.json()["examples_used"] == 3
    ctx, instr = fake_dt.calls[0]
    assert isinstance(ctx, FakeContext)
    assert (ctx.thread_text, ctx.recipient, ctx.kind, ctx.field_text, ctx.already_typed) == \
        ("Can we move to Thursday?", "Dana", "email", "Hi Dana,", "Hi Dana,")
    assert instr == "say yes"


def test_draft_defaults_and_validation(client, fake_dt):
    r = client.post("/api/draft", json={"thread": "hey"}, headers=H)
    ctx, instr = fake_dt.calls[0]
    assert r.status_code == 200 and ctx.kind == "message" and ctx.recipient == "" and instr is None
    assert client.post("/api/draft", json={"thread": "  "}, headers=H).status_code == 400
    assert client.post("/api/draft", json={}, headers=H).status_code == 400
    assert client.post("/api/draft", json={"thread": "x", "kind": "fax"}, headers=H).status_code == 400
    assert client.post("/api/draft", json={"thread": "x", "recipient": 5}, headers=H).status_code == 400
    assert client.post("/api/draft", json={"thread": "x" * 20001}, headers=H).status_code == 400
    assert client.post("/api/draft", json={"thread": "x"}).status_code == 403  # no X-Sentient


def test_draft_503_when_doubletap_missing(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "sentient.doubletap.draft", None)
    r = client.post("/api/draft", json={"thread": "hello"}, headers=H)
    assert r.status_code == 503 and r.json()["error"] == "Double Tap is not available yet"


def test_draft_503_when_model_unavailable(client, fake_dt):
    from sentient.models import ModelUnavailable

    def down(ctx, instructions=None):
        raise ModelUnavailable("Ollama isn't running")
    fake_dt.modules["sentient.doubletap.draft"].draft_reply = down
    r = client.post("/api/draft", json={"thread": "hello"}, headers=H)
    assert r.status_code == 503 and "Ollama isn't running" in r.json()["error"]


def test_make_context_tolerates_unknown_required_fields():
    @dataclass
    class Strict:
        thread_text: str
        mystery: object
        kind: str = "other"
    ctx = appmod.make_context(Strict, {"thread_text": "hi", "kind": "chat", "not_a_field": 1})
    assert ctx.thread_text == "hi" and ctx.kind == "chat" and ctx.mystery is None


def test_voice_get_rebuild_and_notes(client, fake_dt):
    v = client.get("/api/voice").json()
    assert v["profile"]["guide"] == "Short and warm." and v["notes"] == ""
    v = client.post("/api/voice/rebuild", headers=H).json()
    assert v["profile"]["guide"] == "Rebuilt guide."
    v = client.put("/api/voice/notes", json={"notes": "  Sign off with M  "}, headers=H).json()
    assert v["notes"] == "Sign off with M" and fake_dt.profile["notes"] == "Sign off with M"
    assert client.put("/api/voice/notes", json={"notes": 3}, headers=H).status_code == 400
    assert client.put("/api/voice/notes", json={"notes": "x" * 4001}, headers=H).status_code == 400


def test_voice_notes_fallback_without_set_notes(client, monkeypatch):
    f = FakeDoubleTap(with_set_notes=False)
    for name, mod in f.modules.items():
        monkeypatch.setitem(sys.modules, name, mod)
    (config.home() / "voice.json").write_text(json.dumps({"guide": "g", "notes": "old"}))
    v = client.put("/api/voice/notes", json={"notes": "new notes"}, headers=H).json()
    assert v["notes"] == "new notes"
    assert json.loads((config.home() / "voice.json").read_text()) == {"guide": "g", "notes": "new notes"}


def test_voice_503_when_missing(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "sentient.doubletap.voice", None)
    assert client.get("/api/voice").status_code == 503
    assert client.post("/api/voice/rebuild", headers=H).status_code == 503
    assert client.put("/api/voice/notes", json={"notes": "x"}, headers=H).status_code == 503


def test_doubletap_status(client, fake_dt):
    s = client.get("/api/doubletap/status").json()
    assert s["enabled"] is True and s["key"] == "right_option" and s["interval_ms"] == 350
    assert s["accessibility"] is True and s["listener_running"] is False and s["heartbeat_age"] is None
    assert s["available"] is True and "sentient backend" in s["start_commands"]
    hb = config.home() / "doubletap.heartbeat"
    hb.write_text("{}")
    s = client.get("/api/doubletap/status").json()
    assert s["listener_running"] is True and s["heartbeat_age"] < 5
    old = time.time() - 120
    os.utime(hb, (old, old))
    assert client.get("/api/doubletap/status").json()["listener_running"] is False
    client.patch("/api/settings", json={"doubletap": {"enabled": False, "key": "fn"}}, headers=H)
    s = client.get("/api/doubletap/status").json()
    assert s["enabled"] is False and s["key"] == "fn"


def test_doubletap_status_when_module_and_permissions_missing(client, monkeypatch):
    from sentient import connectors

    def boom():
        raise ImportError("x")
    monkeypatch.setattr(connectors, "permissions", boom)
    monkeypatch.setitem(sys.modules, "sentient.doubletap.draft", None)
    monkeypatch.setattr(appmod, "_accessibility_trusted", lambda: (False, "Not granted"))
    s = client.get("/api/doubletap/status").json()
    assert s["available"] is False and s["unavailable_reason"]
    assert s["accessibility"] is False
