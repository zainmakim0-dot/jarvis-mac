"""The LLM pass: only for flagged items, messy output normalised, hallucinations dropped, failures tolerated."""
import json
from datetime import datetime

from sentient import models, store
from sentient.intel import extract as X

TS = datetime(2026, 9, 11, 20, 31).timestamp()

TAHOE = ("Pack your bags — your stay at Lakeview A-Frame in South Lake Tahoe is confirmed.\n\n"
         "Fri, Oct 2 – Sun, Oct 4 · 2 nights · 2 guests\n1185 Pinecrest Way, South Lake Tahoe, CA 96150\n"
         "Reservation code: HMQ4T8XZ2P\n\nTotal (USD): $486.20")


def add(body, title="", author="Airbnb <automated@airbnb.com>", ext="x", ts=TS, meta=None):
    return store.upsert_item(store.Item("mail", ext, "email", title, body, ts, author, [], None,
                                        meta or {"from_me": False}))[0]


def test_messy_hotel_json_is_normalised(fake_llm):
    fake_llm.reply = lambda m, role, system, json: (
        '```json\n{"Hotels": {"Name": "Lakeview A-Frame", "check_in": "Fri, Oct 2", "check_out": "10/04/2026",'
        ' "Confirmation": "hmq4t8xz2p", "address": "1185 Pinecrest Way, South Lake Tahoe, CA 96150"}}\n```')
    iid = add(TAHOE, "Reservation confirmed for Lakeview A-Frame")
    X.extract_pending()
    assert len(fake_llm.calls) == 1 and fake_llm.calls[0]["role"] == "fast"
    assert "hotels" in fake_llm.calls[0]["messages"][0]["content"]
    [h] = store.extractions("hotel")
    assert h["item_id"] == iid and h["method"] == "llm"
    assert h["data"] == {"name": "Lakeview A-Frame", "address": "1185 Pinecrest Way, South Lake Tahoe, CA 96150",
                         "check_in": "2026-10-02", "check_out": "2026-10-04", "confirmation": "HMQ4T8XZ2P",
                         "city": "South Lake Tahoe"}
    assert h["ts"] == datetime(2026, 10, 2).timestamp()
    [t] = X.trip_windows()
    assert t["key"] == "trip:south-lake-tahoe:2026-10-02" and not t["work"]


def test_hallucinated_values_are_dropped():
    text = "Your Loom Business plan renews soon — we'll bill your card. Membership: $12.50 per month."
    ref = datetime(2026, 11, 1).date()
    ok = X.normalise("subscription", {"service": "Loom", "amount": "$12.50", "currency": "$", "period": "per month",
                                      "renews_on": "Nov 30"}, text, ref)
    assert ok == {"service": "Loom", "amount": 12.5, "currency": "USD", "period": "monthly", "renews_on": "2026-11-30"}
    assert X.normalise("subscription", {"service": "Loom", "amount": 99.99}, text, ref) is None
    assert X.normalise("receipt", {"merchant": "Loom", "amount": "7.00"}, text, ref) is None
    assert X.normalise("flight", {"flight_number": "UA 999", "from": "SFO", "to": "JFK", "depart": "2026-11-02"},
                       text, ref) is None
    assert X.normalise("hotel", {"name": "X"}, text, ref) is None     # no check-in
    assert X.normalise("hotel", "not a dict", text, ref) is None


def test_service_names_are_canonical():
    text = "Your Standard plan is changing to $17.99/month on November 2, 2026."
    ref = datetime(2026, 10, 1).date()
    for name in ("Netflix Standard plan", "membership", None):
        d = X.normalise("subscription", {"service": name, "amount": 17.99, "renews_on": "2026-11-02"}, text, ref,
                        author="Netflix <info@account.netflix.com>")
        assert d["service"] == "Netflix", name
    d = X.normalise("subscription", {"service": "Hulu", "amount": 17.99, "renews_on": "2026-11-02"}, text, ref,
                    author="Billing <billing@payments.example.com>")
    assert d["service"] == "Hulu"


def test_partial_flight_completed_by_model(fake_llm):
    body = "Your Alaska flight 352 from Seattle to San Diego is confirmed for Thursday, November 12.\nConfirmation code: XKCD42"
    fake_llm.reply = lambda m, role, system, json: json_dumps({"flights": [
        {"airline": "Alaska Airlines", "flight_number": "352", "from": "Seattle (SEA)", "to": "san",
         "depart": "2026-11-12 8:15 AM", "arrive": None, "confirmation": "xkcd42", "passenger": "MAYA CHEN"}]})
    add(body, "Your flight is confirmed", author="Alaska Airlines <alaskaair@ifly.alaskaair.com>")
    X.extract_pending()
    [f] = store.extractions("flight")
    assert f["method"] == "llm"
    assert f["data"] == {"airline": "Alaska Airlines", "flight_number": "AS 352", "from": "SEA", "to": "SAN",
                         "depart": "2026-11-12T08:15", "arrive": None, "confirmation": "XKCD42", "passenger": "Maya Chen"}


def test_top_level_list_and_wrapped_shapes():
    text = "Receipt — Blue Fern Cafe — total paid 14.25"
    ref = datetime(2026, 10, 1).date()
    assert X._llm_records([{"merchant": "Blue Fern Cafe", "amount": 14.25}], "receipt")
    assert X._llm_records({"data": {"receipts": [{"merchant": "a"}]}}, "receipt") == [{"merchant": "a"}]
    rec = X.normalise("receipt", {"Merchant": "Blue Fern Cafe", "Total": "14.25", "category": "Food & drink"}, text, ref)
    assert rec == {"merchant": "Blue Fern Cafe", "amount": 14.25, "currency": "USD", "date": "2026-10-01",
                   "category": "meals", "business": False}


def test_model_not_called_when_rules_cover(fake_llm):
    add("Confirmation number: K7XQ2M\n\nUA 1542\nTue, Oct 27, 2026\nDepart 7:05 AM San Francisco (SFO)\n"
        "Arrive 3:41 PM New York (JFK)", "Your trip confirmation", author="United Airlines <unitedairlines@united.com>")
    add("Your monthly newsletter. Unsubscribe", "News", author="News <news@x.com>", ext="y")
    X.extract_pending()
    assert fake_llm.calls == []
    assert store.extractions("flight")[0]["method"] == "rules"


def test_model_unavailable_keeps_rules_and_stops_asking(fake_llm):
    def boom(m, role, system, json):
        raise models.ModelUnavailable("ollama down")
    fake_llm.reply = boom
    add(TAHOE, "Reservation confirmed", ext="a")
    add(TAHOE.replace("Lakeview", "Ridge"), "Reservation confirmed", ext="b")
    add("Amount due: $50.00\nDue date: 11/02/2026", "Your bill", author="City Water <billing@citywater.gov>", ext="c")
    n = X.extract_pending()
    assert n == 3 and len(fake_llm.calls) == 1               # gave up after the first failure
    assert X.LAST_STATS["llm_available"] is False
    assert store.extractions("bill") and not store.extractions("hotel")
    assert store.one("SELECT COUNT(*) n FROM items WHERE extracted_at IS NULL")["n"] == 0


def test_bad_json_is_tolerated(fake_llm):
    fake_llm.reply = lambda m, role, system, json: "sorry, I can't do that"
    add(TAHOE, "Reservation confirmed")
    assert X.extract_pending() == 1
    assert X.LAST_STATS["llm_errors"] == 1 and store.extractions("hotel") == []


def json_dumps(o):
    return json.dumps(o)
