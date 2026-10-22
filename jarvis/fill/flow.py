"""From "Fill with Jarvis" to a Take Over that fills the form.

    build_goal(browser, title, fields, has_card, has_cvc, card_saved) -> str
    fill_params(state | None, app=None) -> dict            params of the takeover task
    start_fill(app=None) -> int                            used by POST /api/fill and the floating button
    start_fill_from_state(state) -> int

The takeover is restricted to the browser (params.app), runs the "fill" variant of the takeover
goal (fill fields, never submit), and carries params.fill / host / card / cvc so the runner can
apply the form rules: card placeholders need approval naming the site, the security code is
left to the user (a pause: "Type your security code, then press Resume"), passwords are refused.
"""
from __future__ import annotations

from .. import store
from .fields import CARD_KINDS, LABELS, NEVER_FILLED

GOAL_LIMIT = 980


class FillError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _q(s: str) -> str:
    return " ".join(str(s or "").replace("“", "\"").replace("”", "\"").split())


def build_goal(browser: str, title: str | None, fields: list[dict] | None = None, has_card: bool = False,
               has_cvc: bool = False, card_saved: bool = False) -> str:
    where = f"{browser} (‘{_q(title)[:80]}’)" if title else browser
    goal = (f"Fill in the form on the current page in {where} with the user's details. Fill every field you have "
            "data for, leave the rest. Do not submit, pay, or press the final button — stop and say done when the "
            "fields are filled.")
    tail = []
    if has_card:
        if card_saved:
            tail.append("Card fields: type the placeholders exactly as written — {{card_number}}, {{card_expiry}} "
                        "(or {{card_exp_month}} / {{card_exp_year}}), {{card_name}}; Jarvis puts in the real card "
                        "after asking the user.")
        else:
            tail.append("No payment card is saved in Jarvis: leave the card fields empty.")
    if has_cvc:
        tail.append("Never type the security code (CVC): the user types it.")
    hints = []
    for f in fields or []:
        k = f.get("kind")
        if not k or k in ("password",):
            continue
        lab = _q(f.get("label") or LABELS.get(k, k))[:32]
        hints.append(f"“{lab}” = {LABELS.get(k, k)}" + (" (skip)" if k in NEVER_FILLED else ""))
    text = goal + (" " + " ".join(tail) if tail else "")
    if hints:
        head = " Fields on the page: "
        room = GOAL_LIMIT - len(text) - len(head) - 1
        shown = []
        for h in hints:
            if len("; ".join(shown + [h])) > room:
                break
            shown.append(h)
        if shown:
            text += head + "; ".join(shown) + "."
    return text[:GOAL_LIMIT]


def _settings() -> dict:
    from .. import config
    return config.load_settings().get("fill", {})


def fill_params(state: dict | None, app: str | None = None) -> dict:
    from . import card
    from .watcher import is_browser_name
    browser = (state or {}).get("app") or app
    if not browser:
        raise FillError("Jarvis doesn't see a form right now. Open the page in your browser, then try again.", 409)
    if not state and not is_browser_name(browser):
        raise FillError(f"Fill with Jarvis works in web browsers (Safari, Chrome, Arc…), not {browser}.")
    kinds = (state or {}).get("kinds") or {}
    has_card = bool((state or {}).get("has_card")) or any(k in CARD_KINDS for k in kinds)
    has_cvc = bool((state or {}).get("has_cvc"))
    saved = card.has_card()
    goal = build_goal(browser, (state or {}).get("title"), (state or {}).get("fields"), has_card, has_cvc, saved)
    params = {"goal": goal, "app": browser, "fill": True, "host": (state or {}).get("host") or "",
              "card": has_card, "cvc": has_cvc}
    return {k: v for k, v in params.items() if v not in (None, "")}


def start_fill(app: str | None = None) -> int:
    """Start a fill takeover for the form detected in `app` (or the front browser)."""
    from . import watcher
    if not _settings().get("enabled", True):
        raise FillError("Fill with Jarvis is turned off (Settings › Autofill).", 409)
    state = watcher.current()
    if app and state and not _same(state.get("app"), app):
        state = None
    if state is None and app:
        state = watcher.last_for(app)
    return _start(fill_params(state, app))


def start_fill_from_state(state: dict) -> int:
    return _start(fill_params(state))


def _same(a, b) -> bool:
    n = lambda s: " ".join(str(s or "").lower().split()).removesuffix(".app")  # noqa: E731
    return bool(a) and bool(b) and (n(a) == n(b) or n(a).endswith(n(b)) or n(b).endswith(n(a)))


def _start(params: dict) -> int:
    from ..agent import runner, screen
    from ..agent.workflows import create_workflow_task
    busy = runner.active_takeover()
    if busy is not None:
        raise FillError(f"Jarvis is already in control of your Mac (task #{busy}). Stop it first.", 409)
    ok, why = screen.host_ready()
    if not ok:
        raise FillError(why, 503)
    tid = create_workflow_task("takeover", params, None)
    try:
        runner.start_task(tid)
    except runner.TakeoverBusy as e:
        store.update_task(tid, status="failed", result=str(e))
        raise FillError(str(e), 409) from e
    store.log_activity("task", f"Fill with Jarvis started in {params.get('app')}", {"task_id": tid})
    return tid
