import re
from collections import Counter
from datetime import datetime

import pytest

from sentient import demo, store
from sentient.connectors import ingest, registry
from sentient.demo.persona import AISHA, BEN, JORDAN, ROSA, PERSONAL, WORK, Builder

NOW = datetime(2026, 10, 21, 17, 30).timestamp()   # a Wednesday afternoon
COLLEAGUES = {p.email for p in (JORDAN, AISHA, BEN, ROSA)} | {"team@tessellate.io"}


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))


def test_deterministic_and_unique():
    a, b = demo.items(), demo.items()
    assert [i.__dict__ for i in a] == [i.__dict__ for i in b]
    ids = [i.ext_id for i in a]
    assert len(ids) == len(set(ids))
    assert 180 <= len(a) <= 250


def test_same_ext_ids_on_another_day_with_shifted_dates():
    today = demo.items(NOW)
    tomorrow = demo.items(NOW + 86400)
    assert sorted(i.ext_id for i in today) == sorted(i.ext_id for i in tomorrow)
    # most things are "n days ago" and move with the clock (weekly/next-week anchored ones stay put)
    shifted = sum(1 for x, y in zip(today, tomorrow) if abs((y.ts - x.ts) - 86400) < 7200)
    assert shifted > 0.6 * len(today)


def test_kinds_and_volumes():
    items = demo.items()
    kinds = Counter(i.kind for i in items)
    assert set(kinds) == {"email", "message", "note", "event", "file", "screenshot"}
    assert kinds["file"] >= 2 and kinds["screenshot"] >= 1 and kinds["note"] >= 8 and kinds["event"] >= 30
    sent = [i for i in items if i.kind == "email" and i.meta.get("from_me")]
    assert len(sent) >= 25
    assert all(i.meta["mailbox"] == "Sent" for i in sent)
    chats = Counter(i.title for i in items if i.kind == "message")
    assert len(chats) >= 6 and all(n >= 3 for n in chats.values())


def test_item_conventions():
    for i in demo.items():
        assert i.source == "demo" and i.title and (i.body or i.kind == "event")
        if i.kind == "email":
            assert i.url.startswith("message://%3C") and i.url.endswith("%3E")
            assert {"mailbox", "to", "cc", "message_id", "has_attachments", "account", "from_me"} <= set(i.meta)
            assert re.match(r".+ <[^@\s]+@[^>\s]+>$", i.author)
            assert i.participants and all(p == p.lower() for p in i.participants)
        elif i.kind == "message":
            assert {"chat", "service", "handles", "from_me"} <= set(i.meta)
            lines = i.body.splitlines()
            assert all(ln.startswith("Me: ") or ln.startswith(i.title + ": ") for ln in lines)
            assert i.meta["from_me"] == sum(ln.startswith("Me: ") for ln in lines)
        elif i.kind == "event":
            assert {"end", "location", "calendar", "attendees", "notes", "all_day", "url"} <= set(i.meta)
            assert i.meta["end"] >= i.ts
        elif i.kind == "note":
            assert "folder" in i.meta
        elif i.kind == "file":
            assert i.url.startswith("/") and {"ext", "size"} <= set(i.meta)
        elif i.kind == "screenshot":
            assert {"width", "height"} <= set(i.meta)


def test_voice_is_consistent_and_distinguishable():
    items = demo.items()
    sent = [i for i in items if i.kind == "email" and i.meta.get("from_me")]
    external = [i for i in sent if i.author.endswith(f"<{WORK}>")
                and not any(a.split("<")[-1].rstrip(">") in COLLEAGUES for a in i.meta["to"])]
    colleague = [i for i in sent if any(a.split("<")[-1].rstrip(">") in COLLEAGUES for a in i.meta["to"])]
    assert len(external) >= 12 and len(colleague) >= 8
    for i in external:
        own = i.body.split("\n\nOn ")[0]
        assert own.startswith("Hi ") and " —" in own.splitlines()[0], i.title
        assert "Best,\nMaya" in own and "!" not in own, i.title
    for i in colleague:
        assert re.match(r"^[A-Z][a-z]+ —\n", i.body), i.title
        assert i.body.rstrip().endswith("– M"), i.title
    mine = [ln[4:] for i in items if i.kind == "message" for ln in i.body.splitlines() if ln.startswith("Me: ")]
    assert len(mine) >= 40
    assert all(ln == ln.lower() for ln in mine)
    assert not any(ln.endswith(".") for ln in mine)
    assert not any("😂" in ln for ln in mine)
    # emoji habits per recipient
    by_chat = {}
    for i in items:
        if i.kind == "message":
            by_chat.setdefault(i.title, []).extend(ln for ln in i.body.splitlines() if ln.startswith("Me: "))
    assert any("🧗‍♀️" in ln for ln in by_chat["Nina Shah"])
    assert not any("❤️" in ln for ln in by_chat["Jordan Lee"] + by_chat["Aisha Patel"] + by_chat["Nina Shah"])
    assert not any("👍" in ln for ln in by_chat["Alex Rivera"] + by_chat["Mom"] + by_chat["Lily Chen"])
    assert any("❤️" in ln for ln in by_chat["Alex Rivera"])


def test_timeline_is_relative_to_now():
    b = Builder(NOW)
    assert b.day(b.OUT).weekday() == 1 and 1 < b.OUT <= 8      # Tuesday of next week
    items = demo.items()
    united = next(i for i in items if i.ext_id.startswith("demo.united-conf"))
    assert b.shorty(b.OUT) in united.body and b.shorty(b.RET) in united.body
    tomorrow = [i for i in items if i.kind == "event" and b.at(1, 0) <= i.ts < b.at(2, 0)]
    assert any(a["email"].endswith("northwindhealth.com") for e in tomorrow for a in e.meta["attendees"])
    received = [i for i in items if i.kind == "email" and not i.meta["from_me"]]
    assert all(i.ts < NOW for i in received)


def test_profile_facts_and_manage_urls():
    f = demo.profile_facts()
    for k in ("name", "email", "phone", "address", "city", "state", "zip", "company", "job_title"):
        assert f[k]
    assert f["email"] == WORK and f["personal_email"] == PERSONAL
    assert {"Netflix", "Headspace", "Ironworks Climbing"} <= set(demo.manage_urls)
    assert "voice" in demo.PERSONA


def test_connector_ingest_is_idempotent():
    assert registry()["demo"].check()[0]
    r1 = ingest(["demo"])["demo"]
    assert r1["status"] == "ok" and r1["new"] == len(demo.items())
    r2 = ingest(["demo"])["demo"]
    assert r2["new"] == 0 and r2["updated"] == 0
    assert store.source_state("demo")["cursor"].startswith(demo.VERSION)


def test_later_day_updates_in_place(monkeypatch):
    ingest(["demo"])
    n = store.one("SELECT COUNT(*) n FROM items")["n"]
    monkeypatch.setenv("SENTIENT_NOW", str(NOW + 86400))
    r = ingest(["demo"])["demo"]
    assert r["new"] == 0 and r["updated"] > 0
    assert store.one("SELECT COUNT(*) n FROM items")["n"] == n
