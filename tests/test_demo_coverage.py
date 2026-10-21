"""The persona contains the raw ingredients for every Sidekick card kind, and rules alone find them."""
from datetime import datetime

import pytest

from sentient import store
from sentient.connectors import ingest
from sentient.demo.persona import Builder
from sentient.intel import extract
from sentient.intel import dates as D

NOW = datetime(2026, 10, 21, 17, 30).timestamp()


@pytest.fixture
def kb(monkeypatch, fake_llm):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    ingest(["demo"])
    fake_llm.reply = lambda messages, role, system, json: "{}"
    n = extract.extract_pending()
    assert n == store.one("SELECT COUNT(*) n FROM items")["n"]
    return Builder(NOW), fake_llm


def data(kind):
    return [e["data"] | {"_ts": e["ts"], "_item": e["item_id"]} for e in store.extractions(kind)]


def test_subscriptions_renewing_soon(kb):
    b, _ = kb
    subs = data("subscription")
    soon = {s["service"] for s in subs if 1 <= (D.parse_date(s["renews_on"]) - b.today).days <= 14}
    assert {"Netflix", "Adobe", "Calendly", "Headspace", "Ironworks Climbing"} <= soon
    assert any(s["service"] == "Calendly" and (D.parse_date(s["renews_on"]) - b.today).days <= 3 for s in subs)
    # price increase: two notices for Netflix with different amounts (latest says previous_amount)
    nfx = sorted((s for s in subs if s["service"] == "Netflix"), key=lambda s: s["_item"])
    assert {s["amount"] for s in nfx} == {15.49, 17.99}
    assert any(s.get("previous_amount") == 15.49 and s["amount"] == 17.99 for s in nfx)
    # looks unused: nothing else ever mentions Headspace; the others are used
    by = {s["service"]: s for s in subs}
    assert "last_used" not in by["Headspace"]
    assert all("last_used" in by[s] for s in ("Netflix", "Adobe", "Ironworks Climbing"))
    # a yearly renewal further out
    assert by["1Password"]["period"] == "yearly" and (D.parse_date(by["1Password"]["renews_on"]) - b.today).days > 14
    assert all(s["manage_url"].startswith("https://") for s in subs)
    assert all(s["_ts"] == D.date_ts(s["renews_on"]) for s in subs)


def test_trip_next_week_with_gaps(kb):
    b, _ = kb
    out, ret = b.iso(b.OUT), b.iso(b.RET)
    flights = {f["flight_number"]: f for f in data("flight")}
    assert flights["UA 1542"]["from"] == "SFO" and flights["UA 1542"]["to"] == "JFK"
    assert flights["UA 1542"]["depart"] == f"{out}T07:05" and flights["UA 1542"]["arrive"] == f"{out}T15:41"
    assert flights["UA 2291"]["depart"] == f"{ret}T18:15" and flights["UA 2291"]["confirmation"] == "K7XQ2M"
    hotels = [h for h in data("hotel") if h["check_in"] == out]
    assert len(hotels) == 1 and hotels[0]["name"] == "Hotel Ardent SoHo"
    assert hotels[0]["check_out"] < ret          # the last night isn't covered
    assert not data("car")                       # and nobody booked a ride from JFK
    trips = {t["key"]: t for t in extract.trip_windows()}
    nyc = trips[extract.trip_key("JFK", out)]
    assert nyc["start"] == out and nyc["end"] == ret and nyc["work"] and len(nyc["hotels"]) == 1
    assert nyc["key"] == f"trip:new-york:{out}"


def test_past_business_trip_receipts(kb):
    b, _ = kb
    key = extract.trip_key("AUS", b.iso(b.AUS_OUT))
    rec = data("receipt")
    trip = [r for r in rec if r.get("trip_key") == key]
    merchants = {r["merchant"] for r in trip}
    assert {"Uber", "Salt & Ember", "Tacoria", "The Cedar Austin", "ATX Yellow Cab", "Southwest Airlines"} <= merchants
    assert all(r["business"] for r in trip)
    assert {r["category"] for r in trip} >= {"transport", "meals", "lodging", "airfare"}
    conf = [r for r in rec if r["merchant"] == "Signal Summit"]
    assert conf and conf[0]["business"] and conf[0]["category"] == "conference" and conf[0]["amount"] == 899.0
    personal = {r["merchant"]: r for r in rec if not r["business"]}
    assert {"Lyft", "DoorDash", "REI", "Amazon"} <= set(personal)
    folio = next(r for r in rec if r["merchant"] == "The Cedar Austin")
    assert folio["amount"] == 612.18          # total, not "Balance due $0.00"
    assert next(r for r in rec if r["merchant"] == "Salt & Ember")["amount"] == 86.20   # not the subtotal


def test_tomorrow_meetings_and_commitments(kb):
    b, _ = kb
    tomorrow = b.iso(1)
    meetings = [m for m in data("meeting") if m["start"].startswith(tomorrow)]
    ext = [m for m in meetings if m["external"]]
    titles = {m["title"] for m in ext}
    assert any("Northwind" in t for t in titles) and any("Sam Whitfield" in t for t in titles)
    nw = next(m for m in ext if "Northwind" in m["title"])
    assert {a["email"] for a in nw["external"]} == {"priya.raman@northwindhealth.com", "daniel.okafor@northwindhealth.com"}
    tasks = data("task")
    deck = [t for t in tasks if "deck" in t["text"].lower()]
    assert deck and deck[0]["due"] == tomorrow and deck[0]["from"] == "Priya Raman"
    assert any(t.get("due") and "product section" in t["text"] for t in tasks)
    # only the user's own words become tasks
    assert not any("dinner" in t["text"].lower() and "start" in t["text"].lower() for t in tasks)


def test_digest_ingredients(kb):
    b, _ = kb
    bills = {x["payee"]: x for x in data("bill")}
    assert bills["PG&E"]["amount"] == 142.37 and bills["PG&E"]["due"] == b.iso(5)
    assert bills["Chase"]["minimum"] == 40.0
    sig = data("signature")
    assert len(sig) == 1 and sig[0]["due"] == b.iso(5) and sig[0]["from"] == "Karen Liu"
    deliveries = {d["merchant"]: d for d in data("delivery")}
    assert deliveries["REI"]["status"] == "shipped" and deliveries["REI"]["eta"] == b.iso(1)
    assert deliveries["Amazon"]["status"] == "delivered"


def test_llm_only_for_flagged_items(kb):
    _, fake = kb
    # rules cover the persona; only the loosely formatted Tahoe booking goes to the model
    assert 1 <= len(fake.calls) <= 3
    assert all(c["role"] == "fast" and c["json"] for c in fake.calls)
    assert extract.LAST_STATS["llm_calls"] == len(fake.calls)


def test_noise_produces_nothing(kb):
    noisy = store.rows("SELECT i.title FROM extractions e JOIN items i ON i.id=e.item_id "
                       "WHERE i.body LIKE '%nsubscribe%'")
    assert noisy == []
