"""A small, hand-built knowledge base shared by the intel/overnight tests (no demo dataset needed).

NOW is Wednesday 2026-10-21 09:00 local time. `build_kb()` returns {name: item_id}.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from sentient import store

NOW = datetime(2026, 10, 21, 9, 0).timestamp()


def at(y, mo, d, h=9, mi=0) -> float:
    return datetime(y, mo, d, h, mi).timestamp()


def email(ext, title, body, ts, author, to=None, from_me=False, **meta):
    m = {"mailbox": "Sent" if from_me else "INBOX", "to": to or [], "message_id": ext, "from_me": from_me, **meta}
    return store.Item("demo", ext, "email", title, body, ts, author, [author] + (to or []), f"message://{ext}", m)


def build_kb() -> dict:
    ids = {}

    def put(name, item):
        ids[name], _ = store.upsert_item(item)
        return ids[name]

    store.set_profile("name", "Alex Rivera")
    store.set_profile("email", "alex@northwind.io")
    me = "Alex Rivera <alex@northwind.io>"
    dana = "Dana Whitfield <dana@acme.com>"

    # --- meeting thread + commitment
    put("dana_thread", email("m1", "Q4 proposal — next steps",
                             "Hi Alex,\n\nThanks for the call. Could you send the revised proposal with the new pricing "
                             "tiers before our review on Thursday? Our CFO wants to see the volume discount.\n\nDana",
                             at(2026, 10, 19, 14), dana, ["alex@northwind.io"]))
    put("my_reply", email("m2", "Re: Q4 proposal — next steps",
                          "Thanks Dana — I'll send the revised proposal by Friday.\n\nAlex",
                          at(2026, 10, 19, 16), me, ["dana@acme.com"], from_me=True))
    store.add_extraction(ids["my_reply"], "task", {"text": "send the revised proposal", "due": "2026-10-23",
                                                   "from": "Dana Whitfield"}, at(2026, 10, 23, 0))
    put("acme_review", store.Item(
        "demo", "e1", "event", "Acme Q4 proposal review", "Walk through pricing tiers and rollout plan",
        at(2026, 10, 22, 10), None, ["dana@acme.com", "sam@northwind.io"], None,
        {"end": at(2026, 10, 22, 11), "location": "Zoom", "calendar": "Work", "all_day": False,
         "notes": "Pricing tiers\nRollout plan\nVolume discount",
         "attendees": [{"name": "Alex Rivera", "email": "alex@northwind.io"},
                       {"name": "Dana Whitfield", "email": "dana@acme.com"},
                       {"name": "Sam Lee", "email": "sam@northwind.io"}]}))
    put("team_sync", store.Item(
        "demo", "e2", "event", "Team sync", "", at(2026, 10, 22, 15), None, ["sam@northwind.io"], None,
        {"end": at(2026, 10, 22, 15, 30), "all_day": False,
         "attendees": [{"name": "Sam Lee", "email": "sam@northwind.io"}]}))
    put("lunch", store.Item("demo", "e3", "event", "Lunch", "", at(2026, 10, 21, 12), None, [], None,
                            {"end": at(2026, 10, 21, 13), "all_day": False, "attendees": []}))
    put("acme_note", store.Item("demo", "n1", "note", "Acme proposal notes",
                                "Acme wants three pricing tiers. Volume discount 12% above 500 seats. "
                                "Rollout plan: pilot in November.", at(2026, 10, 15), None, [], None, {"folder": "Work"}))

    # --- subscriptions
    put("netflix_old", email("s1", "Your Netflix membership", "Your plan renews on September 24 for $15.49.",
                             at(2026, 9, 21), "Netflix <info@netflix.com>", ["alex@northwind.io"]))
    store.add_extraction(ids["netflix_old"], "subscription",
                         {"service": "Netflix", "amount": 15.49, "currency": "USD", "period": "monthly",
                          "renews_on": "2026-09-24"}, at(2026, 9, 24, 0))
    put("netflix_new", email("s2", "Netflix: your price is changing",
                             "Starting with your next bill on October 24, your Premium plan will be $22.99/month.",
                             at(2026, 10, 19), "Netflix <info@netflix.com>", ["alex@northwind.io"]))
    store.add_extraction(ids["netflix_new"], "subscription",
                         {"service": "Netflix", "amount": 22.99, "currency": "USD", "period": "monthly",
                          "renews_on": "2026-10-24", "manage_url": "https://www.netflix.com/account"},
                         at(2026, 10, 24, 0))
    put("netflix_chat", store.Item("demo", "c1", "message", "Jordan", "Jordan: did you finish that Netflix show?\n"
                                   "Me: two episodes left", at(2026, 10, 10), None, ["+15551234"], None,
                                   {"chat": "Jordan", "from_me": 1}))
    put("spotify", email("s3", "Spotify Premium receipt", "Your Spotify Premium renews on October 30 for $10.99.",
                         at(2026, 10, 1), "Spotify <no-reply@spotify.com>", ["alex@northwind.io"]))
    store.add_extraction(ids["spotify"], "subscription",
                         {"service": "Spotify", "amount": 10.99, "currency": "USD", "period": "monthly",
                          "renews_on": "2026-10-30"}, at(2026, 10, 30, 0))
    put("spotify_note", store.Item("demo", "n2", "note", "Running playlist", "Make a Spotify playlist for the 10k",
                                   at(2026, 10, 5), None, [], None, {"folder": "Personal"}))
    put("masterclass", email("s4", "MasterClass annual renewal", "Your annual membership renews on November 1 for $120.",
                             at(2026, 10, 2), "MasterClass <hello@masterclass.com>", ["alex@northwind.io"]))
    store.add_extraction(ids["masterclass"], "subscription",
                         {"service": "MasterClass", "amount": 120, "currency": "USD", "period": "yearly",
                          "renews_on": "2026-11-01"}, at(2026, 11, 1, 0))
    put("hulu", email("s5", "Hulu", "Renews December 15.", at(2026, 10, 3), "Hulu <hulu@hulu.com>"))
    store.add_extraction(ids["hulu"], "subscription", {"service": "Hulu", "amount": 7.99, "renews_on": "2026-12-15"},
                         at(2026, 12, 15, 0))

    # --- trip next week: flights + 2 of 3 hotel nights, no car
    put("flight_conf", email("t1", "Your United trip to Boston: UA1542 / UA1543",
                             "Confirmation K9X2LM. UA 1542 SFO to BOS Tue Oct 27 8:05 AM, arrives 4:40 PM. "
                             "Return UA 1543 BOS to SFO Fri Oct 30 6:00 PM.", at(2026, 10, 12),
                             "United Airlines <notifications@united.com>", ["alex@northwind.io"]))
    store.add_extraction(ids["flight_conf"], "flight",
                         {"airline": "United", "flight_number": "UA 1542", "from": "SFO", "to": "BOS",
                          "depart": "2026-10-27T08:05", "arrive": "2026-10-27T16:40", "confirmation": "K9X2LM"},
                         at(2026, 10, 27, 8, 5))
    store.add_extraction(ids["flight_conf"], "flight",
                         {"airline": "United", "flight_number": "UA 1543", "from": "BOS", "to": "SFO",
                          "depart": "2026-10-30T18:00", "arrive": "2026-10-30T21:30", "confirmation": "K9X2LM"},
                         at(2026, 10, 30, 18))
    put("hotel_conf", email("t2", "Reservation confirmed: The Langham, Boston",
                            "Check-in Tue Oct 27, check-out Thu Oct 29. Confirmation 88123.", at(2026, 10, 13),
                            "The Langham <reservations@langhamhotels.com>", ["alex@northwind.io"]))
    store.add_extraction(ids["hotel_conf"], "hotel",
                         {"name": "The Langham", "address": "250 Franklin St, Boston, MA 02110",
                          "check_in": "2026-10-27", "check_out": "2026-10-29", "confirmation": "88123"},
                         at(2026, 10, 27, 0))

    # --- receipts from a past business trip + a personal one
    for name, merchant, amount, day, cat, biz in (("r_uber", "Uber", 48.20, 6, "transport", True),
                                                  ("r_hotel", "Hyatt Chicago", 612.00, 7, "lodging", True),
                                                  ("r_dinner", "Alinea", 86.40, 7, "meals", True),
                                                  ("r_grocery", "Whole Foods", 54.10, 8, "groceries", False)):
        put(name, email(f"rc-{name}", f"Your receipt from {merchant}", f"Total ${amount:.2f}", at(2026, 10, day, 20),
                        f"{merchant} <receipts@{merchant.split()[0].lower()}.com>", ["alex@northwind.io"]))
        store.add_extraction(ids[name], "receipt",
                             {"merchant": merchant, "amount": amount, "currency": "USD", "date": f"2026-10-0{day}",
                              "category": cat, "business": biz, "trip_key": "trip:chicago:2026-10-06" if biz else None},
                             at(2026, 10, day, 0))

    # --- digest material
    put("bill", email("d1", "Your PG&E bill is ready", "Amount due: $84.12. Payment due on October 23.",
                      at(2026, 10, 20, 7), "PG&E <billing@pge.com>", ["alex@northwind.io"]))
    put("docusign", email("d2", "Please sign: Lease renewal 2027", "Jamie sent you a document to review and sign "
                          "via DocuSign.", at(2026, 10, 20, 18), "DocuSign <dse@docusign.net>", ["alex@northwind.io"]))
    put("package", email("d3", "Your package is out for delivery", "Your order #1129 is out for delivery today.",
                         at(2026, 10, 21, 7), "Amazon <shipment-tracking@amazon.com>", ["alex@northwind.io"]))
    put("newsletter", email("x1", "This week in tech", "Ten stories... unsubscribe here", at(2026, 10, 21, 6),
                            "Tech Weekly <news@techweekly.com>", ["alex@northwind.io"]))
    put("friend", email("x2", "Dinner Saturday?", "Hey! Are you free for dinner Saturday? — Priya",
                        at(2026, 10, 20, 21), "Priya Shah <priya@gmail.com>", ["alex@northwind.io"]))
    # mark everything as extracted (the extractor is someone else's; we only need its output)
    from sentient import db
    db.get().execute("UPDATE items SET extracted_at=?", (NOW,))
    db.get().commit()
    return ids


@pytest.fixture
def kb(monkeypatch, fake_llm):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    ids = build_kb()
    from sentient.intel import index
    index.index_pending()
    return ids


def test_kb_builds(kb):
    assert store.one("SELECT COUNT(*) n FROM items")["n"] == len(kb)
    assert store.one("SELECT COUNT(*) n FROM items WHERE indexed_at IS NULL")["n"] == 0
