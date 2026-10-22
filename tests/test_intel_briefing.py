from jarvis import models, store
from jarvis.intel import briefing, sidekick
from test_intel_kb import kb  # noqa: F401


def test_briefing_template_fallback(kb, fake_llm):
    sidekick.run_detectors(llm=False)

    def down(*a, **k):
        raise models.ModelUnavailable("no model")

    fake_llm.reply = down
    md = briefing.build_briefing()
    assert md.startswith("# Good morning, Alex\n\n")
    intro = md.split("\n\n")[1]
    assert intro.startswith("You have 1 thing on your calendar today, starting with Lunch at 12 PM.")
    assert "Most pressing:" in intro
    for section in ("## Today · Wednesday, Oct 21", "## Tomorrow", "## Prepared overnight", "## Renewals",
                    "## Travel", "## Your commitments", "## Also worth a look", "## Notable new mail"):
        assert section in md, section
    assert "Acme Q4 proposal review — with Dana Whitfield, Sam Lee · Zoom · *brief ready*" in md
    assert "Netflix renews Saturday — $22.99/mo" in md
    assert "Send the revised proposal — due Friday" in md
    assert "Dinner Saturday?" in md            # a real person's mail
    assert "This week in tech" not in md       # newsletters aren't notable
    b = store.latest_briefing()
    assert b["day"] == "2026-10-21" and b["body_md"] == md


def test_briefing_llm_intro(kb, fake_llm):
    fake_llm.reply = lambda m, role, system, json: "Good morning! A busy Thursday ahead: the Acme review at 10."
    md = briefing.build_briefing()
    assert fake_llm.calls[-1]["role"] == "smart"
    assert md.split("\n\n")[1] == "A busy Thursday ahead: the Acme review at 10."


def test_briefing_empty_kb(fake_llm):
    md = briefing.build_briefing(llm=False)
    assert "Nothing needs you this morning" in md
    assert "calendar" not in md    # no calendar connected: don't claim it's clear
    assert "##" not in md          # empty sections are omitted, not shown as empty headings
