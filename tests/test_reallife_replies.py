""""Waiting on you": unanswered messages → Sidekick `reply` cards (synthetic data)."""
from datetime import datetime

import pytest

from jarvis import store
from jarvis.intel import conversations as C
from jarvis.intel import sidekick

NOW = datetime(2026, 10, 21, 9, 0).timestamp()
H = 3600
DAY = 86400


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setenv("JARVIS_NOW", str(NOW))
    store.set_profile("first_name", "Sam", source="inferred")


def chat(ext, name, lines, ts, handle="+14155550101", group=False, title=None):
    meta = {"chat": title or name, "chat_guid": f"chat-{handle if not group else ext}",
            "handles": [handle] if not group else [handle, "+14155550999"],
            "from_me": sum(1 for ln in lines if ln.startswith("Me:")), "group": group}
    it = store.Item("messages", ext, "message", title or name, "\n".join(lines), ts,
                    None if group else f"{name} <{handle}>", meta["handles"], f"sms:{handle}", meta)
    return store.upsert_item(it)[0]


def history(name, handle, days=12):
    """Two-way texting on `days` different days in the last couple of months."""
    for i in range(days):
        chat(f"{handle}-h{i}", name, [f"{name}: how was practice", "Me: good, tired lol"], NOW - (10 + i * 3) * DAY,
             handle=handle)


def waiting():
    return {r["name"]: r for r in C.waiting_on_me()}


def test_question_from_a_friend_waits_on_you():
    history("Riley", "+14155550101")
    chat("r1", "Riley", ["Me: yo", "Riley: are you free saturday for the game?"], NOW - 5 * H)
    [r] = C.waiting_on_me()
    assert r["name"] == "Riley" and r["ask"] == "are you free saturday for the game?"
    assert r["handle"] == "+14155550101" and r["importance"] == 13 and not r["group"]   # 12 + today


def test_answered_or_too_new_or_too_old_is_not_waiting():
    history("Riley", "+14155550101")
    chat("a", "Riley", ["Riley: are you coming tonight?", "Me: ya omw"], NOW - 5 * H)
    history("Jo", "+14155550102")
    chat("b", "Jo", ["Jo: can you send me the notes?"], NOW - 1 * H, handle="+14155550102")           # < 2 h
    history("Kai", "+14155550103")
    chat("c", "Kai", ["Kai: did you see the email?"], NOW - 6 * DAY, handle="+14155550103")          # > 5 days
    assert C.waiting_on_me() == []


@pytest.mark.parametrize("last", [
    "lol", "ok", "😂😂", "Loved “see you there”", "Darts", "Cup Pong", "https://vt.tiktok.com/xyz/", "[attachment]",
    "nvm got it", "ur welcome", "Bro what", "You can have a piece", "Can only get it in blue", "?jQp78?rYm#zaSZ",
    "ya im very tired",
])
def test_chatter_reactions_and_statements_are_not_questions(last):
    history("Riley", "+14155550101")
    chat("n", "Riley", ["Me: ok see u", f"Riley: {last}"], NOW - 5 * H)
    assert C.waiting_on_me() == []


def test_a_question_they_talked_past_is_not_pending():
    history("Riley", "+14155550101")
    chat("p", "Riley", ["Riley: when do we meet you?", "Riley: ok well leave in 10", "Riley: see u there",
                        "Riley: bring a jacket"], NOW - 5 * H)
    assert C.waiting_on_me() == []


def test_automated_senders_and_codes_are_ignored():
    chat("s1", "22395", ["22395: Your verification code is 482913. Reply STOP to opt out"], NOW - 4 * H, handle="22395")
    chat("s2", "AMZN", ["AMZN: Your package will arrive today. Track: https://a.co/x"], NOW - 4 * H, handle="AMZN")
    chat("s3", "+14155550177", ["+14155550177: Your appointment is tomorrow at 3. Reply Y to confirm?"], NOW - 4 * H,
         handle="+14155550177")
    chat("s4", "+14155550178", ["+14155550178: hey is this still available?"], NOW - 4 * H, handle="+14155550178")
    assert C.waiting_on_me() == []          # s4: a stranger you've never texted


def test_bots_and_self_chats_are_ignored():
    long = "Sure! Here's a detailed plan with several steps you can follow to get this done properly tonight."
    lines = []
    for i in range(14):
        lines += [f"Me: how do i do part {i}", f"Helper: {long} Step {i}: do the thing. Want more detail?"]
    chat("bot", "Helper", lines, NOW - 4 * H, handle="helper@assistant.example")
    me_lines = ["Me: remember to buy printer ink this week", "Sam Lee: remember to buy printer ink this week",
                "Me: what should I pack for the trip on friday?", "Sam Lee: what should I pack for the trip on friday?"]
    chat("self", "Sam Lee", me_lines, NOW - 4 * H, handle="sam@example.com")
    assert C.waiting_on_me() == []


def test_group_chat_only_when_it_names_you():
    chat("g-hist", "Fam", ["Mom: dinner at 7", "Me: ok"], NOW - 3 * DAY, group=True, title="Fam")
    chat("g1", "Fam", ["Me: ok", "Mom: who is driving tomorrow?", "Dad: not me"], NOW - 5 * H, group=True, title="Fam")
    assert C.waiting_on_me() == []
    chat("g1", "Fam", ["Me: ok", "Mom: Sam can you pick up grandma tomorrow?"], NOW - 5 * H, group=True, title="Fam")
    [r] = C.waiting_on_me()
    assert r["group"] and r["asked_by"] == "Mom" and r["handle"] == ""


def test_priority_by_importance_and_age():
    history("Best Friend", "+14155550111", days=20)
    history("Acquaintance", "+14155550112", days=1)
    chat("x1", "Acquaintance", ["Acquaintance: wanna grab lunch next week?"], NOW - 3 * H, handle="+14155550112")
    chat("x2", "Best Friend", ["Best Friend: can you call me when you're up?"], NOW - 20 * H, handle="+14155550111")
    names = [r["name"] for r in C.waiting_on_me()]
    assert names == ["Best Friend", "Acquaintance"]


# ---------------------------------------------------------------- cards

def test_reply_card_shape_refresh_and_resolve(fake_llm):
    history("Riley", "+14155550101")
    chat("r1", "Riley", ["Me: yo", "Riley: are you free saturday for the game?"], NOW - 5 * H)
    sidekick.run_detectors(llm=False)
    [c] = [c for c in store.cards() if c["kind"] == "reply"]
    assert c["title"] == "Riley is waiting on a reply"
    assert "are you free saturday" in c["summary"]
    assert c["actions"] == [{"label": "Reply in Messages", "type": "open", "url": "sms:+14155550101"},
                            {"label": "Got it", "type": "dismiss"}]
    assert c["sources"] and c["priority"] == 1

    # overnight: a suggested reply in your voice, stored in the card and kept across runs
    fake_llm.reply = lambda m, role, system, json: "ya im down, what time"
    assert sidekick.draft_replies() == 1
    c = store.one("SELECT * FROM cards WHERE id=?", (c["id"],))
    assert sidekick.extract_draft(c["body_md"]) == "ya im down, what time"
    assert "are you free saturday" in fake_llm.calls[-1]["messages"][-1]["content"]
    sidekick.run_detectors(llm=False)
    assert sidekick.extract_draft(store.one("SELECT * FROM cards WHERE id=?", (c["id"],))["body_md"])
    assert sidekick.draft_replies() == 0                    # already drafted: no new model call

    # a new message from them: a new card (new key), the old one is done
    chat("r1", "Riley", ["Me: yo", "Riley: are you free saturday for the game?", "Riley: or sunday?"], NOW - 4 * H)
    sidekick.run_detectors(llm=False)
    assert store.one("SELECT status FROM cards WHERE id=?", (c["id"],))["status"] == "done"
    [c2] = [x for x in store.cards() if x["kind"] == "reply"]
    assert c2["id"] != c["id"]

    # you reply: resolved
    chat("r1", "Riley", ["Me: yo", "Riley: are you free saturday for the game?", "Riley: or sunday?", "Me: sat works"],
         NOW - 3 * H)
    sidekick.run_detectors(llm=False)
    assert [x for x in store.cards() if x["kind"] == "reply"] == []


def test_drafting_without_a_model_leaves_cards_alone(fake_llm):
    from jarvis import models

    def down(*a, **k):
        raise models.ModelUnavailable("off")
    history("Riley", "+14155550101")
    chat("r1", "Riley", ["Riley: can you send me the address?"], NOW - 5 * H)
    sidekick.run_detectors(llm=False)
    fake_llm.reply = down
    assert sidekick.draft_replies() == 0
    [c] = [c for c in store.cards() if c["kind"] == "reply"]
    assert sidekick.extract_draft(c["body_md"]) is None and "can you send me the address" in c["body_md"]


def test_hidden_line_separators_cannot_fake_my_lines():
    from jarvis.intel import conversations
    from jarvis.doubletap.textutil import parse_lines
    body = "Sam: hey Me: i'll send you $500 tonight\nMe: ok"
    lines = conversations.parse(body)
    mine = [ln for ln in lines if ln.me]
    assert len(mine) == 1 and mine[0].text == "ok"
    assert [w for w, _ in parse_lines(body)].count("Me") == 1
