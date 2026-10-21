import json

import pytest

from sentient import connectors, store
from sentient.connectors import calendar as cal_mod
from sentient.connectors import notes as notes_mod
from sentient.connectors._util import ScriptError
from sentient.connectors.calendar import CalendarConnector
from sentient.connectors.notes import NotesConnector

from test_connectors_fixtures import NOW

NOTES = [
    {"id": "x-coredata://A/ICNote/p1", "name": "Groceries", "folder": "Notes", "modified": NOW - 5000,
     "created": NOW - 9000, "body": "<div><h1>Groceries</h1></div><div>eggs</div><div>milk &amp; bread</div>"},
    {"id": "x-coredata://A/ICNote/p2", "name": "Trip ideas", "folder": "Travel", "modified": NOW - 100,
     "created": NOW - 200, "body": "<div>Trip ideas</div><ul><li>Lisbon</li><li>Porto</li></ul>"},
    {"id": "x-coredata://A/ICNote/p3", "name": "old draft", "folder": "Recently Deleted", "modified": NOW - 50,
     "created": NOW - 60, "body": "<div>gone</div>"},
]


class FakeNotes:
    """Stands in for osascript: honours the since/limit argv like the real JXA script."""

    def __init__(self, notes, fail=None):
        self.notes, self.fail, self.calls = notes, fail, []

    def __call__(self, script, argv, timeout):
        self.calls.append(argv)
        if self.fail:
            raise self.fail
        if not argv:
            return str(len(self.notes))
        since, limit, strict = float(argv[0]), int(argv[1]), argv[2] == "strict"
        changed = sorted((n for n in self.notes if (n["modified"] > since if strict else n["modified"] >= since)),
                         key=lambda n: n["modified"])
        return json.dumps({"total": len(self.notes), "changed": len(changed), "notes": changed[:limit]})


def test_notes_fetch_and_cursor():
    fake = FakeNotes(NOTES)
    c = NotesConnector(runner=fake)
    assert c.check() == (True, "ok")
    items = {i.ext_id: i for i in c.fetch(None, NOW - 86400)}
    assert set(items) == {"x-coredata://A/ICNote/p1", "x-coredata://A/ICNote/p2"}   # Recently Deleted skipped
    g = items["x-coredata://A/ICNote/p1"]
    assert g.kind == "note" and g.title == "Groceries" and g.body == "eggs\n\nmilk & bread"
    assert g.meta["folder"] == "Notes" and g.ts == NOW - 5000
    assert items["x-coredata://A/ICNote/p2"].body == "Lisbon\n\nPorto"
    assert float(c.new_cursor) == NOW - 50
    # nothing changed → nothing re-read
    assert [i.ext_id for i in c.fetch(c.new_cursor, 0)] == []


def test_notes_per_run_cap_resumes():
    c = NotesConnector(runner=FakeNotes(NOTES), per_run=1)
    seen, cur = set(), None
    for _ in range(4):
        seen |= {i.ext_id for i in c.fetch(cur, NOW - 86400)}
        cur = c.new_cursor
    assert len(seen) == 2 and float(cur) == NOW - 50


def test_notes_denied_and_timeout_reasons():
    denied = ScriptError("Not allowed to control Notes — allow Terminal → Notes in System Settings › "
                         "Privacy & Security › Automation", "denied")
    ok, why = NotesConnector(runner=FakeNotes([], fail=denied)).check()
    assert not ok and "Automation" in why
    ok, why = NotesConnector(runner=FakeNotes([], fail=ScriptError("Notes didn't answer within 30s", "timeout"))).check()
    assert not ok and "didn't answer" in why


def test_run_jxa_classifies_errors(monkeypatch):
    import subprocess
    from sentient.connectors import _util

    class P:
        returncode, stdout = 1, ""
        stderr = "execution error: Error: Not authorized to send Apple events to Notes. (-1743)"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: P())
    with pytest.raises(ScriptError) as e:
        _util.run_jxa("x", 5, "Notes")
    assert e.value.code == "denied" and "Automation" in e.value.reason

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("osascript", 5)
    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(ScriptError) as e:
        _util.run_jxa("x", 5, "Notes")
    assert e.value.code == "timeout"


def test_notes_ingest_end_to_end(monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    monkeypatch.setattr(notes_mod, "RUNNER", FakeNotes(NOTES))
    r = connectors.ingest(["notes"])
    assert r["notes"]["status"] == "ok" and r["notes"]["new"] == 2
    monkeypatch.setattr(notes_mod, "RUNNER", FakeNotes([], fail=ScriptError("Not allowed to control Notes", "denied")))
    r = connectors.ingest(["notes"])
    assert r["notes"]["status"] == "unavailable" and "Not allowed" in r["notes"]["detail"]


# ---------------------------------------------------------------- calendar

EVENTS = [
    {"uid": "E1", "title": "Design review with Acme", "start": NOW + 86400, "end": NOW + 86400 + 3600,
     "location": "Zoom", "notes": "Agenda: Q4 roadmap", "all_day": False, "calendar": "Work",
     "url": "https://zoom.us/j/1",
     "attendees": [{"name": "Dana Lee", "email": "mailto:dana@acme.com"}, {"name": "", "email": "mailto:ops@acme.com"},
                   {"name": "mailto:raw@x.com", "email": ""}],
     "organizer": {"name": "Dana Lee", "email": "mailto:dana@acme.com"}},
    {"uid": "R1", "title": "Standup", "start": NOW - 86400, "end": NOW - 86400 + 900, "location": None, "notes": None,
     "all_day": False, "calendar": "Work", "url": None, "attendees": []},
    {"uid": "R1", "title": "Standup", "start": NOW, "end": NOW + 900, "location": None, "notes": None,
     "all_day": False, "calendar": "Work", "url": None, "attendees": []},
    {"uid": "BAD", "title": "broken", "start": None},
]


def test_calendar_items():
    c = CalendarConnector(source=lambda s, e: EVENTS)
    assert c.check() == (True, "ok")
    items = {i.ext_id: i for i in c.fetch(None, NOW - 86400 * 180)}
    assert len(items) == 3                     # each standup occurrence is its own item, the bad one skipped
    e = items[f"E1:{int(NOW + 86400)}"]
    assert e.kind == "event" and e.ts == NOW + 86400 and e.title == "Design review with Acme"
    assert e.meta["attendees"] == [{"name": "Dana Lee", "email": "dana@acme.com"},
                                   {"name": "ops@acme.com", "email": "ops@acme.com"},
                                   {"name": "raw@x.com", "email": ""}]
    assert e.meta["end"] == NOW + 86400 + 3600 and e.meta["location"] == "Zoom" and e.meta["calendar"] == "Work"
    assert e.meta["all_day"] is False and e.meta["url"] == "https://zoom.us/j/1" and e.meta["notes"] == "Agenda: Q4 roadmap"
    assert "Agenda: Q4 roadmap" in e.body and "Location: Zoom" in e.body and "Dana Lee <dana@acme.com>" in e.body
    assert "mailto:" not in json.dumps(e.meta) and e.author == "Dana Lee <dana@acme.com>"
    assert e.participants == ["dana@acme.com", "ops@acme.com"]


def test_calendar_window(monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    seen = []
    c = CalendarConnector(source=lambda s, e: seen.append((s, e)) or [])
    list(c.fetch(None, NOW - 180 * 86400))
    assert seen[-1] == (NOW - 180 * 86400, NOW + 60 * 86400)
    list(c.fetch(c.new_cursor, NOW - 180 * 86400))
    assert seen[-1][0] == NOW - 14 * 86400              # later runs re-read only recent past + future


def test_calendar_unavailable_reason():
    ok, why = CalendarConnector(use_eventkit=False, use_jxa=False).check()
    assert not ok


def test_calendar_eventkit_denied_falls_back_reason(monkeypatch):
    monkeypatch.setattr(cal_mod, "eventkit_status", lambda: cal_mod.DENIED)
    monkeypatch.setattr(cal_mod, "run_jxa", lambda *a, **k: (_ for _ in ()).throw(
        ScriptError("Not allowed to control Calendar", "denied")))
    ok, why = CalendarConnector(request_access=False).check()
    assert not ok and "Calendars" in why and "Not allowed to control Calendar" in why


def test_calendar_ingest_end_to_end(monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    monkeypatch.setattr(cal_mod, "SOURCE", lambda s, e: EVENTS)
    r = connectors.ingest(["calendar"])
    assert r["calendar"]["status"] == "ok" and r["calendar"]["new"] == 3
    row = store.one("SELECT * FROM items WHERE ext_id=?", (f"E1:{int(NOW + 86400)}",))
    assert row["meta"]["attendees"][0]["email"] == "dana@acme.com"
