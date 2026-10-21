from datetime import date
from pathlib import Path

from sentient import config, store
from sentient.intel import prep, sidekick
from test_intel_kb import NOW, at, email, kb  # noqa: F401


def by_kind(kind):
    return [c for c in store.cards() if c["kind"] == kind]


def card(key):
    return store.one("SELECT * FROM cards WHERE dedupe_key=?", (key,))


def test_all_card_kinds(kb):
    ids = sidekick.run_detectors()
    assert ids
    assert {c["kind"] for c in store.cards()} == {"subscription", "meeting_prep", "travel", "expense", "task", "digest"}


def test_subscriptions_priorities_and_actions(kb):
    sidekick.run_detectors()
    subs = {c["dedupe_key"]: c for c in by_kind("subscription")}
    assert set(subs) == {"sub:netflix:2026-10-24", "sub:spotify:2026-10-30", "sub:masterclass:2026-11-01"}
    nf = subs["sub:netflix:2026-10-24"]
    assert nf["priority"] == 1                      # price went up vs the earlier notice
    assert "$22.99" in nf["title"] and "$15.49" in nf["summary"]
    assert nf["actions"][0] == {"label": "Cancel for me", "type": "task",
                                "task": {"kind": "cancel_subscription", "title": "Cancel Netflix",
                                         "params": {"service": "Netflix",
                                                    "manage_url": "https://www.netflix.com/account"}}}
    assert nf["actions"][1] == {"label": "Keep", "type": "dismiss"}
    assert subs["sub:masterclass:2026-11-01"]["priority"] == 1   # no other mention in 60 days
    assert "don't seem to use it" in subs["sub:masterclass:2026-11-01"]["summary"]
    assert subs["sub:spotify:2026-10-30"]["priority"] == 2       # mentioned in a note; 9 days out
    assert nf["due_ts"] == at(2026, 10, 24, 0)


def test_subscription_within_three_days_is_urgent(kb, monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(at(2026, 10, 28, 9)))
    sidekick.run_detectors()
    assert card("sub:spotify:2026-10-30")["priority"] == 1


def test_workflow_params_match(kb):
    from sentient.agent.workflows import WORKFLOWS
    sidekick.run_detectors()
    for c in store.cards():
        for a in c["actions"]:
            assert a["type"] in ("task", "open", "dismiss", "ask")
            if a["type"] == "task":
                assert a["task"]["kind"] in WORKFLOWS
                assert set(a["task"]["params"]) <= set(WORKFLOWS[a["task"]["kind"]]["params"])
            if a["type"] == "open":
                assert a["url"]
            if a["type"] == "ask":
                assert a["question"].endswith("?")


def test_dedupe_stable_and_dismissed_stays_dismissed(kb):
    first = sidekick.run_detectors()
    n = store.one("SELECT COUNT(*) n FROM cards")["n"]
    nf = card("sub:netflix:2026-10-24")
    store.set_card_status(nf["id"], "dismissed")
    second = sidekick.run_detectors()
    assert set(second) == set(first)
    assert store.one("SELECT COUNT(*) n FROM cards")["n"] == n
    assert card("sub:netflix:2026-10-24")["status"] == "dismissed"
    assert nf["id"] not in [c["id"] for c in store.cards()]
    # the expense report isn't compiled twice
    assert len(store.tasks()) == 1


def test_past_things_are_marked_done(kb, monkeypatch):
    sidekick.run_detectors()
    assert card("sub:netflix:2026-10-24")["status"] == "new"
    mid = card(f"meeting:{kb['acme_review']}")
    assert mid["status"] == "new"
    monkeypatch.setenv("SENTIENT_NOW", str(at(2026, 10, 25, 9)))
    sidekick.run_detectors()
    assert card("sub:netflix:2026-10-24")["status"] == "done"
    assert card(f"meeting:{kb['acme_review']}")["status"] == "done"
    assert card("sub:spotify:2026-10-30")["status"] == "new"
    monkeypatch.setenv("SENTIENT_NOW", str(at(2026, 11, 2, 9)))
    sidekick.run_detectors()
    assert [c for c in by_kind("travel")] == []


def test_meeting_prep_card(kb):
    sidekick.run_detectors()
    cards = by_kind("meeting_prep")
    assert [c["dedupe_key"] for c in cards] == [f"meeting:{kb['acme_review']}"]   # not "Team sync", not "Lunch"
    c = cards[0]
    assert c["priority"] == 1
    assert "Dana Whitfield" in c["body_md"] and "Suggested agenda" in c["body_md"]
    assert c["actions"][0]["label"] == "Open brief" and c["actions"][0]["type"] == "open"
    p = Path(c["actions"][0]["url"])
    assert p.exists() and p.parent == config.artifacts_dir() / "briefs"
    assert "<h1>Acme Q4 proposal review</h1>" in p.read_text()


def test_internal_meeting_with_real_topic_gets_prep(kb):
    store.upsert_item(store.Item("demo", "e9", "event", "Q4 hiring plan", "", at(2026, 10, 21, 16), None, [], None,
                                 {"end": at(2026, 10, 21, 17), "attendees": [{"name": "Sam Lee",
                                                                              "email": "sam@northwind.io"}]}))
    sidekick.run_detectors()
    titles = [c["title"] for c in by_kind("meeting_prep")]
    assert any("Q4 hiring plan" in t for t in titles)
    assert next(c for c in by_kind("meeting_prep") if "hiring" in c["title"])["priority"] == 2


def test_travel_card_flags_gaps(kb):
    sidekick.run_detectors()
    [t] = by_kind("travel")
    assert t["dedupe_key"] == prep._trip_key("BOS", date(2026, 10, 27))
    assert t["dedupe_key"].startswith("trip:") and t["dedupe_key"].endswith(":2026-10-27")
    assert t["title"] == "Trip to Boston, Oct 27–30"
    assert "no hotel for the night of Thu Oct 29" in t["summary"]
    assert "no ride booked from BOS" in t["summary"]
    labels = [a["label"] for a in t["actions"]]
    assert labels[:2] == ["Build itinerary", "Find a hotel"]
    it = t["actions"][0]
    assert it["type"] == "open" and Path(it["url"]).exists() and "itineraries" in it["url"]
    book = t["actions"][1]["task"]
    assert book["kind"] == "book_travel"
    assert book["params"]["destination"] == "Boston"
    assert (book["params"]["check_in"], book["params"]["check_out"]) == ("2026-10-29", "2026-10-30")
    assert "booking.com" in book["params"]["url"] and book["params"]["notes"]


def test_fully_booked_trip_has_no_gaps(kb):
    hid = kb["hotel_conf"]
    store.add_extraction(hid, "hotel", {"name": "The Langham", "check_in": "2026-10-29", "check_out": "2026-10-30",
                                        "confirmation": "88124"}, at(2026, 10, 29, 0))
    store.add_extraction(hid, "car", {"company": "Hertz", "pickup": "2026-10-27T17:00",
                                      "dropoff": "2026-10-30T15:00", "location": "BOS"}, at(2026, 10, 27, 17))
    sidekick.run_detectors()
    [t] = by_kind("travel")
    assert "Everything's booked" in t["summary"]
    assert [a["label"] for a in t["actions"]] == ["Build itinerary"]


def test_expense_card_and_task(kb):
    sidekick.run_detectors()
    [c] = by_kind("expense")
    [task] = store.tasks()
    assert c["dedupe_key"] == f"expense:task:{task['id']}"
    assert "$746.60" in c["title"] and "3 receipts" in c["title"]
    assert c["actions"][0]["type"] == "open" and c["actions"][0]["url"].endswith(".html")
    assert task["kind"] == "expense_report" and task["status"] == "awaiting_approval"
    # once the report is filed, the card is done and nothing is recompiled
    store.update_task(task["id"], status="done")
    sidekick.run_detectors()
    assert card(c["dedupe_key"])["status"] == "done"
    assert len(store.tasks()) == 1


def test_commitment_cards(kb, monkeypatch):
    sidekick.run_detectors()
    [t] = by_kind("task")
    assert t["title"] == "Send the revised proposal"
    assert "Dana" in t["summary"] and t["priority"] == 2
    assert t["actions"][0]["type"] == "ask"
    monkeypatch.setenv("SENTIENT_NOW", str(at(2026, 10, 26, 9)))   # overdue now
    sidekick.run_detectors()
    t = card(t["dedupe_key"])
    assert t["priority"] == 1 and "overdue" in t["summary"].lower()
    monkeypatch.setenv("SENTIENT_NOW", str(at(2026, 11, 20, 9)))   # long overdue: dropped
    sidekick.run_detectors()
    assert card(t["dedupe_key"])["status"] == "done"


def test_far_commitment_not_shown(kb):
    store.add_extraction(kb["my_reply"], "task", {"text": "renew passport", "due": "2026-12-01"}, at(2026, 12, 1, 0))
    sidekick.run_detectors()
    assert [c["title"] for c in by_kind("task")] == ["Send the revised proposal"]


def test_digest(kb):
    sidekick.run_detectors()
    [d] = by_kind("digest")
    assert d["dedupe_key"] == "digest:2026-10-21"
    assert "1 to sign" in d["title"] and "1 bill due" in d["title"] and "1 delivery" in d["title"]
    assert "$84.12" in d["body_md"] and "Lease renewal" in d["body_md"]
    assert d["priority"] == 1
    assert d["actions"][-1]["type"] == "dismiss"


def test_detector_failure_is_isolated(kb, monkeypatch):
    def boom(**kw):
        raise RuntimeError("bad data")

    monkeypatch.setitem(sidekick.DETECTORS, "travel", boom)
    errors = []
    sidekick.run_detectors(errors=errors)
    assert errors and "travel" in errors[0]
    assert by_kind("subscription")


def test_cards_with_empty_kb(fake_llm):
    assert sidekick.run_detectors() == []


def test_digest_dedupes_and_ignores_people(kb):
    store.upsert_item(email("d4", "Reminder: Please sign: Lease renewal 2027", "Please review and sign via DocuSign.",
                            at(2026, 10, 21, 8), "DocuSign <dse@docusign.net>", ["alex@northwind.io"]))
    store.upsert_item(email("d5", "Re: lease question", "Sure, I can sign it once you fix clause 4.",
                            at(2026, 10, 21, 8), "Jamie Landlord <jamie@bayview.com>", ["alex@northwind.io"]))
    store.upsert_item(email("d6", "Board deck", "The product section is on its way, shipped to you tonight.",
                            at(2026, 10, 21, 8), "Ben Carter <ben@northwind.io>", ["alex@northwind.io"]))
    kinds = [e["kind"] for e in sidekick._digest_entries()]
    assert kinds.count("signature") == 1 and kinds.count("delivery") == 1


def test_one_on_one_is_not_a_topic():
    assert prep.is_trivial_topic("Alex / Sam 1:1", ["Alex Rivera", "Sam Lee"])
    assert prep.is_trivial_topic("Team sync")
    assert prep.is_trivial_topic("Lunch with Sam")
    assert not prep.is_trivial_topic("Design review: onboarding v3")


def test_digest_from_extractions(kb):
    store.add_extraction(kb["bill"], "bill", {"payee": "PG&E", "amount": 84.12, "currency": "USD",
                                              "due": "2026-10-23"}, at(2026, 10, 23, 0))
    store.add_extraction(kb["docusign"], "signature", {"document": "Lease renewal 2027", "from": "Jamie"}, None)
    store.add_extraction(kb["package"], "delivery", {"merchant": "Amazon", "status": "out_for_delivery",
                                                     "eta": "2026-10-21"}, at(2026, 10, 21, 0))
    texts = sorted(e["text"] for e in sidekick._digest_entries())
    assert texts == ["Amazon — out for delivery", "PG&E: $84.12 due Friday",
                     "“Lease renewal 2027” from Jamie is waiting for your signature"]
