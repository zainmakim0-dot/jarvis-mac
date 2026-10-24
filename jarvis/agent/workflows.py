"""Task kinds the agent knows how to do, and how each one becomes a goal for the model.

Every goal bakes in the same promise: Jarvis prepares everything, but the final
submit / pay / book / confirm is the user's call. The agent *asks* for it by attempting
the action; the policy turns that attempt into an approval request.
"""
from __future__ import annotations

import string

from .. import store

FINAL_STEP_RULE = (
    "Prepare everything, but do not perform the final submit/pay/book/confirm yourself — that "
    "requires the user's approval. When only that final step is left, click its button: Jarvis "
    "pauses and asks the user before anything is actually submitted."
)

WORKFLOWS: dict[str, dict] = {
    "fill_form": {
        "title": "Fill in a form",
        "description": "Open a web form and fill it with your details; you approve the submit.",
        "params": ["url", "instructions"],
        "goal": ("Fill in the form at {url} for the user. {instructions} Use the user's profile for personal "
                 "details and fill every field you have data for. " + FINAL_STEP_RULE),
        "start_url": "{url}",
        "executor": "web",
    },
    "book_travel": {
        "title": "Book travel",
        "description": "Find and prepare a hotel booking for your dates; you approve the booking.",
        "params": ["destination", "check_in", "check_out", "url", "notes"],
        "goal": ("Book a hotel in {destination} for the user, checking in {check_in} and checking out "
                 "{check_out}. {notes} Search with these dates, pick a suitable option, enter the guest "
                 "details from the user's profile, and continue to the final booking step. " + FINAL_STEP_RULE),
        "start_url": "{url}",
        "executor": "web",
    },
    "cancel_subscription": {
        "title": "Cancel a subscription",
        "description": "Go to the service's account page and get the cancellation ready; you approve it.",
        "params": ["service", "manage_url"],
        "goal": ("Cancel the user's {service} subscription. Open the account / manage-subscription page, find "
                 "the cancellation option and go through the steps (decline retention offers). " + FINAL_STEP_RULE),
        "start_url": "{manage_url}",
        "executor": "web",
    },
    "expense_report": {
        "title": "Submit an expense report",
        "description": "Review a compiled expense report; if a submit URL is set, Jarvis files it after you approve.",
        "params": ["report_path", "submit_url"],
        "goal": ("Submit the user's expense report at {submit_url}. Enter every line of the report below into the "
                 "form (date, merchant, category, amount) plus the report totals, then submit it. The user already "
                 "reviewed and approved this report, so you may click the final submit button."),
        "start_url": "{submit_url}",
        "executor": "web",
    },
    "custom": {
        "title": "Do something on the web",
        "description": "Any goal in the browser. Consequential steps still wait for you.",
        "params": ["goal", "url"],
        "goal": "{goal} " + FINAL_STEP_RULE,
        "start_url": "{url}",
        "executor": "web",
    },
    "desktop": {
        "title": "Do something in a Mac app",
        "description": "Operate a native app through Accessibility (needs Accessibility permission).",
        "params": ["app", "goal"],
        "goal": ("In the macOS app {app}: {goal} Work through the app's controls. Do not send, save over, "
                 "delete or confirm anything yourself — when only that final step is left, press its button and "
                 "Jarvis will ask the user for approval first."),
        "executor": "desktop",
    },
    "task": {
        "title": "Give Jarvis a task",
        "description": "Say what you want done. Jarvis works in the background — in its own browser or straight in "
                       "the Mac app — so you can keep using your Mac. It asks before anything that sends, pays or "
                       "deletes, and asks before it ever needs your screen.",
        "params": ["goal", "app", "url"],
        # filled per mode (params.mode, decided by agent/router.py when the task is created)
        "goal": "{goal}",
        "executor": "web",
    },
    "takeover": {
        "title": "Take over my Mac",
        "description": "Jarvis drives your real mouse and keyboard in any app while you watch. Press esc to stop; "
                       "it asks before anything that sends, pays or deletes.",
        "params": ["goal"],
        "goal": ("{goal} You are controlling the user's real Mac: the real mouse pointer and keyboard, in whatever "
                 "app is in front, while the user watches. Work one small step at a time and announce each step "
                 "in a few words in your thought (it is shown on screen). Stay on the task: don't open, close or "
                 "change anything the goal doesn't need. Sending, paying, buying, deleting, quitting or confirming "
                 "is the user's call — when such a step is next, do it and Jarvis asks the user for approval "
                 "first. When the goal is reached, reply done with the result."),
        "executor": "screen",
        # Fill with Jarvis (params.fill): the same takeover, but it fills fields and never submits.
        "fill_goal": ("{goal} You are controlling the user's real Mac — the real mouse pointer and keyboard — "
                      "in {app} only, while the user watches. Work one field at a time: type into a field with "
                      "its ref (one type action per field), using the exact values from the USER PROFILE. Skip "
                      "fields you have no data for, password fields and the security code. Never press Return and "
                      "never click Pay, Buy, Place order, Submit or Continue. When every field you can fill is "
                      "filled, reply done listing what you filled."),
    },
}


class _Blank(dict):
    def __missing__(self, key):  # unknown / missing params render as empty text
        return ""


def _render(template: str, params: dict) -> str:
    vals = _Blank({k: ("" if v is None else str(v)) for k, v in (params or {}).items()})
    out = string.Formatter().vformat(template, (), vals)
    return " ".join(out.split())  # collapse the gaps left by empty params


# "Give Jarvis a task": how each routed mode becomes a goal and an executor
TASK_MODES = {"web": ("custom", "web"), "app": ("desktop", "desktop"), "screen": ("takeover", "screen")}
WEB_START_HINT = "Start by opening the right website with goto."
USE_SCREEN_QUESTION = "This needs your screen for a moment — use it now?"


def task_mode(params: dict | None) -> str:
    m = str((params or {}).get("mode") or "web").lower()
    return m if m in TASK_MODES else "web"


def executor_for(kind: str, params: dict | None) -> str:
    """Which executor runs a task: web | desktop | screen."""
    if kind == "task":
        return TASK_MODES[task_mode(params)][1]
    return (WORKFLOWS.get(kind) or {}).get("executor", "web")


def goal_for(kind: str, params: dict) -> str:
    if kind == "task":
        p = dict(params or {})
        base = TASK_MODES[task_mode(p)][0]
        if base == "custom" and not p.get("url"):
            p["goal"] = f"{p.get('goal') or ''} {WEB_START_HINT}"
        return goal_for(base, p)
    w = WORKFLOWS.get(kind) or WORKFLOWS["custom"]
    if kind == "takeover" and is_fill(params) and w.get("fill_goal"):
        return _render(w["fill_goal"], dict(params, app=(params or {}).get("app") or "the browser"))
    return _render(w["goal"], params)


def is_fill(params: dict | None) -> bool:
    """A "Fill with Jarvis" takeover (fills a web form, never submits)."""
    v = (params or {}).get("fill")
    return v is True or str(v).lower() in ("true", "1", "yes")


def start_url_for(kind: str, params: dict) -> str | None:
    if kind == "task":
        url = str((params or {}).get("url") or "").strip()
        return url or None if task_mode(params) == "web" else None
    w = WORKFLOWS.get(kind) or {}
    if "start_url" not in w:
        return None
    url = _render(w["start_url"], params).strip()
    return url or None


def title_for(kind: str, params: dict) -> str:
    p = params or {}
    if kind == "fill_form":
        return f"Fill form at {p.get('url') or 'a web page'}"
    if kind == "book_travel":
        dest = p.get("destination") or "your trip"
        dates = f" ({p['check_in']} → {p['check_out']})" if p.get("check_in") and p.get("check_out") else ""
        return f"Book a hotel in {dest}{dates}"
    if kind == "cancel_subscription":
        return f"Cancel {p.get('service') or 'subscription'}"
    if kind == "expense_report":
        return "Submit expense report"
    if kind == "desktop":
        g = (p.get("goal") or "").strip()
        return f"{p.get('app') or 'Mac app'}: {g[:60]}" if g else f"Use {p.get('app') or 'a Mac app'}"
    if kind == "task":
        g = " ".join(str(p.get("goal") or "").split())
        short = f"{g[:70]}{'…' if len(g) > 70 else ''}"
        mode = task_mode(p)
        if mode == "app" and p.get("app"):
            return f"{p['app']}: {short}"
        if mode == "screen":
            return f"On your screen: {short}"
        return short or "A task for Jarvis"
    if kind == "takeover" and is_fill(p):
        return f"Fill the form in {p.get('app') or 'the browser'}" + (f" on {p['host']}" if p.get("host") else "")
    if kind == "takeover":
        g = " ".join(str(p.get("goal") or "").split())
        return f"Take over: {g[:70]}{'…' if len(g) > 70 else ''}"
    g = (p.get("goal") or "").strip()
    return g[:80] or WORKFLOWS.get(kind, {}).get("title", kind)


def create_workflow_task(kind: str, params: dict, card_id: int | None = None, status: str = "queued") -> int:
    if kind not in WORKFLOWS:
        raise ValueError(f"unknown workflow {kind!r} (known: {', '.join(WORKFLOWS)})")
    params = {k: v for k, v in (params or {}).items() if v not in (None, "")}
    if kind == "custom" and not params.get("goal"):
        raise ValueError("custom tasks need a goal")
    if kind == "desktop" and not (params.get("app") and params.get("goal")):
        raise ValueError("desktop tasks need an app and a goal")
    pending = None
    if kind == "task":
        params, pending = _routed(params)
        if pending is not None:
            status = "awaiting_approval"
    if kind == "takeover":
        goal = " ".join(str(params.get("goal") or "").split())
        if not goal:
            raise ValueError("tell Jarvis what to do on your Mac")
        if len(goal) > 1000:
            raise ValueError("that goal is too long (1,000 characters at most)")
        params["goal"] = goal
    tid = store.create_task(kind, title_for(kind, params), params, status=status, card_id=card_id)
    if pending is not None:
        store.update_task(tid, pending=pending)
    store.log_activity("task", f"Task #{tid} created: {title_for(kind, params)}", {"task_id": tid, "kind": kind})
    return tid


def _routed(params: dict) -> tuple[dict, dict | None]:
    """Validate a "Give Jarvis a task" goal and decide web / app / screen (unless params.mode is given).
    Returns (params, pending): screen mode never starts by itself — it waits for "use my screen?"."""
    from . import router
    p = dict(params)
    goal = " ".join(str(p.get("goal") or "").split())
    if not goal:
        raise ValueError("tell Jarvis what to do")
    if len(goal) > 1000:
        raise ValueError("that goal is too long (1,000 characters at most)")
    p["goal"] = goal
    for k, limit in (("app", 200), ("url", 2048)):
        if p.get(k) is not None:
            p[k] = " ".join(str(p[k]).split())[:limit] or None
            if p[k] is None:
                p.pop(k)
    if p.get("app") and len(p["app"]) > 60:
        raise ValueError("app must be an app name")
    if p.get("url") and not str(p["url"]).lower().startswith(("http://", "https://")):
        p["url"] = "https://" + str(p["url"])
    mode = str(p.get("mode") or "").lower()
    if mode not in TASK_MODES:
        r = router.route(goal, p.get("app"), p.get("url"))
        mode = r["mode"]
        p["route"] = {"by": r["by"], "reason": r["reason"]}
        if r.get("app") and not p.get("app"):
            p["app"] = r["app"]
        if r.get("url") and not p.get("url"):
            p["url"] = r["url"]
            p["url_from_goal"] = True      # found in the text, not given explicitly: not a trusted start host
    p["mode"] = mode
    if mode == "app" and not p.get("app"):
        p["mode"] = mode = "web"          # no app to work in: the browser it is
    if mode != "web":
        p.pop("url", None)
    if mode != "screen":
        return p, None
    reason = (p.get("route") or {}).get("reason") or "Jarvis can't do this in the background"
    return p, {"type": "use_screen", "question": USE_SCREEN_QUESTION, "reason": reason, "app": p.get("app"),
               "summary": "Use your screen (Take Over) for: " + goal[:120]}
