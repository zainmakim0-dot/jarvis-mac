"""ingest() end to end over every real-source connector, all pointed at synthetic fixtures."""
import json

import pytest

from jarvis import config, connectors, store
from jarvis.connectors import calendar as cal_mod
from jarvis.connectors import mail, messages, screenshots
from jarvis.connectors import notes as notes_mod

from test_connectors_fixtures import NOW, build_accounts, build_addressbook, build_chat_db, build_files, build_mail
from test_connectors_notes_calendar import EVENTS, NOTES, FakeNotes

SOURCES = ["mail", "messages", "notes", "calendar", "files", "screenshots"]


@pytest.fixture
def fixtures(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_NOW", str(NOW))
    build_mail(tmp_path / "Mail")
    build_chat_db(tmp_path / "chat.db")
    build_addressbook(tmp_path / "AB")
    docs = build_files(tmp_path)
    shots = tmp_path / "shots"
    shots.mkdir()
    (shots / "Screenshot 2026-10-21 at 10.00.00.png").write_bytes(b"\x89PNG")
    monkeypatch.setattr(mail, "MAIL_ROOT", tmp_path / "Mail")
    monkeypatch.setattr(mail, "ACCOUNTS_DB", build_accounts(tmp_path / "Accounts4.sqlite"))
    monkeypatch.setattr(messages, "CHAT_DB", tmp_path / "chat.db")
    monkeypatch.setattr(messages, "ADDRESSBOOK_DIR", tmp_path / "AB")
    monkeypatch.setattr(notes_mod, "RUNNER", FakeNotes(NOTES))
    monkeypatch.setattr(cal_mod, "SOURCE", lambda s, e: EVENTS)
    monkeypatch.setattr(screenshots, "screenshot_folder", lambda: shots)
    monkeypatch.setattr(screenshots, "ocr", lambda p: ["Order confirmed", "#A1B2C3"])
    config.save_settings({"files": {"folders": [str(docs)], "max_bytes": 10_000},
                          "sources": {s: True for s in SOURCES} | {"demo": False, "google_calendar": False, "gmail": False}})
    return tmp_path


def test_ingest_all_sources(fixtures):
    lines = []
    r = connectors.ingest(progress=lines.append)
    assert set(r) == set(SOURCES)
    expected = {"mail": 5, "messages": 3, "notes": 2, "calendar": 3, "files": 7, "screenshots": 1}
    for name, n in expected.items():
        assert r[name]["status"] == "ok", (name, r[name])
        assert r[name]["new"] == n, (name, r[name])
    counts = store.counts_by_source()
    assert counts == expected
    kinds = {row["source"]: row["kind"] for row in store.rows("SELECT DISTINCT source, kind FROM items")}
    assert kinds == {"mail": "email", "messages": "message", "notes": "note", "calendar": "event",
                     "files": "file", "screenshots": "screenshot"}
    for name in SOURCES:
        st = store.source_state(name)
        assert st["status"] == "ok" and st["cursor"] and st["items"] == expected[name]
    assert any("mail: 5 new" in ln for ln in lines)

    # a second run is a no-op everywhere (cursor resume)
    r2 = connectors.ingest()
    assert all(v["new"] == 0 and v["updated"] == 0 and v["status"] == "ok" for v in r2.values()), r2

    # Double Tap's voice sources are there: "Me:" lines and from_me emails
    me_lines = store.one("SELECT COUNT(*) n FROM items WHERE kind='message' AND body LIKE '%Me: %'")["n"]
    assert me_lines >= 2
    sent = [json.loads(json.dumps(r["meta"])) for r in store.rows("SELECT meta FROM items WHERE kind='email'")]
    assert sum(1 for m in sent if m["from_me"]) == 2


def test_one_unavailable_source_does_not_stop_others(fixtures, tmp_path, monkeypatch):
    monkeypatch.setattr(messages, "CHAT_DB", tmp_path / "gone.db")

    def broken_ocr(p):
        raise RuntimeError("vision crashed")
    monkeypatch.setattr(screenshots, "ocr", broken_ocr)
    r = connectors.ingest()
    assert r["messages"]["status"] == "unavailable"
    assert r["screenshots"]["status"] == "ok" and r["screenshots"]["new"] == 0   # bad record skipped
    assert r["mail"]["new"] == 5 and r["files"]["new"] == 7


def test_should_stop_keeps_old_cursor(fixtures):
    r = connectors.ingest(["mail"], should_stop=lambda: True)
    assert r["mail"]["status"] == "ok"
    assert store.source_state("mail").get("cursor") is None   # resumes from scratch; upserts dedupe
    assert connectors.ingest(["mail"])["mail"]["new"] == 4    # the 1 stored before stopping is not new
