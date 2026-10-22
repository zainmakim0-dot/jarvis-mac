"""The briefing for a messages-first person with no email (synthetic data)."""
from datetime import datetime

import pytest

from jarvis import models, store
from jarvis.intel import briefing, extract, sidekick

NOW = datetime(2026, 10, 21, 6, 30).timestamp()
H, DAY = 3600, 86400


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setenv("JARVIS_NOW", str(NOW))
    store.set_profile("first_name", "Sam", source="inferred")


def t(d, h, m=0) -> float:
    return datetime(2026, 10, d, h, m).timestamp()


def chat(ext, name, lines, ts, handle):
    store.upsert_item(store.Item("messages", ext, "message", name, "\n".join(lines), ts, f"{name} <{handle}>",
                                 [handle], f"sms:{handle}", {"chat": name, "chat_guid": f"c-{handle}",
                                                             "handles": [handle], "group": False,
                                                             "from_me": sum(ln.startswith("Me:") for ln in lines)}))


def ev(ext, title, start, end):
    store.upsert_item(store.Item("google_calendar", ext, "event", title, "", start, None, [], None,
                                 {"end": end, "location": "", "calendar": "Home", "attendees": [], "all_day": False}))


def build():
    for i in range(8):
        chat(f"h{i}", "Mom", ["Mom: dinner at 7", "Me: ok"], NOW - (3 + i * 4) * DAY, "+14155550101")
    chat("q", "Mom", ["Me: ok", "Mom: Sam can you pick up milk on the way home?"], NOW - 10 * H, "+14155550101")
    chat("p", "Riley", ["Riley: u got the charger?", "Me: ya ill bring it tmrw"], t(20, 22), "+14155550102")
    ev("e1", "Violin", t(21, 16), t(21, 16, 30))
    ev("e2", "Soccer", t(23, 18), t(23, 19, 30))
    extract.extract_pending()
    sidekick.run_detectors(llm=False)


def test_messages_first_briefing_sections_and_no_empty_headings():
    build()
    md = briefing.build_briefing(llm=False)
    assert md.startswith("# Good morning, Sam\n\n")
    heads = [ln for ln in md.splitlines() if ln.startswith("## ")]
    assert heads == ["## Today · Wednesday, Oct 21", "## This week", "## People waiting on you", "## Your commitments"]
    assert "- **Mom** — “Sam can you pick up milk on the way home?”" in md
    assert "- I'll bring it tomorrow — due today" in md
    intro = md.split("\n\n")[1]
    assert "1 person is waiting on a reply (Mom)." in intro
    for empty in ("Tomorrow", "Renewals", "Travel", "Notable new mail", "Prepared overnight", "Also worth a look"):
        assert f"## {empty}" not in md
    assert "\n\n\n" not in md


def test_llm_intro_must_stick_to_the_facts(fake_llm):
    build()
    fake_llm.reply = lambda m, role, system, json: ("Mom is waiting on a reply about milk, and you promised Riley "
                                                     "the charger. Violin is at 4 PM.")
    md = briefing.build_briefing()
    assert md.split("\n\n")[1].startswith("Mom is waiting on a reply about milk")
    prompt = fake_llm.calls[-1]["messages"][-1]["content"]
    assert "Waiting on your reply: Mom is waiting on a reply" in prompt and "Today: 4 PM–4:30 PM Violin" in prompt

    fake_llm.reply = lambda m, role, system, json: "Your dentist appointment with Dr. Okafor is at 9 AM."
    md = briefing.build_briefing()
    assert md.split("\n\n")[1].startswith("You have 1 thing on your calendar today")      # invented: template

    fake_llm.reply = lambda m, role, system, json: "Make sure you wrap up early for Violin."
    md = briefing.build_briefing()
    assert md.split("\n\n")[1].startswith("You have 1 thing")                          # coaching: template


def test_briefing_without_model_or_data(fake_llm):
    def down(*a, **k):
        raise models.ModelUnavailable("off")
    fake_llm.reply = down
    md = briefing.build_briefing()
    assert md == ("# Good morning, Sam\n\nNothing needs you this morning: no one is waiting on a reply and "
                  "there's nothing due.\n")


def test_no_calendar_at_all_still_a_useful_briefing():
    for i in range(8):
        chat(f"h{i}", "Mom", ["Mom: dinner at 7", "Me: ok"], NOW - (3 + i * 4) * DAY, "+14155550101")
    chat("q", "Mom", ["Me: ok", "Mom: Sam can you pick up milk on the way home?"], NOW - 10 * H, "+14155550101")
    chat("p", "Riley", ["Riley: u got the charger?", "Me: ya ill bring it saturday"], t(20, 22), "+14155550102")
    extract.extract_pending()
    sidekick.run_detectors(llm=False)
    md = briefing.build_briefing(llm=False)
    assert [ln for ln in md.splitlines() if ln.startswith("## ")] == ["## People waiting on you", "## Your commitments"]
    intro = md.split("\n\n")[1]
    assert "calendar" not in intro
    assert intro == ("1 person is waiting on a reply (Mom). You have 1 open promise — first up: "
                     "I'll bring it saturday.")


def test_llm_intro_without_calendar_says_nothing_about_the_day(fake_llm):
    chat("q", "Mom", ["Me: ok", "Mom: Sam can you pick up milk on the way home?"], NOW - 10 * H, "+14155550101")
    chat("q0", "Mom", ["Mom: dinner at 7", "Me: ok"], NOW - 3 * DAY, "+14155550101")
    sidekick.run_detectors(llm=False)
    fake_llm.reply = lambda m, role, system, json: "Mom is waiting on a reply about milk, and the rest of your day is open."
    md = briefing.build_briefing()
    assert "No calendar is connected" in fake_llm.calls[-1]["messages"][-1]["content"]
    assert md.split("\n\n")[1] == "1 person is waiting on a reply (Mom)."
    fake_llm.reply = lambda m, role, system, json: "Mom is waiting on a reply about milk."
    assert briefing.build_briefing().split("\n\n")[1] == "Mom is waiting on a reply about milk."
