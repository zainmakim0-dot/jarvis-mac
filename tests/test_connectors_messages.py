import json
import os
from datetime import datetime, timedelta

import pytest

from sentient import connectors, store
from sentient.connectors import messages
from sentient.connectors._util import apple_to_unix
from sentient.connectors.messages import Contacts, MessagesConnector, decode_attributed_body

from test_connectors_fixtures import NOW, add_chat_message, build_addressbook, build_chat_db, typedstream

SINCE = NOW - 180 * 86400
TODAY = datetime.fromtimestamp(NOW).strftime("%Y-%m-%d")
YESTERDAY = (datetime.fromtimestamp(NOW) - timedelta(days=1)).strftime("%Y-%m-%d")


@pytest.fixture
def chat(tmp_path):
    db = tmp_path / "chat.db"
    build_chat_db(db)
    build_addressbook(tmp_path / "AddressBook")
    return MessagesConnector(db_path=db, addressbook_dir=tmp_path / "AddressBook")


# ---------------------------------------------------------------- decoder

@pytest.mark.parametrize("text", ["hi", "Yes! 7pm at Nopa 🍝", "x" * 127, "y" * 128, "é" * 300, "z" * 70_000,
                                  "line one\nline two"])
def test_decode_attributed_body_roundtrip(text):
    assert decode_attributed_body(typedstream(text)) == text


def test_decode_attributed_body_garbage():
    assert decode_attributed_body(None) is None
    assert decode_attributed_body(b"") is None
    assert decode_attributed_body(b"\x04\x0bstreamtyped nothing here") is None
    # truncated blob: returns what's there rather than raising
    blob = typedstream("hello world")[:-60]
    assert decode_attributed_body(blob).startswith("hello")


def test_apple_epoch_seconds_and_nanos():
    assert apple_to_unix(0) == 978307200
    assert apple_to_unix(700_000_000) == 978307200 + 700_000_000
    assert abs(apple_to_unix(700_000_000 * 10**9) - (978307200 + 700_000_000)) < 1e-3


def test_contacts_lookup(tmp_path):
    build_addressbook(tmp_path / "AB")
    c = Contacts(tmp_path / "AB")
    assert c.name("+14155550123") == "Jamie Rivera"
    assert c.name("+1 (415) 555-0123") == "Jamie Rivera"
    assert c.name("bob@icloud.com") == "Bob"
    assert c.name("+19999999999") is None and c.name(None) is None


# ---------------------------------------------------------------- connector

def test_check(chat, tmp_path):
    assert chat.check() == (True, "ok")
    ok, why = MessagesConnector(db_path=tmp_path / "missing.db").check()
    assert not ok and "not found" in why


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_check_denied_mentions_full_disk_access(tmp_path):
    d = tmp_path / "Messages"
    d.mkdir()
    build_chat_db(d / "chat.db")
    os.chmod(d / "chat.db", 0)
    try:
        ok, why = MessagesConnector(db_path=d / "chat.db").check()
    finally:
        os.chmod(d / "chat.db", 0o644)
    assert not ok and "Full Disk Access" in why


def test_fetch_groups_by_chat_and_day(chat):
    items = {i.ext_id: i for i in chat.fetch(None, SINCE)}
    assert set(items) == {f"iMessage;-;+14155550123:{YESTERDAY}", f"iMessage;-;+14155550123:{TODAY}",
                          f"iMessage;+;chat123456:{TODAY}"}
    y = items[f"iMessage;-;+14155550123:{YESTERDAY}"]
    assert y.kind == "message" and y.source == "messages"
    assert y.body == "Jamie Rivera: Are we still on for dinner tonight?\nMe: Yes! 7pm at Nopa 🍝"  # tapback dropped
    assert y.title == "Jamie Rivera"
    assert y.author == "Jamie Rivera <+14155550123>"
    assert y.meta["from_me"] == 1 and y.meta["service"] == "iMessage"
    assert y.meta["handles"] == ["+14155550123"] and y.meta["chat"] == "Jamie Rivera"
    assert y.url == "imessage:+14155550123"
    t = items[f"iMessage;-;+14155550123:{TODAY}"]
    assert t.body.startswith("Jamie Rivera: This is a long message") and t.meta["from_me"] == 0  # 0x81 form
    g = items[f"iMessage;+;chat123456:{TODAY}"]
    assert g.title == "Weekend crew" and g.author is None
    assert g.body == "Bob: Who's driving Saturday?\nMe: I can drive"                 # system row dropped
    assert sorted(g.participants) == ["+14155550123", "bob@icloud.com"]
    assert json.loads(chat.new_cursor)["rowid"] == 8


def test_new_message_rebuilds_that_day(chat, tmp_path):
    list(chat.fetch(None, SINCE))
    cur = chat.new_cursor
    assert list(chat.fetch(cur, SINCE)) == []
    add_chat_message(tmp_path / "chat.db", 2, 0, "See you at 10", NOW + 60, from_me=1)
    items = list(chat.fetch(chat.new_cursor, SINCE))
    assert len(items) == 1
    assert items[0].ext_id == f"iMessage;+;chat123456:{TODAY}"
    assert items[0].body.endswith("Me: I can drive\nMe: See you at 10") and items[0].meta["from_me"] == 2


def test_per_run_cap_resumes(chat):
    c = MessagesConnector(db_path=chat.db_path, addressbook_dir=chat.addressbook_dir, per_run=2)
    seen, cursor = {}, None
    for _ in range(10):
        for i in c.fetch(cursor, SINCE):
            seen[i.ext_id] = i
        cursor = c.new_cursor
    assert len(seen) == 3


def test_ingest_end_to_end(tmp_path, monkeypatch):
    build_chat_db(tmp_path / "chat.db")
    build_addressbook(tmp_path / "AB")
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    monkeypatch.setattr(messages, "CHAT_DB", tmp_path / "chat.db")
    monkeypatch.setattr(messages, "ADDRESSBOOK_DIR", tmp_path / "AB")
    r = connectors.ingest(["messages"])
    assert r["messages"] == {"new": 3, "updated": 0, "status": "ok", "detail": "3 items"}
    add_chat_message(tmp_path / "chat.db", 1, 1, "running 5 min late", NOW + 120)
    r = connectors.ingest(["messages"])
    assert r["messages"]["new"] == 0 and r["messages"]["updated"] == 1
    row = store.one("SELECT * FROM items WHERE ext_id=?", (f"iMessage;-;+14155550123:{TODAY}",))
    assert row["body"].endswith("Jamie Rivera: running 5 min late")


def test_ingest_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(messages, "CHAT_DB", tmp_path / "nope.db")
    r = connectors.ingest(["messages"])
    assert r["messages"]["status"] == "unavailable"
