"""A personal calendar with no attendees (synthetic): schedule in the briefing, clashes in the digest,
meeting prep only for events that name someone you text."""
from datetime import datetime

import pytest

from jarvis import store
from jarvis.intel import briefing, entities, prep, schedule, sidekick

NOW = datetime(2026, 10, 21, 6, 30).timestamp()     # Wednesday, early morning


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setenv("JARVIS_NOW", str(NOW))


def ev(ext, title, start, end=None, location="", all_day=False, calendar="Home", attendees=None):
    meta = {"end": end, "location": location, "calendar": calendar, "attendees": attendees or [], "notes": "",
            "all_day": all_day, "url": None}
    return store.upsert_item(store.Item("google_calendar", ext, "event", title, location, start, None, [], None, meta))[0]


def t(d, h, m=0) -> float:
    return datetime(2026, 10, d, h, m).timestamp()


def test_conflicts_early_starts_and_tight_changeovers():
    ev("a", "Gym", t(22, 18), t(22, 19, 30), "Fit Club")
    ev("b", "Study group", t(22, 18, 15), t(22, 19, 45), "Library")     # overlaps Gym
    ev("c", "Swim", t(22, 7), t(22, 7, 45), "Pool")                        # early start tomorrow
    ev("d", "Tutor", t(22, 7, 50), t(22, 9), "Main St Cafe")               # 5 min after Swim, elsewhere
    ev("e", "Call w/ team", t(22, 9), t(22, 9, 30), "Zoom")                # online: no travel needed
    ev("f", "Halloween", t(31, 0), t(31, 23, 59), all_day=True, calendar="Holidays A")
    ev("g", "Halloween", t(31, 0), t(31, 23, 59), all_day=True, calendar="Holidays B")
    assert [(a["title"], b["title"]) for a, b in schedule.conflicts(NOW, t(24, 0))] == [("Gym", "Study group")]
    assert schedule.early_start(datetime(2026, 10, 22).date())["title"] == "Swim"
    assert [(a["title"], b["title"]) for a, b in schedule.tight(NOW, t(24, 0))] == [("Swim", "Tutor")]
    assert len(schedule.events_on(datetime(2026, 10, 31).date())) == 1          # holiday calendars merged

    sidekick.run_detectors(llm=False)
    [d] = [c for c in store.cards() if c["kind"] == "digest"]
    assert "1 calendar overlap" in d["title"] and "early start tomorrow" in d["title"] and "tight change-over" in d["title"]
    assert "## Your schedule" in d["body_md"]
    assert "Overlap tomorrow: 6 PM–7:30 PM Gym · Fit Club and 6:15 PM–7:45 PM Study group · Library" in d["body_md"]
    assert "Early start tomorrow: 7 AM Swim · Pool" in d["body_md"]
    assert "No gap to get from Pool to Main St Cafe tomorrow" in d["body_md"]
    assert d["priority"] == 1
    # no attendees, no named people: no meeting prep for a personal schedule
    assert [c for c in store.cards() if c["kind"] == "meeting_prep"] == []


def test_briefing_lists_the_schedule_and_the_week():
    ev("a", "Violin", t(21, 16), t(21, 16, 30))
    ev("b", "Inertia", t(22, 19), t(22, 20, 30), "Room 4")
    ev("c", "Soccer", t(24, 18), t(24, 19, 30))
    ev("d", "Gym", t(26, 18), t(26, 19, 30))
    ev("e", "SOM", t(26, 18, 15), t(26, 19, 45))
    ev("f", "Far away", t(30, 18), t(30, 19))                              # beyond a week
    md = briefing.build_briefing(llm=False)
    assert "## Today · Wednesday, Oct 21\n- **4 PM** Violin" in md
    assert "## Tomorrow · Thursday\n- **7 PM** Inertia · Room 4" in md
    assert "## This week\n- **Sat Oct 24** — 6 PM Soccer\n- **Mon Oct 26** — 6 PM Gym · 6:15 PM SOM" in md
    assert "Far away" not in md
    assert "You have 1 thing on your calendar today, starting with Violin at 4 PM." in md


def _texts_with(name, handle, n=5):
    for i in range(n):
        store.upsert_item(store.Item("messages", f"{handle}-{i}", "message", name,
                                     f"{name}: wanna hang\nMe: ya", NOW - (i + 2) * 86400, f"{name} <{handle}>",
                                     [handle], f"sms:{handle}", {"chat": name, "handles": [handle], "from_me": 1,
                                                                 "group": False}))


def test_meeting_prep_for_an_event_naming_someone_you_text():
    _texts_with("Aryan Patel", "+14155550120")
    _texts_with("Nina", "+14155550121")
    entities.update_entities()
    a = ev("a", "Dinner with Aryan", t(21, 19), t(21, 21), "Pizzeria")
    ev("b", "Gym", t(21, 17), t(21, 18))
    ev("c", "Coffee w/ Nina", t(22, 9), t(22, 10))
    assert [e["name"] for e in schedule.people_in_title(store.get_item(a))] == ["Aryan Patel"]
    sidekick.run_detectors(llm=False)
    preps = {c["title"].split(" (")[0]: c for c in store.cards() if c["kind"] == "meeting_prep"}
    assert set(preps) == {"Prep: Dinner with Aryan", "Prep: Coffee w/ Nina"}
    md = prep.prepare_meeting(a, llm=False)
    assert "**Aryan Patel**" in md and "## Recent threads" in md and "Messages with Aryan Patel" in md
