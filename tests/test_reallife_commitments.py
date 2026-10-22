"""Commitments in casual texts (synthetic data): rules, the bounded LLM pass, and task cards."""
from datetime import date, datetime

import pytest

from jarvis import store
from jarvis.intel import extract as X
from jarvis.intel import sidekick

NOW = datetime(2026, 10, 21, 9, 0).timestamp()      # a Wednesday
REF = date(2026, 10, 21)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setenv("JARVIS_NOW", str(NOW))


def at(d, h=12, m=0) -> float:
    return datetime(2026, 10, d, h, m).timestamp()


def chat(ext, name, lines, ts, handle="+14155550101", group=False):
    body = "\n".join(lines)
    meta = {"chat": name, "chat_guid": f"iMessage;-;{handle}", "handles": [handle] if not group else [handle, "+1415555099"],
            "from_me": sum(1 for ln in lines if ln.startswith("Me:")), "group": group}
    it = store.Item("messages", ext, "message", name, body, ts, None if group else f"{name} <{handle}>",
                    meta["handles"], f"sms:{handle}", meta)
    return store.upsert_item(it)[0]


@pytest.mark.parametrize("text,due", [
    ("ill send it tmrw", "2026-10-22"),
    ("i'll get you the notes tmrw", "2026-10-22"),
    ("imma call you after work", "2026-10-21"),
    ("gonna send it tonight", "2026-10-21"),
    ("send it tonight", "2026-10-21"),
    ("call you after work", "2026-10-21"),
    ("be there at 7", "2026-10-21"),
    ("lemme ask my mom", None),
    ("ya ill bring the charger 👍", None),
    ("Ill try to finish it by friday", "2026-10-23"),
    ("k u ask james ill ask jonah", None),
    ("I’ll pick up the cake tomorrow", "2026-10-22"),
])
def test_casual_commitments_found(text, due):
    c = X.casual_commitment(text, REF)
    assert c is not None, text
    assert c.get("due") == due
    assert "👍" not in c["text"] and c["text"][0].isupper()


@pytest.mark.parametrize("text", [
    "should i call him?", "will u send it?", "if you want ill send it", "i might call later", "i already sent it",
    "he said hell send it", "ill be honest thats mid", "ill never do that", "im not gonna go", "it will be fun",
    "ur gonna get killed", "lol", "Darts", "I was gonna call you", "ill see if i can", "let me know", "ill think about it",
    "i'll prolly watch a bit of it", "so she will pick it up", "omw", "“ill send it tmrw” is what he said",
    "do this for me and I'll check it later " * 8,         # a long paste / prompt
])
def test_not_commitments(text):
    assert X.casual_commitment(text, REF) is None


def test_agreeing_to_a_request_is_a_commitment():
    c = X.casual_commitment("will do", REF, prev_other="can you text me when you're close")
    assert c and "text me when you're close" in c["text"] and c["kind"] == "agree"
    assert X.casual_commitment("ok", REF, prev_other="can you text me") is None
    assert X.casual_commitment("will do", REF, prev_other="lol same") is None


def test_rules_on_a_chat_day_item():
    iid = chat("c1", "Jamie", ["Jamie: can u bring the speaker sat", "Me: ya ill bring it saturday",
                               "Jamie: also did you finish the essay?", "Me: not yet lol",
                               "Me: ill send u my notes tmrw"], at(20, 21))
    X.extract_pending()
    tasks = [x["data"] for x in store.extractions("task")]
    assert {t["text"] for t in tasks} == {"I'll bring it saturday", "I'll send u my notes tomorrow"}
    by = {t["text"]: t for t in tasks}
    assert by["I'll bring it saturday"]["due"] == "2026-10-24"       # relative to the message day (Tue)
    assert by["I'll send u my notes tomorrow"]["due"] == "2026-10-21"
    assert all(t["from"] == "Jamie" for t in tasks)
    assert store.get_item(iid)["extracted_at"]


def test_old_texts_only_get_the_strict_rule():
    chat("old", "Jamie", ["Me: ill send it later", "Me: i'll send the form on friday"], at(1, 12) - 30 * 86400)
    X.extract_pending()
    assert [x["data"]["text"] for x in store.extractions("task")] == ["I'll send the form on friday"]


def test_bot_and_self_chats_make_no_tasks():
    long = "Here is a detailed answer with several steps you can follow to get this done properly today. " * 2
    lines = []
    for i in range(14):
        lines += [f"Me: question {i} about my homework, ill check it later", f"Helper: {long}"]
    chat("bot", "Helper", lines, at(20), handle="helper@bots.example")
    X.extract_pending()
    assert store.extractions("task") == []


# ---------------------------------------------------------------- the LLM pass

def test_llm_pass_refines_validates_and_never_invents_dates(fake_llm):
    chat("c2", "Priya", ["Priya: are we still on for the poster?", "Me: ya ill print the poster tmrw",
                         "Priya: also can you grab the tape", "Me: i got you",
                         "Me: send me the logo pls"], at(20, 18))
    X.extract_pending()

    def reply(messages, role, system, json):
        assert role == "fast" and json
        text = messages[-1]["content"]
        assert "ME: ya ill print the poster tmrw" in text
        return ('{"commitments": ['
                '{"line": 1, "task": "Print the poster for Priya", "to": "Priya", "due": "2026-12-25"},'
                '{"line": 3, "task": "Grab the tape", "to": "Priya"},'
                '{"line": 4, "task": "Send the logo", "to": "Priya"},'          # that's a request *to* Priya
                '{"line": 2, "task": "Grab tape"},'                             # not the user's line
                '{"line": 1, "task": "Book flights to Paris"}]}')               # not grounded
    fake_llm.reply = reply
    st = X.messages_pass()
    assert st["calls"] == 1
    tasks = {x["data"]["text"]: x for x in store.extractions("task")}
    assert set(tasks) == {"Print the poster for Priya", "Grab the tape"}
    assert tasks["Print the poster for Priya"]["data"]["due"] == "2026-10-21"    # from the words, not the model
    assert tasks["Print the poster for Priya"]["method"] == "llm"
    assert tasks["Print the poster for Priya"]["data"]["rule_text"] == "I'll print the poster tomorrow"
    assert "due" not in tasks["Grab the tape"]["data"]
    # resumable: the same content is never sent twice
    assert X.messages_pass()["calls"] == 0


def test_llm_pass_rejection_hides_rule_hit(fake_llm):
    chat("c3", "Sam", ["Sam: lol", "Me: ill be there in spirit haha", "Me: ill do the dishes"], at(20, 18))
    X.extract_pending()
    assert [x["data"]["text"] for x in store.extractions("task")] == ["I'll do the dishes"]
    fake_llm.reply = lambda *a: '{"commitments": []}'
    assert X.messages_pass()["rejected"] == 1
    [x] = store.extractions("task")
    assert x["confidence"] < sidekick.TASK_MIN_CONFIDENCE and x["data"]["llm_rejected"]
    assert sidekick.detect_tasks() == []


def test_llm_pass_is_bounded_per_run_and_resumes(fake_llm):
    for d in range(10, 21):
        chat(f"b{d}", f"Friend {d}", [f"Friend {d}: you coming?", "Me: ya ill bring snacks tonight"], at(d, 20),
             handle=f"+1415555{d:04d}")
    X.extract_pending()
    fake_llm.reply = lambda *a: '{"commitments": []}'
    run = store.start_run("overnight")
    assert X.messages_pass(budget=4)["calls"] == 4
    assert X.messages_pass(budget=4)["calls"] == 0          # same run: budget spent
    store.finish_run(run, "ok", {})
    store.start_run("overnight")
    assert X.messages_pass(budget=4)["calls"] == 4          # next run picks up where it stopped
    assert len(fake_llm.calls) == 8
    first = fake_llm.calls[0]["messages"][-1]["content"]
    assert "Friend 20" in first                              # newest first


def test_llm_pass_without_model_keeps_rules(fake_llm):
    from jarvis import models

    def down(*a, **k):
        raise models.ModelUnavailable("off")
    chat("c4", "Lee", ["Lee: dinner fri?", "Me: ill book a table for friday"], at(20, 18))
    X.extract_pending()
    fake_llm.reply = down
    st = X.messages_pass()
    assert st["calls"] == 1 and st["llm_available"] is False
    assert [x["data"]["text"] for x in store.extractions("task")] == ["I'll book a table for friday"]
    assert X.messages_pass()["calls"] == 1                  # not marked done: retried next time


# ---------------------------------------------------------------- task cards

def test_task_cards_from_texts():
    chat("t1", "Jamie", ["Me: ill send u the notes tmrw"], at(20, 21))
    chat("t2", "Nina", ["Me: ill bring the board games"], at(19, 21), handle="+14155550102")
    chat("t3", "Ola", ["Me: ill return your hoodie"], at(5, 21), handle="+14155550103")       # undated, 16 days old
    chat("t4", "Max", ["Me: ill pay you back tmrw"], at(10, 21), handle="+14155550104")       # due Oct 11: stale
    X.extract_pending()
    cards = {c["title"]: c for c in sidekick.detect_tasks()}
    assert set(cards) == {"I'll send u the notes tomorrow", "I'll bring the board games"}
    dated = cards["I'll send u the notes tomorrow"]
    assert dated["due_ts"] and "Jamie" in dated["summary"] and dated["priority"] == 1
    undated = cards["I'll bring the board games"]
    assert undated["due_ts"] is None and "no date" in undated["summary"].lower() and undated["priority"] == 2
