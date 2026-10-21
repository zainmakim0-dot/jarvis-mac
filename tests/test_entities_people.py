from datetime import datetime

import pytest

from sentient import store
from sentient.connectors import ingest
from sentient.intel import entities as E

T = datetime(2026, 10, 10, 9, 0).timestamp()


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(datetime(2026, 10, 21, 17, 30).timestamp()))


def email(ext, author, to, body="Hi", title="hello", ts=T, from_me=False, cc=()):
    from email.utils import parseaddr
    parts = [parseaddr(a)[1].lower() for a in [author, *to, *cc]]
    store.upsert_item(store.Item("mail", ext, "email", title, body, ts, author, parts, None,
                                 {"from_me": from_me, "to": list(to), "cc": list(cc),
                                  "mailbox": "Sent" if from_me else "INBOX", "account": "me@acme.io"}))


def chat(ext, title, handle, lines, ts=T):
    store.upsert_item(store.Item("messages", ext, "message", title, "\n".join(lines), ts, f"{title} <{handle}>",
                                 [handle], None, {"chat": title, "handles": [handle], "group": False,
                                                  "from_me": sum(ln.startswith("Me:") for ln in lines)}))


def ents():
    return {r["key"]: r for r in store.rows("SELECT * FROM entities WHERE kind='person'")}


def test_name_email_and_handle_merge_into_one_person():
    email("s1", "Me Person <me@acme.io>", ["Nina Shah <nina@gmail.com>"], from_me=True)
    chat("c1", "Nina Shah", "+15105550195", ["Nina Shah: climbing?", "Me: yes 🧗‍♀️"])
    email("r1", "Nina Shah <nina@gmail.com>", ["Me Person <me@acme.io>"], title="Bishop?", ts=T + 10)
    E.update_entities()
    e = ents()
    assert set(e) == {"nina@gmail.com"}
    nina = e["nina@gmail.com"]
    assert nina["name"] == "Nina Shah"
    assert nina["meta"]["handles"] == ["+15105550195"] and nina["meta"]["channels"] == {"email": 2, "message": 1}
    assert nina["meta"]["to_count"] == 2
    assert store.one("SELECT COUNT(*) n FROM mentions WHERE entity_id=?", (nina["id"],))["n"] == 3


def test_merge_later_replaces_name_keyed_entity():
    chat("c1", "Jordan Lee", "+14155550123", ["Jordan Lee: standup?", "Me: yep"])
    E.update_entities()
    assert set(ents()) == {"jordan lee"}
    email("r1", "Jordan Lee <jordan@acme.io>", ["Me Person <me@acme.io>"])
    E.update_entities()
    e = ents()
    assert set(e) == {"jordan@acme.io"} and e["jordan@acme.io"]["meta"]["handles"] == ["+14155550123"]


def test_automated_senders_newsletters_and_me_are_not_people():
    email("s1", "Me Person <me@acme.io>", ["Pat Doe <pat@client.com>"], from_me=True)
    email("n1", "Uber Receipts <noreply@uber.com>", ["me@acme.io"], body="Total $10")
    email("n2", "Second Order <secondorder@substack.com>", ["me@acme.io"], body="Read on. Unsubscribe")
    email("n3", "Ann Letter <ann@newsy.co>", ["me@acme.io"], body="This week... Unsubscribe")
    email("n4", "Karen Liu via Docusign <dse_na2@docusign.net>", ["me@acme.io"], body="Please sign")
    email("n5", "Acme Team <team@acme.io>", ["me@acme.io"], body="All hands")
    E.update_entities()
    names = {r["name"] for r in ents().values()}
    assert names == {"Pat Doe", "Karen Liu"}


def test_attendees_titles_mentions_and_next_event():
    email("r1", "Priya Raman <priya@northwind.com>", ["Me Person <me@acme.io>"],
          body="Thanks!\n\nPriya\n\nPriya Raman\nVP Operations, Northwind Health")
    store.upsert_item(store.Item("notes", "n1", "note", "notes", "Talked to Priya Raman about rollout", T, meta={}))
    start = datetime(2026, 10, 22, 10, 0).timestamp()
    store.upsert_item(store.Item("calendar", "e1", "event", "Pilot review", "", start, None, ["priya@northwind.com"],
                                 None, {"attendees": [{"name": "Priya Raman", "email": "priya@northwind.com"}],
                                        "end": start + 1800, "calendar": "me@acme.io"}))
    E.update_entities()
    p = ents()["priya@northwind.com"]
    assert p["meta"]["title"] == "VP Operations, Northwind Health" and p["meta"]["org"] == "Northwind Health"
    assert p["meta"]["next_event"]["title"] == "Pilot review"
    assert p["last_seen"] == T                        # the future event doesn't count as "seen"
    assert p["meta"]["mentioned_in"] == 1
    org = store.one("SELECT * FROM entities WHERE kind='org'")
    assert org["name"] == "Northwind Health" and org["meta"]["people"] == ["Priya Raman"]


def test_demo_people():
    ingest(["demo"])
    n = E.update_entities()
    e = ents()
    assert n >= 18
    for key in ("jordan@tessellate.io", "priya.raman@northwindhealth.com", "sam@halyard.vc", "tbecker@meridianfreight.com",
                "nina.shah.climbs@gmail.com", "lily.chen.bk@gmail.com", "alex rivera", "mom"):
        assert key in e, key
    assert e["nina.shah.climbs@gmail.com"]["meta"]["handles"] == ["+15105550195"]
    assert e["jordan@tessellate.io"]["meta"]["channels"]["message"] >= 4
    assert not any("maya" in k for k in e)
    assert not any(k.endswith(("netflix.com", "uber.com", "substack.com")) for k in e)
    assert E.update_entities() == n                   # stable on re-run
