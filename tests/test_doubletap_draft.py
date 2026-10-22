import pytest

from jarvis import config, models, store
from jarvis.doubletap import draft, voice
from jarvis.doubletap.context import Context

from test_doubletap_voice import NOW, email, kb, message  # noqa: F401,F811  (fixture + helpers)


def sam_ctx(**kw):
    d = dict(app="Mail", bundle_id="com.apple.mail", kind="email", recipient="Sam Lee <sam@acme.com>",
             recipient_email="sam@acme.com", subject="Re: Thursday sync",
             thread_text="From: Sam Lee <sam@acme.com>\nHi Maya, could we move Thursday's sync to Friday afternoon?\nSam")
    d.update(kw)
    return Context(**d)


def test_prompt_assembly(kb, fake_llm):
    store.upsert_item(store.Item(source="test", ext_id="ev1", kind="event", title="Thursday sync", body="with Sam",
                                 ts=NOW + 2 * 86400, participants=["sam@acme.com"],
                                 meta={"end": NOW + 2 * 86400 + 1800, "attendees": [{"name": "Sam Lee", "email": "sam@acme.com"}]}))
    fake_llm.reply = lambda messages, role, system, json: "Hey Sam —\n\nFriday works.\n\nThanks,\nMaya"
    res = draft.draft_reply(sam_ctx())
    call = fake_llm.calls[-1]
    sysmsg, user = call["system"], call["messages"][0]["content"]
    assert call["role"] == "smart"
    assert "STYLE GUIDE" in sysmsg and "HARD CONSTRAINTS" in user        # stable prefix vs this conversation
    assert "Sam" not in sysmsg.split("STYLE GUIDE")[0]                       # nothing conversation-specific up front
    assert "Open with exactly: Hey Sam —" in user
    assert "End with exactly this sign-off" in user and "Thanks,\nMaya" in user
    assert "placeholder in square brackets" in sysmsg and "Never invent" in sysmsg
    assert "same language" in sysmsg
    assert "They wrote:" in user and "HISTORY WITH THIS PERSON" in user and "STYLE EXAMPLES" in user
    assert "Thursday sync" in user and "Calendar:" in user               # KB fact: upcoming event with Sam
    assert "move Thursday's sync" in user
    assert res["text"] == "Hey Sam —\n\nFriday works.\n\nThanks,\nMaya"
    assert res["kind"] == "email" and res["examples_used"] > 0 and res["kb_hits"]
    assert set(res) >= {"text", "recipient", "kind", "examples_used", "kb_hits", "model", "ms"}


def test_role_from_settings(kb, fake_llm):
    config.save_settings({"doubletap": {"model_role": "fast"}})
    draft.draft_reply(sam_ctx())
    assert fake_llm.calls[-1]["role"] == "fast"


def test_preamble_fences_and_generic_signoff_replaced(kb, fake_llm):
    fake_llm.reply = lambda m, role, system, json: ("Sure! Here's a draft reply:\n\n```\nHi Sam,\n\nFriday afternoon works "
                                                    "for me.\n\nBest regards,\n[Your Name]\n```\n\nLet me know if you'd like any changes.")
    res = draft.draft_reply(sam_ctx())
    assert res["text"] == "Hi Sam,\n\nFriday afternoon works for me.\n\nThanks,\nMaya"


def test_signoff_appended_and_quote_stripped(kb, fake_llm):
    fake_llm.reply = lambda m, role, system, json: ("Hey Sam —\n\nFriday at [time] works.\n\n"
                                                    "On Tue, Sam Lee wrote:\n> could we move it")
    res = draft.draft_reply(sam_ctx())
    assert res["text"] == "Hey Sam —\n\nFriday at [time] works.\n\nThanks,\nMaya"


def test_field_continuation(kb, fake_llm):
    fake_llm.reply = lambda m, role, system, json: "Hey Sam —\n\nFriday works — I'll move it.\n\nThanks,\nMaya"
    ctx = sam_ctx(already_typed="Hey Sam —\n\nFriday works")
    res = draft.draft_reply(ctx)
    user = fake_llm.calls[-1]["messages"][0]["content"]
    assert "HAS ALREADY STARTED THE REPLY" in user and "Continue from exactly where it stops" in user
    assert res["text"] == " — I'll move it.\n\nThanks,\nMaya"
    assert res["continuation"] is True
    # greeting typed, model starts with a greeting again → removed, paragraph break added
    fake_llm.reply = lambda m, role, system, json: "Hey Sam —\nFriday works.\n\nThanks,\nMaya"
    res = draft.draft_reply(sam_ctx(already_typed="Hey Sam —"))
    assert res["text"] == "\n\nFriday works.\n\nThanks,\nMaya"


def test_message_style_lowercase_no_signoff(kb, fake_llm):
    fake_llm.reply = lambda m, role, system, json: "Sounds great, see you at 7!\n\nBest,\nMaya"
    ctx = Context(app="Messages", bundle_id="com.apple.MobileSMS", kind="message", recipient="Jordan",
                  thread_text="Jordan: dinner thursday?")
    res = draft.draft_reply(ctx)
    call = fake_llm.calls[-1]
    whole = call["system"] + "\n" + call["messages"][0]["content"]
    assert "lowercase" in whole and "No sign-off" in whole
    assert res["text"] == "sounds great, see you at 7!"
    assert res["kind"] == "message"


def test_length_trimmed(kb, fake_llm):
    long = " ".join(["This is a long sentence that keeps going and going."] * 40)
    fake_llm.reply = lambda m, role, system, json: long
    res = draft.draft_reply(Context(kind="message", recipient="Jordan", thread_text="Jordan: you around?"))
    c = draft.constraints(Context(kind="message", recipient="Jordan"), voice.voice_profile())
    assert len(res["text"].split()) <= int(c["max_words"] * 1.3) + 5 + 10


def test_instructions_and_server_dict_shape(kb, fake_llm):
    fake_llm.reply = lambda m, role, system, json: "can't tonight, sorry"
    res = draft.draft_reply({"thread": "Jordan: dinner tonight?", "recipient": "Jordan", "kind": "message",
                             "instructions": "decline politely"})
    user = fake_llm.calls[-1]["messages"][0]["content"]
    assert "decline politely" in user and "dinner tonight?" in user
    assert res["recipient"] == "Jordan"


def test_model_unavailable_surfaces_clearly(kb):
    def down(messages, role, system, json):
        raise models.ModelUnavailable("Ollama isn't running")
    with models.override(chat=down, embed=models._hash_embed):
        with pytest.raises(draft.DraftError) as ei:
            draft.draft_reply(sam_ctx())
    assert "Ollama isn't running" in str(ei.value) and isinstance(ei.value, models.ModelUnavailable)


def test_streaming_callback(kb, fake_llm):
    fake_llm.reply = lambda m, role, system, json: "yep, Friday's fine"
    chunks = []
    res = draft.draft_reply(sam_ctx(), stream=chunks.append)
    assert "".join(chunks) == "yep, Friday's fine" and res["text"].startswith("yep")


def test_fts_fallback_kb_hits(kb, fake_llm):
    email("x1", "The Q3 deck is in the shared drive: Lumen Q3 Review v4.", subject="Q3 review deck",
          author="Priya Patel <priya@lumen.io>", from_me=False, to="maya@lumen.io", ts=NOW - 3 * 86400)
    facts = draft.kb_facts(Context(kind="email", recipient="Priya Patel <priya@lumen.io>",
                                   thread_text="can you send me the Q3 review deck?"))
    assert any("Q3" in f["text"] for f in facts)


def test_postprocess_unit():
    c = {"channel": "email", "user": {"first": "Maya", "name": "Maya Chen"}, "signoff": "— M", "signoff_share": 0.8,
         "greeting": "none", "max_words": 60, "lowercase": False}
    ctx = Context(kind="email", recipient="Sam Lee")
    assert draft.postprocess('"Subject: Re: hi\nSounds good.\n\nCheers,\nMaya"', ctx, c) == "Sounds good.\n\n— M"
    assert draft.postprocess("Draft:\nOk, [Recipient's Name], works.", ctx, c) == "Ok, Sam, works.\n\n— M"


def test_guard_replaces_invented_specifics():
    from jarvis.doubletap.guard import unsupported_specifics
    src = "Can we move it to Friday? Your free time: Fri 23 Oct 09:00–12:00; Mon 26 Oct 14:00–18:00. Price is $38/seat."
    out, rep = unsupported_specifics("How about Friday Oct 23 at 10am? Or 4:30pm Monday. $38 works, $45 doesn't. "
                                     "I'll send it by EOD.", src)
    assert out == "How about Friday Oct 23 at 10am? Or 4:30pm Monday. $38 works, [amount] doesn't. I'll send it by [when]."
    out, rep = unsupported_specifics("Let's do Oct 30 at 7pm, tonight works too", "dinner tonight?")
    assert out == "Let's do [date] at [time], tonight works too" and rep == ["7pm", "Oct 30"]


def test_draft_guard_applied(kb, fake_llm):
    fake_llm.reply = lambda m, role, system, json: "Hey Sam —\n\nSure, Friday at 7:30pm works. I'll send the deck by EOD today.\n\nThanks,\nMaya"
    res = draft.draft_reply(sam_ctx())
    assert "7:30pm" not in res["text"] and "EOD" not in res["text"]   # free slots allow 9–18 only
    assert "[time]" in res["text"] and "[when]" in res["text"]


def test_free_slots(monkeypatch):
    import datetime as dt
    monday9 = dt.datetime(2026, 10, 19, 8, 0).timestamp()      # a Monday, 8am local
    store.upsert_item(store.Item(source="t", ext_id="a", kind="event", title="busy", body="",
                                 ts=dt.datetime(2026, 10, 19, 10, 0).timestamp(),
                                 meta={"end": dt.datetime(2026, 10, 19, 16, 0).timestamp()}))
    slots = draft.free_slots(monday9, days=1)
    assert slots == ["Mon 19 Oct 09:00–10:00", "Mon 19 Oct 16:00–18:00"]
    assert all("Sat" not in x and "Sun" not in x for x in draft.free_slots(monday9, days=7))


def test_other_apps_pick_a_channel(kb, fake_llm):
    assert draft.effective_kind(Context(kind="other", already_typed="Hey Sam —")) == "message"  # 'Hey' isn't email-only
    assert draft.effective_kind(Context(kind="other", already_typed="Sam —")) == "email"
    assert draft.effective_kind(Context(kind="other", recipient="Sam Lee <sam@acme.com>")) == "email"
    assert draft.effective_kind(Context(kind="other", recipient="Jordan")) == "message"
    assert draft.effective_kind(Context(kind="chat")) == "chat"



def test_system_prompt_is_identical_across_conversations(kb, fake_llm):
    """The cacheable prefix must not depend on who you're replying to."""
    fake_llm.reply = lambda m, role, system, json: "sounds good"
    draft.draft_reply(Context(app="Messages", kind="message", recipient="Jordan", thread_text="Jordan: dinner?"))
    draft.draft_reply(Context(app="Messages", kind="message", recipient="Sam", thread_text="Sam: beach sat?"))
    a, b = fake_llm.calls[-2]["system"], fake_llm.calls[-1]["system"]
    assert a == b and a == draft.system_prompt(draft.voice.voice_profile())
