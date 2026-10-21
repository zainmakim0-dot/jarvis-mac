"""extract_pending bookkeeping: idempotent, re-extracts changed items, dedupes, links trips."""
from datetime import datetime

import pytest

from sentient import store
from sentient.intel import extract as X

T = datetime(2026, 10, 10, 9, 0).timestamp()

UNITED = ("Confirmation number: K7XQ2M\n\nUA 1542\nTue, Oct 27, 2026\nDepart 7:05 AM San Francisco (SFO)\n"
          "Arrive 3:41 PM New York (JFK)\n\nUA 2291\nFri, Oct 30, 2026\nDepart 6:15 PM New York (JFK)\n"
          "Arrive 9:48 PM San Francisco (SFO)\n\nTotal charged: $512.40")


@pytest.fixture(autouse=True)
def _llm(fake_llm):
    return fake_llm


def email(ext, title, body, author, ts=T, to="me@gmail.com", from_me=False):
    meta = {"from_me": from_me, "account": to, "to": [to], "mailbox": "Sent" if from_me else "INBOX"}
    return store.upsert_item(store.Item("mail", ext, "email", title, body, ts, author, [to], None, meta))[0]


def test_idempotent_and_marks_everything():
    email("a", "Your trip confirmation", UNITED, "United Airlines <unitedairlines@united.com>")
    email("b", "hello", "Just saying hi, nothing to extract here.", "Pat Doe <pat@x.com>")
    store.upsert_item(store.Item("notes", "n1", "note", "Groceries", "milk\neggs", T, meta={"folder": "Notes"}))
    assert X.extract_pending() == 3
    n1 = store.one("SELECT COUNT(*) n FROM extractions")["n"]
    assert n1 >= 3   # 2 flights + receipt
    assert store.one("SELECT COUNT(*) n FROM items WHERE extracted_at IS NULL")["n"] == 0
    assert X.extract_pending() == 0
    assert store.one("SELECT COUNT(*) n FROM extractions")["n"] == n1


def test_changed_item_is_re_extracted():
    email("a", "Your Netflix receipt", "Amount charged: $15.49\nNext billing date: November 2, 2026",
          "Netflix <info@account.netflix.com>")
    X.extract_pending()
    assert [e["data"]["amount"] for e in store.extractions("subscription")] == [15.49]
    email("a", "Your Netflix receipt", "Amount charged: $17.99\nNext billing date: November 2, 2026",
          "Netflix <info@account.netflix.com>")
    assert X.extract_pending() == 1
    assert [e["data"]["amount"] for e in store.extractions("subscription")] == [17.99]


def test_limit():
    for i in range(5):
        email(f"x{i}", "hi", "nothing", "Pat Doe <pat@x.com>", ts=T + i)
    assert X.extract_pending(limit=2) == 2
    assert X.extract_pending() == 3


def test_same_flight_in_two_emails_is_one_extraction():
    email("a", "Your trip confirmation", UNITED, "United Airlines <unitedairlines@united.com>")
    email("b", "Fwd: Your trip confirmation", UNITED, "United Airlines <unitedairlines@united.com>", ts=T + 60)
    X.extract_pending()
    assert sorted(e["data"]["flight_number"] for e in store.extractions("flight")) == ["UA 1542", "UA 2291"]


def test_receipts_join_trip_and_work_context_makes_them_business():
    # the user's own sent mail tells us which address is work
    email("s", "hi", "Hi Tom —\n\nSee you there.\n\nBest,\nMe", "Me Person <me@acme.io>", to="tom@client.com", from_me=True)
    email("a", "Your trip confirmation", UNITED, "United Airlines <unitedairlines@united.com>", to="me@acme.io")
    email("u", "Your trip with Uber", "Thanks for riding\nTotal $52.10", "Uber Receipts <noreply@uber.com>",
          ts=datetime(2026, 10, 28, 8, 0).timestamp())
    email("l", "Your ride", "Thanks for riding\nTotal charged: $11.00", "Lyft <no-reply@lyftmail.com>",
          ts=datetime(2026, 11, 5, 8, 0).timestamp())
    X.extract_pending()
    rec = {e["data"]["merchant"]: e["data"] for e in store.extractions("receipt")}
    key = "trip:new-york:2026-10-27"
    assert rec["Uber"]["trip_key"] == key and rec["Uber"]["business"] and rec["Uber"]["business_reasons"] == ["work_trip"]
    assert rec["United Airlines"]["trip_key"] == key and set(rec["United Airlines"]["business_reasons"]) == {"work_account", "work_trip"}
    assert "trip_key" not in rec["Lyft"] and rec["Lyft"]["business"] is False
    [trip] = X.trip_windows()
    assert trip["key"] == key and trip["work"] and trip["start"] == "2026-10-27" and trip["end"] == "2026-10-30"


def test_personal_trip_receipts_are_not_business():
    email("a", "Your trip confirmation", UNITED, "United Airlines <unitedairlines@united.com>", to="me@gmail.com")
    email("u", "Your trip with Uber", "Thanks for riding\nTotal $52.10", "Uber Receipts <noreply@uber.com>",
          ts=datetime(2026, 10, 28, 8, 0).timestamp())
    X.extract_pending()
    uber = next(e["data"] for e in store.extractions("receipt") if e["data"]["merchant"] == "Uber")
    assert uber["trip_key"] == "trip:new-york:2026-10-27" and uber["business"] is False


def test_meeting_from_event_marks_external_attendees():
    email("s", "hi", "Hi —\n\nok\n\nBest,\nMe", "Me Person <me@acme.io>", to="x@y.com", from_me=True)
    start = datetime(2026, 10, 22, 10, 0).timestamp()
    store.upsert_item(store.Item("calendar", "e1", "event", "Pilot review", "", start, None,
                                 ["me@acme.io", "pat@acme.io", "priya@client.com"], None,
                                 {"end": start + 2700, "location": "Zoom", "calendar": "me@acme.io", "all_day": False,
                                  "attendees": [{"name": "Me Person", "email": "me@acme.io"},
                                                {"name": "Pat", "email": "pat@acme.io"},
                                                {"name": "Priya", "email": "priya@client.com"}]}))
    X.extract_pending()
    [m] = store.extractions("meeting")
    assert m["ts"] == start
    assert m["data"]["external"] == [{"name": "Priya", "email": "priya@client.com"}]
    assert len(m["data"]["attendees"]) == 2 and m["data"]["end"] == "2026-10-22T10:45"
