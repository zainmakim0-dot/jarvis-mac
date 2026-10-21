import csv
import json
from datetime import date
from pathlib import Path

import pytest

from sentient import config, models, store
from sentient.intel import prep
from test_intel_kb import at, kb  # noqa: F401


def test_prepare_meeting_deterministic(kb):
    md = prep.prepare_meeting(kb["acme_review"], llm=False)
    assert md.startswith("# Acme Q4 proposal review")
    assert "**When:** Tomorrow (Thu Oct 22), 10 AM–11 AM" in md
    assert "**Dana Whitfield** — Acme — dana@acme.com" in md
    assert "Alex Rivera" not in md.split("## Who's coming")[1].split("##")[0]  # the user isn't listed as a guest
    assert "## Recent threads" in md and "Q4 proposal — next steps" in md
    assert "## Open commitments" in md and "send the revised proposal" in md
    assert "## Related notes & docs" in md and "Acme proposal notes" in md
    agenda = md.split("## Suggested agenda")[1]
    assert "1. Pricing tiers" in agenda and "Rollout plan" in agenda


def test_prepare_meeting_with_llm(kb, fake_llm):
    fake_llm.reply = lambda m, role, system, json: (
        '{"summary": "Dana is waiting on the revised proposal.", "agenda": ["Confirm tiers", "Agree pilot"]}')
    md = prep.prepare_meeting(kb["acme_review"])
    assert fake_llm.calls[-1]["role"] == "smart"
    assert "## Where things stand\nDana is waiting on the revised proposal." in md
    assert "1. Confirm tiers\n2. Agree pilot" in md
    assert "dana@acme.com" in fake_llm.calls[-1]["messages"][-1]["content"]


def test_prepare_meeting_llm_down_falls_back(kb, fake_llm):
    def down(*a, **k):
        raise models.ModelUnavailable("no ollama")

    fake_llm.reply = down
    md = prep.prepare_meeting(kb["acme_review"])
    assert "Where things stand" not in md and "1. Pricing tiers" in md


def test_prepare_meeting_rejects_non_events(kb):
    with pytest.raises(ValueError):
        prep.prepare_meeting(kb["acme_note"])


def test_trips_and_itinerary(kb):
    [t] = prep.trips()
    assert t["dest_label"] == "Boston" and t["home"] == "SFO"
    assert t["missing_nights"] == [(date(2026, 10, 29), date(2026, 10, 29))]
    out = prep.build_itinerary(t["key"])
    p = Path(out["path"])
    assert p.exists() and p.parent == config.artifacts_dir() / "itineraries"
    html = p.read_text()
    assert html.startswith("<!doctype html>") and "<style>" in html and "http" not in html.split("<body>")[0]
    assert "UA 1542" in html and "The Langham" in html and "No hotel for the night of Thu Oct 29" in html
    md = out["md"]
    assert md.startswith("# Trip to Boston, Oct 27–30")
    assert "## Tuesday, Oct 27" in md and "**8:05 AM** Flight United UA 1542 · SFO → BOS" in md
    assert "**from 3 PM** Check in: The Langham" in md
    with pytest.raises(ValueError):
        prep.build_itinerary("trip:nowhere:2020-01-01")


def test_duplicate_flight_notices_merge(kb):
    store.add_extraction(kb["flight_conf"], "flight", {"flight_number": "UA1542", "from": "SFO", "to": "BOS",
                                                       "depart": "2026-10-27T08:05", "passenger": "Alex Rivera"},
                         at(2026, 10, 27, 8, 5))
    [t] = prep.trips()
    assert len(t["flights"]) == 2
    assert t["flights"][0]["data"]["passenger"] == "Alex Rivera"


def test_expense_report_artifacts_and_task(kb):
    store.set_profile("expense_submit_url", "https://expenses.example.com/new")
    tid = prep.build_expense_report("2026-10-01", "2026-10-15")
    t = store.get_task(tid)
    assert t["kind"] == "expense_report" and t["status"] == "awaiting_approval"
    p = t["params"]
    assert p["start"] == "2026-10-01" and p["end"] == "2026-10-15"
    assert p["total"] == 746.60 and p["currency"] == "USD"
    assert p["submit_url"] == "https://expenses.example.com/new"
    assert len(p["receipt_ids"]) == 3
    labels = [a["label"] for a in t["artifacts"]]
    assert labels == ["Expense report", "Expense report (CSV)"]
    rows = list(csv.DictReader(open(p["report_path"])))
    assert [r["merchant"] for r in rows] == ["Uber", "Hyatt Chicago", "Alinea"]   # personal grocery excluded
    assert rows[1]["amount"] == "612.00" and rows[1]["category"] == "Lodging"
    html = Path(p["report_html"]).read_text()
    assert "$746.60" in html and "Hyatt Chicago" in html and "Whole Foods" not in html
    assert "746.60" in t["result"] and "Approve to submit" in t["result"]
    # the same receipts are never reported twice
    with pytest.raises(ValueError):
        prep.build_expense_report("2026-10-01", "2026-10-15")


def test_md_to_html():
    h = prep.md_to_html("# T\n\nSome **bold** <x> text\n\n- a\n- b\n\n1. one\n2. two")
    assert "<h1>T</h1>" in h and "<strong>bold</strong>" in h and "&lt;x&gt;" in h
    assert "<ul>\n<li>a</li>\n<li>b</li>\n</ul>" in h and "<ol>" in h


def test_upgrade_briefs(kb, fake_llm):
    from sentient.intel import sidekick
    sidekick.run_detectors(llm=False)
    fake_llm.reply = lambda m, role, system, json: '{"summary": "LLM summary here.", "agenda": ["One", "Two"]}'
    assert prep.upgrade_briefs() == 1
    c = store.one("SELECT * FROM cards WHERE kind='meeting_prep'")
    assert "LLM summary here." in c["body_md"]
    assert "LLM summary here." in Path(c["actions"][0]["url"]).read_text()
