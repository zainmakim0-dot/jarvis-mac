import json

import pytest

from sentient import config, models, store
from sentient.doubletap import textutil, voice

NOW = 1_790_000_000.0
ME = "Maya Chen <maya@lumen.io>"


def email(ext, body, to="Sam Lee <sam@acme.com>", subject="Re: Sync", ts=NOW - 86400, from_me=True, author=ME):
    store.upsert_item(store.Item(source="test", ext_id=ext, kind="email", title=subject, body=body, ts=ts,
                                 author=author, participants=[author, to],
                                 meta={"mailbox": "Sent" if from_me else "INBOX", "to": to, "from_me": from_me}))


def message(ext, body, title="Jordan", ts=NOW - 3600, handles=("+14155550111",)):
    n = sum(1 for ln in body.splitlines() if ln.startswith("Me:"))
    store.upsert_item(store.Item(source="test", ext_id=ext, kind="message", title=title, body=body, ts=ts,
                                 meta={"chat": "chat-" + title, "service": "iMessage", "handles": list(handles),
                                       "from_me": n}))


@pytest.fixture
def kb(monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    email("e1", "Hey Sam —\n\nThursday works. I'll bring the roadmap deck.\n\nThanks,\nMaya\n\n"
                "Maya Chen | Head of Product | Lumen\nm: +1 415 555 0100\n\n"
                "On Tue, Oct 20, 2026 at 3:14 PM, Sam Lee <sam@acme.com> wrote:\n> Can we meet Thursday?\n> Sam",
          ts=NOW - 5 * 86400)
    email("e2", "Hey Sam —\n\nquick one: can we push to 4? Something came up.\n\nThanks,\nMaya\n\nSent from my iPhone",
          ts=NOW - 4 * 86400)
    email("e3", "Hey Priya —\n\nLove this. Ship it — happy to help with QA.\n\nThanks,\nMaya", to="Priya Patel <priya@lumen.io>",
          subject="Re: Onboarding copy", ts=NOW - 3 * 86400)
    email("e4", "Hey Dev —\n\nLooks good to me — let's go with option B. Happy to help.\n\nThanks,\nMaya", to="Dev Rao <dev@lumen.io>",
          subject="Re: Pricing", ts=NOW - 2 * 86400)
    email("e5", "Hi Maya,\n\nCould you send over the Q3 numbers?\n\nBest regards,\nTom", to=ME, subject="Q3 numbers",
          ts=NOW - 2 * 86400, from_me=False, author="Tom Baker <tom@vendor.com>")
    email("e6", "Hey Tom —\n\nyep, will send by Friday.\n\nThanks,\nMaya", to="Tom Baker <tom@vendor.com>",
          subject="Re: Q3 numbers", ts=NOW - 1 * 86400)
    message("m1", "Jordan: dinner tonight?\nMe: yes!!\nMe: where were you thinking\nJordan: thai place on 5th\n"
                  "Me: perfect see you at 7 🙌", ts=NOW - 7200)
    message("m2", "Alex: did you see the game\nMe: haha no, was heads down all day", title="Alex", ts=NOW - 3 * 3600,
            handles=("alex@icloud.com",))
    message("m3", "Jordan: running 10 late sorry\nMe: no worries 🙌", ts=NOW - 86400)
    store.set_profile("name", "Maya Chen")
    store.set_profile("email", "maya@lumen.io")


def test_quote_and_signature_stripping():
    body = ("Thursday works.\n\nThanks,\nMaya\n\nMaya Chen | Head of Product | Lumen\nm: +1 415 555 0100\n\n"
            "On Tue, Oct 20, 2026 at 3:14 PM, Sam Lee <sam@acme.com> wrote:\n> Can we meet Thursday?")
    assert textutil.clean_email(body, "Maya Chen") == "Thursday works.\n\nThanks,\nMaya"
    assert textutil.clean_email("ok!\n\nSent from my iPhone") == "ok!"
    assert textutil.clean_email("sounds good\n-- \nMaya\nwww.lumen.io") == "sounds good"
    top, quoted = textutil.split_quote("Sure.\n\n-----Original Message-----\nFrom: x\nhello")
    assert top == "Sure." and "Original" in quoted
    assert textutil.dequote("On Mon, Sam wrote:\n> line one\n> > older\n") .startswith("line one")
    assert textutil.quote_sender("On Tue, Oct 20, 2026 at 3:14 PM, Sam Lee <sam@acme.com> wrote:\n>hi") == \
        "Sam Lee <sam@acme.com>"


def test_greeting_and_signoff_detection():
    assert textutil.greeting("Hey Sam —\n\nok") == "Hey {name} —"
    assert textutil.greeting("Hi Tom,\nsure") == "Hi {name},"
    assert textutil.greeting("Sam,\nsure thing") == "{name},"
    assert textutil.greeting("yes!!") == "none"
    assert textutil.signoff("ok\n\nThanks,\nMaya", "Maya", "Maya Chen") == "Thanks,\nMaya"
    assert textutil.signoff("ok\n— M", "Maya", "Maya Chen") == "— M"
    assert textutil.signoff("ok\nCheers!", "Maya") == "Cheers!"
    assert textutil.signoff("just one line", "Maya") == "none"


def test_my_texts_emails_and_message_pairs(kb):
    texts = voice.my_texts()
    emails = [t for t in texts if t["kind"] == "email"]
    msgs = [t for t in texts if t["kind"] == "message"]
    assert len(emails) == 5                       # Tom's incoming email isn't mine
    e1 = next(t for t in emails if "roadmap" in t["text"])
    assert e1["text"] == "Hey Sam —\n\nThursday works. I'll bring the roadmap deck.\n\nThanks,\nMaya"
    assert e1["prompt"].startswith("Can we meet Thursday?")
    assert e1["recipient_email"] == "sam@acme.com" and e1["recipient_type"] == "external"
    e2 = next(t for t in emails if "push to 4" in t["text"])
    assert "iPhone" not in e2["text"]
    assert next(t for t in emails if "Priya" in t["text"])["recipient_type"] == "colleague"
    # reply without a quote: the prompt is the previous email in the thread from the other person
    e6 = next(t for t in emails if "Friday" in t["text"])
    assert "Q3 numbers" in e6["prompt"]
    # consecutive Me lines are one message; the preceding line is what it answered
    m = next(t for t in msgs if t["text"].startswith("yes!!"))
    assert m["text"] == "yes!!\nwhere were you thinking" and m["prompt"] == "Jordan: dinner tonight?"
    m2 = next(t for t in msgs if "see you at 7" in t["text"])
    assert m2["prompt"] == "Jordan: thai place on 5th"
    assert len(msgs) == 4
    # filters
    assert {t["kind"] for t in voice.my_texts(kind="message")} == {"message"}
    assert all("sam@acme.com" == t["recipient_email"] for t in voice.my_texts(recipient="sam@acme.com"))
    assert len(voice.my_texts(recipient="Jordan")) == 3


def test_stats_correctness(kb):
    stats = voice.compute_stats()
    e, m = stats["email"], stats["message"]
    assert e["n"] == 5 and m["n"] == 4
    assert e["greetings"]["all"][0] == {"form": "Hey {name} —", "count": 5, "share": 1.0}
    assert e["signoffs"]["all"][0]["form"] == "Thanks,\nMaya" and e["signoffs"]["all"][0]["share"] == 1.0
    assert e["greetings"]["colleague"][0]["count"] == 2 and e["greetings"]["external"][0]["count"] == 3
    assert e["punctuation"]["em_dash"] == 1.0
    assert m["capitalised_start"] < 0.3            # she texts in lowercase
    assert m["emoji"]["rate"] == 0.5 and m["emoji"]["top"][0] == "🙌"
    assert m["laughs"][0]["form"] == "haha"
    assert e["contractions"] == 1.0                 # I'll, let's
    assert m["pattern"]["multi_message_bursts"] == 0.25
    assert e["length_words"]["median"] > m["length_words"]["median"]
    phrases = [p["phrase"] for p in e["phrases"]]
    assert "happy to help" in phrases
    assert not any(w in p for p in phrases for w in ("maya", "sam", "hey", "thanks"))   # no names/greetings
    assert e["punctuation"]["ends_without_period"] == 0.0     # judged on the body, not the sign-off


def test_build_profile_stats_only_when_model_unavailable(kb, monkeypatch):
    def boom(*a, **k):
        raise models.ModelUnavailable("ollama down")
    with models.override(chat=lambda messages, role, system, json: boom(), embed=models._hash_embed):
        p = voice.build_voice_profile()
    assert p["guide_source"] == "stats" and p["model"] is None
    assert "Hey {name} —" in p["guide"] and "Thanks, / Maya" in p["guide"]
    saved = json.loads((config.home() / "voice.json").read_text())
    assert saved["built_at"] == NOW and saved["counts"] == {"email": 5, "message": 4}


def test_llm_guide_and_notes_preserved_across_rebuild(kb, fake_llm):
    fake_llm.reply = lambda messages, role, system, json: "- Opens emails with “Hey Name —”, signs “Thanks, Maya”.\n- Texts in lowercase."
    p = voice.build_voice_profile()
    assert p["guide_source"] == "llm" and "lowercase" in p["guide"]
    assert fake_llm.calls[-1]["role"] == "smart"
    prompt = fake_llm.calls[-1]["messages"][0]["content"]
    assert "push to 4" in prompt or "roadmap" in prompt          # samples included
    voice.set_notes("Never use exclamation marks with clients.")
    p2 = voice.build_voice_profile()
    assert p2["notes"] == "Never use exclamation marks with clients."
    assert "Never use exclamation" in voice.full_guide(p2)
    assert voice.voice_profile()["notes"] == p2["notes"]


def test_voice_profile_builds_when_missing_and_refreshes_when_stale(kb, monkeypatch):
    assert not (config.home() / "voice.json").exists()
    p = voice.voice_profile()                    # stats-only, no model needed
    assert p["guide_source"] == "stats" and p["counts"]["email"] == 5
    voice.set_notes("keep it short")
    # new mail arrives after the build → stale → stats refreshed, notes kept
    monkeypatch.setenv("SENTIENT_NOW", str(NOW + 100))
    email("e7", "Hey Sam —\n\nDone.\n\nThanks,\nMaya", ts=NOW + 50)
    p2 = voice.voice_profile()
    assert p2["counts"]["email"] == 6 and p2["notes"] == "keep it short"


def test_examples_same_recipient_first(kb, fake_llm):
    ctx = {"recipient": "Sam Lee <sam@acme.com>", "recipient_email": "sam@acme.com", "kind": "email",
           "thread_text": "Hi Maya, can we meet Thursday instead?"}
    exs = voice.examples(ctx, k=4)
    assert len(exs) == 4
    assert all(e.same_recipient for e in exs[:2]) and not exs[2].same_recipient
    assert "roadmap" in exs[0] or "push to 4" in exs[0]
    assert exs[2].kind == "email"                 # same channel next
    assert isinstance(exs[0], str) and exs[0].as_dict()["recipient"].startswith("Sam")
    # a text to Jordan: Jordan's messages first, ranked by similarity of what they answered
    ctx2 = {"recipient": "Jordan", "kind": "message", "thread_text": "Jordan: dinner tonight?"}
    exs2 = voice.examples(ctx2, k=3)
    assert exs2[0].startswith("yes!!") and all(e.same_recipient for e in exs2[:3])
