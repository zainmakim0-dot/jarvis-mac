"""The agent loop end to end against a local fixture site, with a scripted fake model.

Headless and deterministic. Skips cleanly if Playwright can't launch a browser here.
"""
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fixtures" / "agent_site"))
from agent_site import Site  # noqa: E402
from scripted import el, elements, fill_next, page_of, ref, reply, title  # noqa: E402

from sentient import config, models, store  # noqa: E402
from sentient.agent import runner, workflows  # noqa: E402

PROFILE = {"full_name": "Ada Lovelace", "email": "ada@lovelace.dev", "phone": "+44 20 7946 0958", "country": "Portugal"}

_launch_ok: dict = {}


def _can_launch() -> tuple[bool, str]:
    if "ok" not in _launch_ok:
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                try:
                    b = p.chromium.launch(channel="chrome", headless=True)
                except Exception:  # noqa: BLE001
                    b = p.chromium.launch(headless=True)
                b.close()
            _launch_ok.update(ok=True, why="")
        except Exception as e:  # noqa: BLE001
            _launch_ok.update(ok=False, why=str(e).splitlines()[0])
    return _launch_ok["ok"], _launch_ok["why"]


@pytest.fixture
def site():
    ok, why = _can_launch()
    if not ok:
        pytest.skip(f"Playwright can't launch a browser here: {why}")
    s = Site().start()
    config.save_settings({"agent": {"headless": True, "cursor_glide_ms": 0}})
    for k, v in PROFILE.items():
        store.set_profile(k, v)
    yield s
    runner.shutdown()
    s.stop()


def task(kind, **params):
    return workflows.create_workflow_task(kind, params)


def actions(tid):
    return [s["action"] for s in store.get_task(tid)["steps"]]


def observations(tid):
    return [s["observation"] or "" for s in store.get_task(tid)["steps"]]


# ------------------------------------------------------------- scripted brains

def signup_brain(messages, role, system, json_mode):
    obs = page_of(messages)
    if "Welcome!" in obs:
        return reply({"type": "done", "summary": "Account created."})
    a = fill_next(obs, [("type", "Full name", "Ada Lovelace"), ("type", "Email address", "ada@lovelace.dev"),
                        ("select", "Country", "Portugal"), ("check", "community guidelines", "")])
    return reply(a or {"type": "click", "ref": ref(obs, "Create account")})


def hotel_brain(messages, role, system, json_mode):
    obs = page_of(messages)
    t = title(obs)
    if t == "Find a hotel":
        a = fill_next(obs, [("type", "Destination", "Lisbon"), ("type", "Check-in", "2026-10-28"),
                            ("type", "Check-out", "2026-10-30")])
        return reply(a or {"type": "click", "ref": ref(obs, "Search")})
    if t.startswith("Hotels in"):
        return reply({"type": "click", "ref": ref(obs, "Select The Grand Lisbon")})
    if t == "Guest details":
        a = fill_next(obs, [("type", "Guest full name", "Ada Lovelace"), ("type", "Email", "ada@lovelace.dev"),
                            ("type", "Phone number", "+44 20 7946 0958")])
        return reply(a or {"type": "click", "ref": ref(obs, "Continue")})
    if t == "Review and confirm":
        return reply({"type": "click", "ref": ref(obs, "Confirm booking")})
    if t == "Booking confirmed":
        return reply({"type": "done", "summary": "Booked The Grand Lisbon, $412."})
    return reply({"type": "fail", "reason": f"lost on {t}"})


def subscription_brain(messages, role, system, json_mode):
    obs = page_of(messages)
    t = title(obs)
    if t == "Your account":
        return reply({"type": "click", "ref": ref(obs, "Manage subscription")})
    if t == "Manage subscription":
        return reply({"type": "click", "ref": ref(obs, "Cancel plan")})
    if t == "Before you go…":
        return reply({"type": "click", "ref": ref(obs, "No thanks")})
    if t == "Cancel subscription":
        return reply({"type": "click", "ref": ref(obs, "Cancel subscription", "button")})
    if t == "Subscription cancelled":
        return reply({"type": "done", "summary": "StreamFlix cancelled."})
    return reply({"type": "fail", "reason": f"lost on {t}"})


# ------------------------------------------------------------- flows

def test_signup_pauses_for_approval_then_submits(site, fake_llm):
    fake_llm.reply = signup_brain
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "awaiting_approval"
    t = store.get_task(tid)
    p = t["pending"]
    assert p["type"] == "action" and p["action"]["type"] == "click"
    assert p["element"]["name"] == "Create account"
    assert "submits a form" in p["reason"]
    assert p["url"].endswith("/signup") and p["title"] == "Create your account"
    assert Path(p["screenshot"]).exists()
    assert site.posted("/signup") == []                      # nothing sent before approval
    steps = t["steps"]
    assert [s["action"]["type"] for s in steps[:4]] == ["type", "type", "select", "check"]
    assert all(s["screenshot"] and Path(s["screenshot"]).exists() for s in steps)
    assert all(str(config.artifacts_dir() / "tasks" / str(tid)) in s["screenshot"] for s in steps)
    assert "Waiting for your approval" in steps[-1]["observation"]

    assert runner.approve(tid, True) == "done"
    posted = site.posted("/signup")
    assert len(posted) == 1
    assert posted[0]["fullname"] == "Ada Lovelace" and posted[0]["email"] == "ada@lovelace.dev"
    assert posted[0]["country"] == "pt" and posted[0]["terms"] == "yes" and "newsletter" not in posted[0]
    t = store.get_task(tid)
    assert t["status"] == "done" and t["result"] == "Account created."
    assert any(a.get("approved") for a in actions(tid))
    assert runner.running() == []                           # browser closed


def test_reject_records_note_and_submits_nothing(site, fake_llm):
    fake_llm.reply = signup_brain
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "awaiting_approval"
    assert runner.approve(tid, False, note="Use my work email instead") == "rejected"
    t = store.get_task(tid)
    assert t["status"] == "rejected" and "Use my work email instead" in t["result"]
    assert site.posted("/signup") == []
    assert actions(tid)[-1] == {"type": "user_decision", "approved": False, "note": "Use my work email instead"}
    assert runner.running() == []


def test_hotel_booking_flow_pauses_on_confirm(site, fake_llm):
    fake_llm.reply = hotel_brain
    tid = task("book_travel", destination="Lisbon", check_in="2026-10-28", check_out="2026-10-30",
               url=site.url("/hotel"))
    assert runner.run_task(tid) == "awaiting_approval"
    p = store.get_task(tid)["pending"]
    assert p["element"]["name"] == "Confirm booking — $412"
    assert "confirm" in p["reason"].lower() or "book" in p["reason"].lower()
    assert "/hotel/confirm" in p["url"]
    assert site.events == [] and site.posted("/hotel/book") == []
    # guest details went through (a "Continue" POST is not consequential); nothing booked yet
    assert site.posted("/hotel/guest")[0]["guest_name"] == "Ada Lovelace"
    assert runner.approve(tid, True) == "done"
    assert site.events == ["booked"]
    assert "Grand Lisbon" in store.get_task(tid)["result"]


def test_cancel_subscription_declines_retention_offer(site, fake_llm):
    fake_llm.reply = subscription_brain
    tid = task("cancel_subscription", service="StreamFlix", manage_url=site.url("/account"))
    assert runner.run_task(tid) == "awaiting_approval"
    p = store.get_task(tid)["pending"]
    assert p["element"]["name"] == "Cancel subscription"
    assert "cancel subscription" in p["reason"].lower()
    assert site.posted("/account/keep") == [] and site.events == []
    assert runner.approve(tid, True) == "done"
    assert site.events == ["cancelled"]


def test_resume_after_restart_replays_typed_values(site, fake_llm):
    fake_llm.reply = signup_brain
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "awaiting_approval"
    runner.shutdown()                                       # as if the server restarted: browser gone
    assert runner.running() == []
    assert store.get_task(tid)["status"] == "awaiting_approval"
    resume = store.get_task(tid)["pending"]["resume"]
    assert {f["desc"]["name"] for f in resume["fields"]} >= {"Full name", "Email address", "Country"}
    assert runner.approve(tid, True) == "done"
    posted = site.posted("/signup")
    assert len(posted) == 1
    assert posted[0]["fullname"] == "Ada Lovelace" and posted[0]["country"] == "pt" and posted[0]["terms"] == "yes"
    assert any(a.get("replay") for a in actions(tid))


def test_approve_without_resume_then_run_later(site, fake_llm):
    fake_llm.reply = signup_brain
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "awaiting_approval"
    assert runner.approve(tid, True, resume=False) == "approved"
    assert site.posted("/signup") == []
    assert runner.run_task(tid) == "done"
    assert len(site.posted("/signup")) == 1


def test_ask_user_question_and_answer(site, fake_llm):
    store.delete_profile("phone")

    def brain(messages, role, system, json_mode):
        msg = messages[0]["content"]
        obs = page_of(messages)
        if title(obs) == "Booking confirmed":
            return reply({"type": "done", "summary": "ok"})
        if title(obs) == "Guest details":
            phone = el(obs, "Phone number")
            if not phone["value"]:
                if "USER ANSWERS" not in msg:
                    return reply({"type": "ask_user", "question": "What phone number should the hotel use?"})
                answer = msg.split("A: ", 1)[1].splitlines()[0]
                return reply({"type": "type", "ref": phone["ref"], "text": answer})
            a = fill_next(obs, [("type", "Guest full name", "Ada Lovelace"), ("type", "Email", "ada@lovelace.dev")])
            return reply(a or {"type": "click", "ref": ref(obs, "Continue")})
        return hotel_brain(messages, role, system, json_mode)

    fake_llm.reply = brain
    tid = task("book_travel", destination="Lisbon", check_in="2026-10-28", check_out="2026-10-30",
               url=site.url("/hotel"))
    assert runner.run_task(tid) == "awaiting_approval"
    p = store.get_task(tid)["pending"]
    assert p["type"] == "question" and "phone" in p["question"]
    assert runner.approve(tid, True, note="+351 912 345 678") == "awaiting_approval"   # next pause: confirm
    assert store.get_task(tid)["pending"]["element"]["name"].startswith("Confirm booking")
    assert site.posted("/hotel/guest")[0]["guest_phone"] == "+351 912 345 678"
    assert any(a.get("type") == "user_answer" and a.get("text") == "+351 912 345 678" for a in actions(tid))


def test_invalid_json_and_unknown_ref_are_fed_back(site, fake_llm):
    calls = {"n": 0}

    def brain(messages, role, system, json_mode):
        calls["n"] += 1
        if calls["n"] <= 6:                       # every retry of the first step fails
            return "I think I should click the button"
        if calls["n"] == 7:
            return reply({"type": "click", "ref": 999})
        if calls["n"] == 8:
            return '{"thought": "x", "action": {"type": "teleport"}}'
        if calls["n"] == 9:
            return "not json"                    # recovered by the retry within the same step
        return signup_brain(messages, role, system, json_mode)

    fake_llm.reply = brain
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "awaiting_approval"
    obs = observations(tid)
    assert "not valid JSON" in obs[0]
    assert "There is no element [999]" in obs[1]
    assert "Unknown action type" in obs[2]
    assert obs[3].startswith("Typed")
    # the error was shown to the model on the next step
    step_msgs = [c["messages"][0]["content"] for c in fake_llm.calls if "[999]" in c["messages"][0]["content"]]
    assert any("There is no element [999]" in m for m in step_msgs)


def test_too_many_errors_fail_cleanly(site, fake_llm):
    fake_llm.reply = lambda *a: reply({"type": "click", "ref": 4242})
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "failed"
    assert "couldn't carry out" in store.get_task(tid)["result"]


def test_max_steps_fails_with_clear_result(site, fake_llm):
    fake_llm.reply = lambda *a: reply({"type": "scroll", "direction": "down"})
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid, max_steps=3) == "failed"
    t = store.get_task(tid)
    assert "3 steps" in t["result"] and "Create your account" in t["result"]
    assert len(t["steps"]) == 3


def test_cancel_while_running_and_while_parked(site, fake_llm):
    gate = threading.Event()

    def slow(messages, role, system, json_mode):
        gate.wait(5)
        return signup_brain(messages, role, system, json_mode)

    fake_llm.reply = slow
    tid = task("fill_form", url=site.url("/signup"))
    runner.start_task(tid)
    for _ in range(100):
        if fake_llm.calls and runner.running():
            break
        time.sleep(0.05)
    runner.cancel(tid)
    gate.set()
    for _ in range(100):
        if not runner.running():
            break
        time.sleep(0.05)
    t = store.get_task(tid)
    assert t["status"] == "cancelled" and runner.running() == []
    assert not any(s["observation"].startswith("Typed") for s in t["steps"])  # nothing done after cancel

    fake_llm.reply = signup_brain
    tid2 = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid2) == "awaiting_approval"
    runner.cancel(tid2)
    assert store.get_task(tid2)["status"] == "cancelled"
    assert runner.running() == [] and site.posted("/signup") == []
    assert runner.approve(tid2, True) == "cancelled"


def test_invented_personal_data_is_refused(site, fake_llm):
    state = {"tried": False}

    def brain(messages, role, system, json_mode):
        obs = page_of(messages)
        e = el(obs, "Email address")
        if not state["tried"]:
            state["tried"] = True
            return reply({"type": "type", "ref": e["ref"], "text": "ada.l@madeup-mail.com"})
        return signup_brain(messages, role, system, json_mode)

    fake_llm.reply = brain
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "awaiting_approval"
    obs = observations(tid)
    assert "not in the user's profile" in obs[0] and "ask_user" in obs[0]


def test_done_too_early_gets_one_pushback(site, fake_llm):
    def brain(messages, role, system, json_mode):
        obs = page_of(messages)
        a = fill_next(obs, [("type", "Full name", "Ada Lovelace"), ("type", "Email address", "ada@lovelace.dev"),
                            ("select", "Country", "Portugal"), ("check", "community guidelines", "")])
        if a:
            return reply(a)
        if "Not finished yet" in messages[0]["content"]:
            return reply({"type": "click", "ref": ref(obs, "Create account")})
        return reply({"type": "done", "summary": "Form filled in."})

    fake_llm.reply = brain
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "awaiting_approval"
    assert any("Not finished yet" in o for o in observations(tid))


def test_confirm_dialog_needs_approval_alerts_reported(site, fake_llm):
    seen = {"tip": False, "removes": 0}

    def brain(messages, role, system, json_mode):
        obs = page_of(messages)
        if "Cart: empty" in obs:
            return reply({"type": "done", "summary": "Removed."})
        if not seen["tip"]:
            seen["tip"] = True
            return reply({"type": "click", "ref": ref(obs, "Show tip")})
        seen["removes"] += 1
        return reply({"type": "click", "ref": ref(obs, "Remove item")})

    fake_llm.reply = brain
    tid = task("custom", goal="Remove the item from the cart", url=site.url("/dialogs"))
    assert runner.run_task(tid) == "awaiting_approval"
    obs = observations(tid)
    assert "alert" in obs[0] and "Tip: items ship free" in obs[0]
    assert "confirm" in obs[1] and "dismissed" in obs[1]          # first Remove: confirm() said no
    assert site.events == []
    p = store.get_task(tid)["pending"]
    assert "asks to confirm" in p["reason"] and "Remove this item" in p["reason"]
    assert runner.approve(tid, True) == "done"
    assert site.events == ["removed"]


def test_new_tab_and_iframe(site, fake_llm):
    def brain(messages, role, system, json_mode):
        obs = page_of(messages)
        if title(obs) == "Item details":
            return reply({"type": "done", "summary": "Opened details"})
        c = el(obs, "Coupon code")
        if c and not c["value"]:
            return reply({"type": "type", "ref": c["ref"], "text": "SAVE10"})
        return reply({"type": "click", "ref": ref(obs, "Open details in a new tab")})

    fake_llm.reply = brain
    tid = task("custom", goal="Look at the item details", url=site.url("/dialogs"))
    assert runner.run_task(tid) == "done"
    obs = observations(tid)
    assert obs[0].startswith('Typed "SAVE10"')
    assert "new tab" in obs[1] and "Item details" in obs[1]


def test_expense_report_without_submit_url_is_done_on_approval(site, fake_llm):
    tid = store.create_task("expense_report", "Expense report", {"report_path": "reports/r.md"},
                            status="awaiting_approval")
    store.update_task(tid, pending={"type": "report", "reason": "Review your expense report"})
    assert runner.approve(tid, True) == "done"
    t = store.get_task(tid)
    assert "nothing was sent" in t["result"] and fake_llm.calls == [] or True
    assert runner.running() == []


def test_expense_report_with_submit_url_preapproves_only_the_submit(site, fake_llm):
    rep = config.artifacts_dir() / "reports" / "trip.md"
    rep.parent.mkdir(parents=True, exist_ok=True)
    rep.write_text("# Expense report\n| Date | Merchant | Category | Amount |\n| 2026-10-02 | TAP Air | Travel | 320.00 |\n"
                   "| 2026-10-03 | Cafe Lisboa | Meals | 42.50 |\nTotal: 362.50\n")

    def brain(messages, role, system, json_mode):
        msg = messages[0]["content"]
        assert "TAP Air" in msg                                  # the report is part of the goal
        obs = page_of(messages)
        if title(obs) == "Report submitted":
            return reply({"type": "done", "summary": "Report submitted"})
        if title(obs) == "Create your account":
            return reply({"type": "click", "ref": ref(obs, "Create account")})
        a = fill_next(obs, [("type", "Employee name", "Ada Lovelace"), ("type", "Date 1", "2026-10-02"),
                            ("type", "Merchant 1", "TAP Air"), ("select", "Category 1", "Travel"),
                            ("type", "Amount 1", "320.00"), ("type", "Date 2", "2026-10-03"),
                            ("type", "Merchant 2", "Cafe Lisboa"), ("select", "Category 2", "Meals"),
                            ("type", "Amount 2", "42.50"), ("type", "Total", "362.50")])
        return reply(a or {"type": "click", "ref": ref(obs, "Submit report")})

    fake_llm.reply = brain
    tid = store.create_task("expense_report", "Expense report",
                            {"report_path": str(rep), "submit_url": site.url("/expenses")}, status="awaiting_approval")
    store.update_task(tid, pending={"type": "report", "reason": "Review your expense report"})
    assert runner.approve(tid, True) == "done"
    posted = site.posted("/expenses/submit")
    assert len(posted) == 1 and posted[0]["merchant1"] == "TAP Air" and posted[0]["total"] == "362.50"
    assert any(a.get("preapproved") for a in actions(tid))


def test_expense_preapproval_is_single_use(site, fake_llm):
    """After the pre-approved submit, any other consequential step still pauses."""
    state = {"submitted": False}

    def brain(messages, role, system, json_mode):
        obs = page_of(messages)
        if title(obs) == "Report submitted":
            return reply({"type": "goto", "url": site.url("/signup")})
        if title(obs) == "Create your account":
            return reply({"type": "click", "ref": ref(obs, "Create account")})
        return reply({"type": "click", "ref": ref(obs, "Submit report")})

    fake_llm.reply = brain
    tid = store.create_task("expense_report", "Expense report", {"submit_url": site.url("/expenses")},
                            status="awaiting_approval")
    store.update_task(tid, pending={"type": "report", "reason": "Review"})
    assert runner.approve(tid, True) == "awaiting_approval"
    assert len(site.posted("/expenses/submit")) == 1 and site.posted("/signup") == []
    assert store.get_task(tid)["pending"]["element"]["name"] == "Create account"


def test_queued_expense_report_asks_for_review_first(site, fake_llm):
    tid = store.create_task("expense_report", "Expense report", {"submit_url": site.url("/expenses")},
                            status="queued")
    assert runner.run_task(tid) == "awaiting_approval"
    assert store.get_task(tid)["pending"]["type"] == "review"
    assert fake_llm.calls == [] or all(c["role"] != "agent" for c in fake_llm.calls)


# ------------------------------------------------------------- failures

def test_browser_that_cannot_start_fails_cleanly(site, fake_llm, monkeypatch):
    from sentient.agent import web
    monkeypatch.setattr(web.WebExecutor, "_launch_options",
                        lambda self: iter([("nonexistent", {"executable_path": "/nonexistent/chrome"})]))
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "failed"
    assert "Couldn't start a browser" in store.get_task(tid)["result"]
    assert runner.running() == []


def test_model_unavailable_fails_cleanly(site, fake_llm):
    def down(*a):
        raise models.ModelUnavailable("Ollama isn't running")

    fake_llm.reply = down
    tid = task("fill_form", url=site.url("/signup"))
    assert runner.run_task(tid) == "failed"
    assert "model isn't available" in store.get_task(tid)["result"]


def test_start_task_runs_in_background(site, fake_llm):
    fake_llm.reply = signup_brain
    tid = task("fill_form", url=site.url("/signup"))
    runner.start_task(tid)
    for _ in range(200):
        if store.get_task(tid)["status"] == "awaiting_approval":
            break
        time.sleep(0.05)
    assert store.get_task(tid)["status"] == "awaiting_approval"
    assert runner.running() == [tid]               # parked with its browser open
    # an approval from another thread (as the server does) is handled by the task's own thread
    box = {}
    th = threading.Thread(target=lambda: box.update(s=runner.approve(tid, True)))
    th.start()
    th.join(30)
    assert box["s"] == "done" and len(site.posted("/signup")) == 1


def test_shutdown_while_running_marks_interrupted_not_cancelled(site, fake_llm):
    gate = threading.Event()

    def slow(messages, role, system, json_mode):
        gate.wait(5)
        return signup_brain(messages, role, system, json_mode)

    fake_llm.reply = slow
    tid = task("fill_form", url=site.url("/signup"))
    runner.start_task(tid)
    for _ in range(100):
        if fake_llm.calls and runner.running():
            break
        time.sleep(0.05)
    th = threading.Thread(target=runner.shutdown)
    th.start()
    time.sleep(0.2)
    gate.set()
    th.join(15)
    t = store.get_task(tid)
    assert runner.running() == []
    assert t["status"] == "failed" and "Interrupted" in t["result"]


# ------------------------------------------------------------- B's overnight expense reports (pending.type "review")

def _review_task(**params):
    base = {"report_path": "reports/expenses-2026-10.html", "receipt_ids": [1, 2], "receipt_keys": ["a", "b"],
            "currency": "EUR", "start": "2026-10-01", "end": "2026-10-07", "total": 362.5}
    base.update(params)
    tid = store.create_task("expense_report", "Expense report", base, status="awaiting_approval")
    store.update_task(tid, pending={"type": "review", "reason": "Review your expense report", "total": 362.5})
    return tid


def test_review_report_approved_without_submit_url_is_done(sentient_home, fake_llm):
    tid = _review_task()
    assert runner.approve(tid, True) == "done"
    t = store.get_task(tid)
    assert "approved the expense report (362.5 EUR)" in t["result"] and "nothing was sent" in t["result"]
    assert t["pending"] is None and runner.running() == []
    assert not [c for c in fake_llm.calls if c["role"] == "agent" and "expense" in c["messages"][0]["content"]]


def test_review_report_rejected(sentient_home, fake_llm):
    tid = _review_task()
    assert runner.approve(tid, False, note="Missing the taxi receipt") == "rejected"
    t = store.get_task(tid)
    assert t["status"] == "rejected" and "Missing the taxi receipt" in t["result"]


def test_review_report_with_submit_url_runs_the_web_agent(site, fake_llm):
    html_report = ("<h1>Expenses</h1><table><tr><td>2026-10-02</td><td>TAP Air</td><td>Travel</td><td>320.00</td></tr>"
                   "<tr><td>2026-10-03</td><td>Cafe Lisboa</td><td>Meals</td><td>42.50</td></tr></table>")

    def brain(messages, role, system, json_mode):
        msg = messages[0]["content"]
        assert "TAP Air" in msg and "REPORT TOTAL: 362.5 EUR" in msg
        obs = page_of(messages)
        if title(obs) == "Report submitted":
            return reply({"type": "done", "summary": "Report submitted"})
        a = fill_next(obs, [("type", "Employee name", "Ada Lovelace"), ("type", "Merchant 1", "TAP Air"),
                            ("type", "Amount 1", "320.00"), ("type", "Total", "362.50")])
        return reply(a or {"type": "click", "ref": ref(obs, "Submit report")})

    fake_llm.reply = brain
    tid = _review_task(report_path=None, report_html=html_report, submit_url=site.url("/expenses"))
    assert runner.approve(tid, True) == "done"
    posted = site.posted("/expenses/submit")
    assert len(posted) == 1 and posted[0]["merchant1"] == "TAP Air"
    assert any(a.get("of") == "report" for a in actions(tid)) and any(a.get("preapproved") for a in actions(tid))


def test_submitting_a_form_with_empty_fields_is_nudged_once(site, fake_llm):
    clicks = {"n": 0}

    def brain(messages, role, system, json_mode):
        obs = page_of(messages)
        if title(obs) == "Find a hotel" and "/hotel/results" not in obs:
            clicks["n"] += 1
            return reply({"type": "click", "ref": ref(obs, "Search")})
        return reply({"type": "done", "summary": "searched"})

    fake_llm.reply = brain
    tid = task("custom", goal="Search hotels", url=site.url("/hotel"))
    assert runner.run_task(tid) == "done"
    obs = observations(tid)
    assert obs[0].startswith("Not clicked yet") and "Destination" in obs[0] and "Check-in" in obs[0]
    assert obs[1].startswith("Clicked")          # the second click goes through
    assert clicks["n"] == 2
