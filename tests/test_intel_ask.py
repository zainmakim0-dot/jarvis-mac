from datetime import date

from sentient import models
from sentient.intel import ask as ask_mod
from test_intel_kb import at, kb  # noqa: F401


def test_time_window_phrases(kb):
    ref = date(2026, 10, 21)  # a Wednesday
    s, u, label = ask_mod.time_window("When is my flight next week?", ref)
    assert (s, u, label) == (at(2026, 10, 26, 0), at(2026, 11, 2, 0), "next week")
    s, u, _ = ask_mod.time_window("what's on tomorrow", ref)
    assert (s, u) == (at(2026, 10, 22, 0), at(2026, 10, 23, 0))
    s, u, _ = ask_mod.time_window("anything this week?", ref)
    assert (s, u) == (at(2026, 10, 21, 0), at(2026, 10, 26, 0))
    s, u, _ = ask_mod.time_window("meetings on Friday", ref)
    assert (s, u) == (at(2026, 10, 23, 0), at(2026, 10, 24, 0))
    assert ask_mod.time_window("who is Dana?", ref) == (None, None, None)


def test_ask_cites_and_uses_schedule_facts(kb, fake_llm):
    seen = {}

    def reply(messages, role, system, json):
        seen["prompt"], seen["system"], seen["role"] = messages[-1]["content"], system, role
        n = next(line.split("]")[0][1:] for line in seen["prompt"].splitlines()
                 if line.startswith("[") and "United trip" in line)
        return f"Your flight UA 1542 leaves SFO on Tuesday, Oct 27 at 8:05 AM [{n}]."

    fake_llm.reply = reply
    res = ask_mod.ask("When is my flight next week?")
    assert seen["role"] == "smart"
    assert "next week" in seen["system"] and "Wednesday, October 21" in seen["system"]
    assert "Fact — flight:" in seen["prompt"] and "UA 1542" in seen["prompt"]
    assert "UA 1542" in res["answer"]
    assert len(res["citations"]) == 1
    c = res["citations"][0]
    assert c["item_id"] == kb["flight_conf"]
    assert set(c) == {"n", "item_id", "title", "source", "kind", "ts"}
    assert f"[{c['n']}]" in res["answer"]


def test_ask_commitments_included(kb, fake_llm):
    seen = {}
    fake_llm.reply = lambda m, role, system, json: seen.setdefault("p", m[-1]["content"]) and "I don't know."
    res = ask_mod.ask("What did I promise to send and to whom?")
    assert "send the revised proposal" in seen["p"]
    assert res["citations"] == []


def test_ask_subscriptions_this_week(kb, fake_llm):
    seen = {}
    fake_llm.reply = lambda m, role, system, json: seen.setdefault("p", m[-1]["content"]) and "Netflix [1]."
    ask_mod.ask("Which subscriptions renew this week and how much?")
    assert "service=Netflix" in seen["p"] and "amount=22.99" in seen["p"]
    # facts inside the window lead the context; out-of-window ones may follow from plain retrieval
    p = seen["p"]
    assert p.index("service=Netflix") < p.index("service=Hulu") if "service=Hulu" in p else True


def test_ask_fallback_when_model_unavailable(kb, fake_llm):
    def down(*a, **k):
        raise models.ModelUnavailable("Ollama isn't running")

    fake_llm.reply = down
    res = ask_mod.ask("Netflix price")
    assert "couldn't reach the language model" in res["answer"]
    assert "Ollama isn't running" in res["answer"]
    assert res["citations"] and res["citations"][0]["n"] == 1
    assert "[1]" in res["answer"]
    assert any(c["item_id"] == kb["netflix_new"] for c in res["citations"])


def test_ask_empty(kb, fake_llm):
    assert ask_mod.ask("  ")["citations"] == []
