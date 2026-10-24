"""The agent loop: observe → decide → policy → act → record, with approval pauses.

    run_task(task_id, max_steps=None) -> status    blocking until the task pauses or finishes
    start_task(task_id) -> None                    same, in the background (the server uses this)
    approve(task_id, approved, note=None, resume=True) -> status
    cancel(task_id) -> None
    shutdown() -> None                             close every live browser (tests, app exit)

How a task survives an approval pause (the resume design)
----------------------------------------------------------
Every task runs on its own worker thread, which owns the task's executor (Playwright's sync
objects can only be used from the thread that created them). When the policy says an action
needs approval, the worker screenshots the page, records the step, writes
`status=awaiting_approval` and `pending={type, action, element, descriptor, reason, screenshot,
url, title, resume}`, and then *parks*: the browser stays open on the exact page with
everything typed so far, and the thread waits for a decision (up to settings.agent.park_minutes,
default 30). approve() hands the decision to that thread, which performs exactly the pending
action (on the same element, accepting a confirm() it raises, since the user approved it) and
continues the loop; reject records the note and ends the task as `rejected`.

If there is no parked worker (the server restarted, the park timed out, or approve(resume=False)
was used), approve() starts a fresh worker that *replays*: it re-opens the persistent browser
profile (cookies/logins/server session intact) at `pending.resume.url`, re-applies the values the
agent had typed/selected/ticked on that page (`pending.resume.fields`, each keyed by an element
descriptor — tag, role, name, type, id, name attribute, form action, position among look-alikes),
re-locates the pending element by its descriptor and performs the approved action. If the
element can't be found again, nothing is clicked: the agent looks at the page afresh (which
leads to a new approval request). Limitation: a page that was itself the result of a POST
without a redirect can't be re-opened by URL.

Everything the model needs for context (recent steps, the user's answers, saved notes) is read
back from task_steps, so a replayed task continues with the same memory.

Background tasks ("Give Jarvis a task", kind "task"; also custom / desktop / the other web workflows)
-----------------------------------------------------------------------------------------------------
agent/router.py decides web / app / screen when the task is created. Web and app tasks run on their own
worker threads while you keep working: the browser stays off-screen and never takes the focus (web.py),
Mac apps are worked through Accessibility without being brought forward (desktop.py). Several can run at
once — at most settings.agent.max_background_web browser tasks and max_background_app app tasks are
*working* at the same time (parked ones don't count); the rest wait as "queued" and start when a slot frees.
They never pause because you use the mouse or keyboard. A "screen" task never starts by itself: it waits
with pending.type "use_screen" ("This needs your screen for a moment — use it now?") and becomes a Take
Over only when you say yes. A site that needs you to sign in parks with pending.type "signin" (Jarvis's
browser comes on-screen for that, without taking the focus), and an app that ignores background input
asks (an approval) before it is brought to the front for one step.

Take Over (executor "screen", agent/screen.py) differs: only one runs at a time (TakeoverBusy), it
can't be replayed after a restart (it is marked failed "Interrupted"), it has a time limit
(settings.agent.takeover_max_minutes, not counting time spent waiting for you), and besides
approval / question pauses it has a *human* pause: when you touch the mouse or keyboard it parks
with pending.type="paused" until you Resume (approve) or Stop. Esc stops it at once.
"""
from __future__ import annotations

import html
import json
import logging
import queue
import re
import threading
import time
import traceback
from pathlib import Path

from .. import config, db, models, store
from . import policy, prompt, workflows
from .executor import (ActionError, Executor, ExecutorError, FocusChanged, HumanOverride, NeedsForeground, NeedsScreen,
                       StopRequested, compact)

log = logging.getLogger("jarvis.agent")

FINAL = {"done", "failed", "cancelled", "rejected"}
BOOKKEEPING = {"user_answer", "user_decision", "paused", "resumed"}
REPORT_PENDING = {"review", "report"}   # expense_report awaiting the user's review (B uses "review")
# Keys only the runner may put on an action (the model's JSON is stripped of them).
RESERVED_KEYS = {"approved", "approval", "preapproved", "interrupted", "replay", "card", "card_host", "card_last4",
                 "by", "after", "foreground"}
CVC_REASON = "Type your security code, then press Resume"
MAX_CONSECUTIVE_ERRORS = 4
JSON_RETRIES = 2

SIGNIN_RE = re.compile(r"\b(sign(ed)?[ -]?in|log(ged)?[ -]?in|login|password|passcode|credentials|two[- ]factor|2fa|"
                       r"verification code|one[- ]time code|authenticat)", re.I)

_lock = threading.RLock()
_registry: dict[int, "_Session"] = {}
_queue: list[int] = []          # background tasks waiting for a free slot (oldest first)


class _Session:
    def __init__(self, task_id: int):
        self.task_id = task_id
        self.inbox: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.stop = threading.Event()      # shutdown: close the browser but keep the task's state
        self.settled = threading.Event()
        self.waiting = False
        self.status: str | None = None
        self.thread: threading.Thread | None = None
        self.executor: Executor | None = None
        self.kind = "web"
        self.control = None                # Take Over: screen.TakeoverControl of the live executor


class TakeoverBusy(RuntimeError):
    """Another takeover is already in control of the Mac."""


class _Stop(Exception):
    def __init__(self, status: str):
        self.status = status


# ---------------------------------------------------------------- settings / small helpers

def _agent_settings() -> dict:
    try:
        return config.load_settings().get("agent", {})
    except Exception:  # noqa: BLE001
        return dict(config.DEFAULTS["agent"])


def _background() -> bool:
    return str(_agent_settings().get("background", True)).lower() not in ("false", "0", "no", "off")


def _caps() -> dict[str, int]:
    s = _agent_settings()
    out = {}
    for kind, key, default in (("web", "max_background_web", 2), ("desktop", "max_background_app", 1)):
        try:
            out[kind] = max(1, int(s.get(key, default)))
        except (TypeError, ValueError):
            out[kind] = default
    return out


def _park_seconds() -> float:
    try:
        return float(_agent_settings().get("park_minutes", 30)) * 60
    except (TypeError, ValueError):
        return 1800.0


def _shots_dir(task_id: int) -> Path:
    p = config.artifacts_dir() / "tasks" / str(task_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _steps(task_id: int) -> list[dict]:
    return (store.get_task(task_id) or {}).get("steps", [])


def _model_steps(steps: list[dict]) -> int:
    return sum(1 for s in steps if not (isinstance(s.get("action"), dict) and s["action"].get("type") in BOOKKEEPING))


def _next_n(task_id: int) -> int:
    r = store.one("SELECT COALESCE(MAX(n),0)+1 n FROM task_steps WHERE task_id=?", (task_id,))
    return int(r["n"]) if r else 1


def _set_status(task_id: int, status: str, **fields) -> str:
    """Write a status unless the user cancelled the task meanwhile. Returns the status in effect."""
    with _lock:
        t = store.get_task(task_id)
        if t and t["status"] == "cancelled" and status != "cancelled":
            return "cancelled"
        store.update_task(task_id, status=status, **fields)
        return status


def _activity(task_id: int, msg: str) -> None:
    try:
        store.log_activity("task", msg, {"task_id": task_id})
    except Exception:  # noqa: BLE001
        pass


def _executor_kind(task: dict) -> str:
    return workflows.executor_for(task["kind"], task.get("params"))


def _make_executor(task: dict) -> Executor:
    if _executor_kind(task) == "screen":
        from .screen import ScreenExecutor
        p = task.get("params") or {}
        tid = task["id"]
        return ScreenExecutor(task_id=tid, only_app=p.get("app") or None,
                              allow_keyboard=str(p.get("allow_keyboard", True)).lower() not in ("false", "0", "no"),
                              decide=lambda ok: approve(tid, ok))
    if _executor_kind(task) == "desktop":
        from .desktop import DesktopExecutor
        return DesktopExecutor(task_id=task["id"], app=(task.get("params") or {}).get("app"),
                               background=_background())
    from .web import WebExecutor
    params = task.get("params") or {}
    # only a start URL the user gave explicitly may open the door to this Mac / the local network
    trusted = task.get("card_id") is None and not params.get("url_from_goal")
    return WebExecutor(task_id=task["id"], start_url=workflows.start_url_for(task["kind"], params),
                       trust_start_host=trusted)


def _report_text(path: str | None, limit: int = 4000) -> str:
    if not path:
        return ""
    text = str(path)
    if "<" in text and (">" in text or "\n" in text):   # inline HTML (params.report_html) rather than a path
        raw, is_html = text, True
    else:
        p = Path(text).expanduser()
        if not p.is_absolute():
            p = config.artifacts_dir() / p
        try:
            raw = p.read_text(errors="replace")
        except (OSError, ValueError):
            return ""
        is_html = p.suffix.lower() in (".html", ".htm")
    if is_html:
        raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
        raw = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", raw)
        raw = re.sub(r"(?i)</t[dh]>", " | ", raw)
        raw = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    raw = "\n".join(" ".join(line.split()) for line in raw.splitlines())
    raw = re.sub(r"\n{2,}", "\n", raw).strip()
    return raw[:limit]


def goal_text(task: dict) -> str:
    params = task.get("params") or {}
    goal = workflows.goal_for(task["kind"], params)
    if task["kind"] == "expense_report":
        rep = _report_text(params.get("report_path")) or _report_text(params.get("report_html"))
        if rep:
            goal += "\nTHE REPORT:\n" + rep
        if params.get("total"):
            goal += f"\nREPORT TOTAL: {params['total']} {params.get('currency') or ''}".rstrip()
        if params.get("start") and params.get("end"):
            goal += f"\nREPORT PERIOD: {params['start']} to {params['end']}"
    return goal


def _kb_snippets(goal: str, k: int = 4) -> list[str]:
    try:
        from ..intel.search import search  # written concurrently by B; optional
    except Exception:  # noqa: BLE001
        return []
    try:
        hits = search(goal[:500], k=k) or []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for h in hits[:k]:
        try:
            item = h.get("item") or {}
            snip = " ".join(str(h.get("snippet") or item.get("body") or "").split())[:260]
            out.append(f"{item.get('title') or item.get('kind') or 'item'}: {snip}")
        except Exception:  # noqa: BLE001
            continue
    return out


def _known_text(goal: str, profile: dict, kb: list[str], steps: list[dict], observation: str, params: dict) -> str:
    bits = [goal, observation, json.dumps(params, default=str), *kb, *profile.values()]
    for q, a in prompt.answers_from(steps):
        bits.append(a)
    bits += prompt.notes_from(steps)
    return "\n".join(str(b) for b in bits)


# ---------------------------------------------------------------- public API

def run_task(task_id: int, max_steps: int | None = None) -> str:
    """Run until the task pauses (awaiting_approval) or finishes. Returns the status."""
    sess, status = _launch(task_id, max_steps=max_steps)
    if sess is None:
        return status
    sess.settled.wait()
    return sess.status or (store.get_task(task_id) or {}).get("status", "failed")


def start_task(task_id: int, max_steps: int | None = None) -> None:
    _launch(task_id, max_steps=max_steps)


def approve(task_id: int, approved: bool, note: str | None = None, resume: bool = True) -> str:
    t = store.get_task(task_id)
    if not t:
        raise ValueError(f"no task #{task_id}")
    decision = {"approved": bool(approved), "note": (note or None), "resume": resume}
    with _lock:
        sess = _registry.get(task_id)
        if sess is not None and sess.waiting:
            sess.waiting = False
            sess.settled.clear()
            sess.inbox.put(decision)
            live = sess
        else:
            live = None
    if live is not None:
        live.settled.wait()
        return live.status or store.get_task(task_id)["status"]
    if t["status"] not in ("awaiting_approval", "approved"):
        return t["status"]
    if isinstance(t.get("pending"), dict) and t["pending"].get("type") == "use_screen":
        return _decide_screen(t, approved, note)
    if _executor_kind(t) == "screen":
        if not approved and (t.get("pending") or {}).get("type") != "paused":
            return _reject(task_id, t.get("pending") if isinstance(t.get("pending"), dict) else {}, note)
        return _set_status(task_id, "failed" if approved else "cancelled", pending=None,
                           result="Interrupted: Jarvis restarted while this takeover was waiting for you. "
                                  "Start it again." if approved else "Stopped by you.")
    pending = t.get("pending") if isinstance(t.get("pending"), dict) else {}
    if not approved:
        return _reject(task_id, pending, note)
    if t["kind"] == "expense_report" and pending.get("type", "review") in REPORT_PENDING:
        params = t.get("params") or {}
        store.add_task_step(task_id, "You approved the expense report.",
                            {"type": "user_decision", "approved": True, "of": "report", "note": note},
                            note or "Approved.", None)
        if not params.get("submit_url"):
            _activity(task_id, f"Expense report #{task_id} approved")
            cur = f" {params['currency']}" if params.get("currency") else ""
            total = f" ({params['total']}{cur})" if params.get("total") not in (None, "") else ""
            return _set_status(task_id, "done", pending=None,
                               result=f"You reviewed and approved the expense report{total}. There is no submit "
                                      "address, so nothing was sent — it's ready for you to file.")
        _set_status(task_id, "queued", pending=None)
        if not resume:
            return "queued"
        return run_task(task_id)
    if not resume:
        pending = dict(pending, approved=True, note=note)
        return _set_status(task_id, "approved", pending=pending)
    sess, status = _launch(task_id, decision=decision, force=True)
    if sess is None:
        return status
    sess.settled.wait()
    return sess.status or store.get_task(task_id)["status"]


def _decide_screen(t: dict, approved: bool, note: str | None) -> str:
    """ "This needs your screen for a moment — use it now?" — yes starts a Take Over, no ends the task."""
    tid = t["id"]
    if not approved:
        store.add_task_step(tid, None, {"type": "user_decision", "approved": False, "of": "use_screen", "note": note},
                            "You kept your screen, so Jarvis didn't start.", None)
        _activity(tid, f"Task #{tid}: you chose not to lend Jarvis your screen")
        return _set_status(tid, "rejected", pending=None,
                           result="Not started: you kept your screen." + (f" Your note: {note}" if note else ""))
    from . import screen
    ok, why = screen.host_ready()
    if not ok:
        return _set_status(tid, "failed", pending=None, result=why)
    with _lock:
        other = next((x for x, s in _registry.items() if s.kind == "screen"), None)
    if other is not None:
        raise TakeoverBusy(f"Jarvis is already in control of your Mac (task #{other}). Stop it first.")
    store.add_task_step(tid, "You said Jarvis may use your screen.",
                        {"type": "user_decision", "approved": True, "of": "use_screen", "note": note},
                        "Using your screen now (press esc to stop).", None)
    _set_status(tid, "queued", pending=None)
    _activity(tid, f"Task #{tid}: Take Over started (you lent Jarvis your screen)")
    _sess, status = _launch(tid)
    return status


def cancel(task_id: int, result: str | None = None) -> None:
    with _lock:
        if task_id in _queue:
            _queue.remove(task_id)
        sess = _registry.get(task_id)
        if sess is not None:
            sess.cancel.set()
            if sess.control is not None:
                sess.control.stop(result or "Stopped by you.", notify=False)   # no further event is posted
        t = store.get_task(task_id)
        if t and t["status"] not in FINAL:
            store.update_task(task_id, status="cancelled", pending=None, result=result or "Cancelled by you.")
            _activity(task_id, f"Task #{task_id} {'stopped' if result else 'cancelled'}" + (f": {result}" if result else ""))
    if sess is not None and sess.thread is not None and sess.thread is not threading.current_thread():
        sess.thread.join(timeout=3)


def shutdown(timeout: float = 5) -> None:
    """Close every live task browser (parked tasks stay awaiting_approval and resume by replay)."""
    with _lock:
        sessions = list(_registry.values())
    for s in sessions:
        s.stop.set()
        s.inbox.put({"shutdown": True})
    for s in sessions:
        if s.thread is not None and s.thread is not threading.current_thread():
            s.thread.join(timeout=timeout)


def running() -> list[int]:
    with _lock:
        return sorted(_registry)


def background_state() -> dict:
    """What the background tasks are doing (for /api/status and the menu bar)."""
    with _lock:
        sessions = [(tid, s) for tid, s in _registry.items() if s.kind in ("web", "desktop")]
        queued = list(_queue)
    working = [(tid, s) for tid, s in sessions if not s.waiting]
    return {"active": len(sessions) + len(queued), "working": len(working),
            "waiting": len(sessions) - len(working), "queued": len(queued),
            "web": sum(1 for _, s in working if s.kind == "web"),
            "app": sum(1 for _, s in working if s.kind == "desktop"),
            "task_ids": sorted([tid for tid, _ in sessions] + queued)}


def watch(task_id: int, show: bool = True, activate: bool = True) -> dict:
    """Bring the agent's own browser window of a running/parked web task on-screen (show) or tuck it
    away again. Thread-safe: it talks to the browser over its own DevTools connection, so it works
    while the task's worker is busy."""
    with _lock:
        sess = _registry.get(task_id)
        ex = sess.executor if sess is not None else None
    if ex is None or not hasattr(ex, "show_window"):
        raise ValueError("That task has no browser window open right now.")
    shown = ex.show_window(activate=activate) if show else ex.hide_window()
    return {"task_id": task_id, "shown": bool(shown) and show, "pid": getattr(ex, "browser_pid", None)}


# ---------------------------------------------------------------- Take Over

def active_takeover() -> int | None:
    """The task id of the takeover that is running or waiting for you, if any."""
    with _lock:
        for tid, s in _registry.items():
            if s.kind == "screen":
                return tid
    return None


def takeover_state() -> dict:
    with _lock:
        for tid, s in _registry.items():
            if s.kind != "screen":
                continue
            ctl = s.control
            mode = ctl.mode if ctl is not None else "starting"
            return {"active": True, "task_id": tid, "step": (ctl.step if ctl is not None else "") or None,
                    "paused": bool(ctl is not None and ctl.pause_reason) or s.status == "paused",
                    "waiting": bool(s.waiting), "state": mode, "status": s.status,
                    "reason": ctl.pause_reason if ctl is not None else None}
    return {"active": False, "task_id": None, "step": None, "paused": False, "waiting": False, "state": None,
            "status": None, "reason": None}


def stop_takeover(reason: str = "Stopped by you.") -> int | None:
    tid = active_takeover()
    if tid is not None:
        cancel(tid, result=reason)
    return tid


def pause_takeover(reason: str = "You paused Jarvis") -> int | None:
    with _lock:
        tid = active_takeover()
        sess = _registry.get(tid) if tid is not None else None
    if sess is None or sess.control is None:
        return None
    return tid if sess.control.request_pause(reason) else None


def fail_interrupted_takeovers() -> int:
    """At engine start: takeovers left running / waiting by a previous process can't be resumed."""
    n = 0
    live = set(running())
    for t in store.tasks(["queued", "running", "approved", "awaiting_approval"], limit=500):
        if t["id"] in live or _executor_kind(t) != "screen":
            continue
        if isinstance(t.get("pending"), dict) and t["pending"].get("type") == "use_screen":
            continue          # never started: it is still waiting for your yes / no
        store.update_task(t["id"], status="failed", pending=None,
                          result="Interrupted: Jarvis restarted while it was in control. Start the takeover again.")
        n += 1
    return n


def _takeover_minutes() -> float:
    try:
        return max(0.1, float(_agent_settings().get("takeover_max_minutes", 10)))
    except (TypeError, ValueError):
        return 10.0


# ---------------------------------------------------------------- worker management

def _launch(task_id: int, max_steps: int | None = None, decision: dict | None = None,
            force: bool = False) -> tuple[_Session | None, str]:
    t = store.get_task(task_id)
    if not t:
        raise ValueError(f"no task #{task_id}")
    with _lock:
        existing = _registry.get(task_id)
        if existing is not None:
            return existing, existing.status or t["status"]
        status = t["status"]
        if status in FINAL:
            return None, status
        kind = _executor_kind(t)
        if isinstance(t.get("pending"), dict) and t["pending"].get("type") == "use_screen":
            return None, status   # waits for "use my screen?"
        if kind == "screen":
            if status in ("awaiting_approval", "approved"):
                store.update_task(task_id, status="failed", pending=None,
                                  result="Interrupted: this takeover can't be continued after a restart. Start it again.")
                return None, "failed"
            other = next((tid for tid, s in _registry.items() if s.kind == "screen"), None)
            if other is not None:
                raise TakeoverBusy(f"Jarvis is already in control of your Mac (task #{other}). Stop it first.")
        if status == "awaiting_approval" and not force:
            return None, status   # waits for approve()
        if isinstance(t.get("pending"), dict) and t["pending"].get("type") == "use_screen":
            return None, status   # waits for "use my screen?"
        if kind in ("web", "desktop") and decision is None and not force:
            cap = _caps()[kind]
            busy = sum(1 for s in _registry.values() if s.kind == kind and not s.waiting)
            if busy >= cap:
                if task_id not in _queue:
                    _queue.append(task_id)
                what = "browser" if kind == "web" else "Mac-app"
                store.update_task(task_id, status="queued",
                                  result=f"Waiting: {busy} other {what} task{'s' if busy != 1 else ''} "
                                         "running — this one starts as soon as one finishes.")
                return None, "queued"
        if task_id in _queue:
            _queue.remove(task_id)
        if status == "approved" and decision is None:
            p = t.get("pending") if isinstance(t.get("pending"), dict) else {}
            decision = {"approved": True, "note": p.get("note"), "resume": True}
        if t["kind"] == "expense_report" and status in ("queued", "draft") and not _report_approved(t["steps"]):
            # B normally creates these awaiting_approval; make sure the user reviews the report first
            store.update_task(task_id, status="awaiting_approval", pending={
                "type": "review", "reason": "Review the expense report before Jarvis files it",
                "report_path": (t.get("params") or {}).get("report_path")})
            return None, "awaiting_approval"
        store.update_task(task_id, status="running", **({"result": None} if t.get("status") == "queued" else {}))
        sess = _Session(task_id)
        sess.status = "running"
        sess.kind = kind
        _registry[task_id] = sess
        th = threading.Thread(target=_worker, args=(sess, max_steps, decision), daemon=True,
                              name=f"jarvis-task-{task_id}")
        sess.thread = th
    th.start()
    return sess, "running"


def _worker(sess: _Session, max_steps: int | None, decision: dict | None) -> None:
    tid = sess.task_id
    status = "failed"
    try:
        status = _drive(sess, max_steps, decision)
    except _Stop as s:
        status = s.status
    except StopRequested as e:
        status = _stopped(tid, str(e))
    except models.ModelUnavailable as e:
        status = _set_status(tid, "failed", result=f"The agent's model isn't available: {e}")
    except ExecutorError as e:
        status = _set_status(tid, "failed", result=str(e))
    except Exception as e:  # noqa: BLE001  never an unhandled exception in the thread
        log.error("task %s crashed: %s", tid, traceback.format_exc())
        try:
            status = _set_status(tid, "failed", result=f"Something went wrong while running the task: {e}")
        except Exception:  # noqa: BLE001
            pass
    finally:
        if sess.executor is not None:
            try:
                sess.executor.close()
            except Exception:  # noqa: BLE001
                pass
            sess.executor = None
        with _lock:
            if _registry.get(tid) is sess:
                del _registry[tid]
            sess.waiting = False
        try:
            t = store.get_task(tid)
            if t and t["status"] == "cancelled":
                status = "cancelled"
        except Exception:  # noqa: BLE001
            pass
        sess.status = status
        sess.settled.set()
        _drain_queue()
        db.reset_thread_connection()


def _drain_queue() -> None:
    """Start queued background tasks that now have a free slot."""
    while True:
        with _lock:
            todo = list(_queue)
        if not todo:
            return
        started = False
        for tid in todo:
            try:
                t = store.get_task(tid)
                if not t or t["status"] in FINAL or t["status"] == "awaiting_approval":
                    with _lock:
                        if tid in _queue:
                            _queue.remove(tid)
                    continue
                kind = _executor_kind(t)
                with _lock:
                    busy = sum(1 for s in _registry.values() if s.kind == kind and not s.waiting)
                if busy >= _caps().get(kind, 1):
                    continue
                sess, _ = _launch(tid)
                started = started or sess is not None
            except Exception:  # noqa: BLE001
                log.exception("couldn't start queued task %s", tid)
                with _lock:
                    if tid in _queue:
                        _queue.remove(tid)
        if not started:
            return


def _stopped(task_id: int, reason: str | None) -> str:
    with _lock:
        t = store.get_task(task_id)
        if t and t["status"] not in FINAL:
            store.update_task(task_id, status="cancelled", pending=None, result=reason or "Stopped by you.")
            _activity(task_id, f"Task #{task_id} stopped: {reason or 'by you'}")
    return "cancelled"


def _check_cancel(sess: _Session) -> None:
    if sess.control is not None and sess.control.stop_reason:
        raise _Stop(_stopped(sess.task_id, sess.control.stop_reason))
    if sess.cancel.is_set():
        raise _Stop("cancelled")
    if sess.stop.is_set():
        raise _Stop(_set_status(sess.task_id, "failed", pending=None,
                                result="Interrupted: Jarvis shut down while this task was running. Start it again."))
    t = store.get_task(sess.task_id)
    if t is None:
        raise _Stop("cancelled")
    if t["status"] == "cancelled":
        raise _Stop("cancelled")


# ---------------------------------------------------------------- the loop

class _Ctx:
    """Per-run state of one task."""

    def __init__(self, sess: _Session, task: dict, max_steps: int | None):
        self.sess = sess
        self.task = task
        self.tid = task["id"]
        self.kind = _executor_kind(task)
        self.params = task.get("params") or {}
        self.goal = goal_text(task)
        self.profile = store.profile()
        self.kb = _kb_snippets(self.goal)
        s = _agent_settings()
        self.max_steps = int(max_steps or s.get("max_steps") or 40)
        self.system = prompt.system_prompt(self.kind)
        self.errors = 0
        self.extra: str | None = None
        self.last_obs = ""
        self.elements: dict[int, dict] = {}
        self.started = time.monotonic()
        self.parked_total = 0.0
        self.focus_changes = 0
        self.max_seconds = _takeover_minutes() * 60 if self.kind == "screen" else None
        # Fill with Jarvis: the model gets card placeholders ({{card_number}}...), never card values
        self.fill = self.kind == "screen" and workflows.is_fill(self.params)
        self.card_saved = False
        if self.fill:
            try:
                from ..fill import card as _card
                entries = _card.profile_entries()
                self.card_saved = bool(entries)
                self.profile = dict(self.profile, **entries)
            except Exception:  # noqa: BLE001
                pass

    def active_seconds(self) -> float:
        return time.monotonic() - self.started - self.parked_total

    @property
    def ex(self) -> Executor:
        return self.sess.executor


def _drive(sess: _Session, max_steps: int | None, decision: dict | None) -> str:
    task = store.get_task(sess.task_id)
    c = _Ctx(sess, task, max_steps)
    pending = task.get("pending") if isinstance(task.get("pending"), dict) else None

    sess.executor = _make_executor(task)
    ctl = getattr(sess.executor, "control", None)
    if ctl is not None:
        sess.control = ctl
        tid = c.tid
        # Esc / Stop on the overlay: mark the task stopped right away (the worker may be waiting on the model)
        ctl.on_stop = lambda reason: threading.Thread(target=_stop_from_overlay, args=(tid, reason), daemon=True,
                                                      name=f"jarvis-stop-{tid}").start()
    start_url = workflows.start_url_for(task["kind"], c.params)
    resume_state = (pending or {}).get("resume") if decision else None
    if resume_state and resume_state.get("url"):
        sess.executor.start(None)
        note = sess.executor.restore(resume_state)
        store.add_task_step(c.tid, "Re-opened the page to continue after your answer/approval.",
                            {"type": "goto", "url": resume_state["url"], "replay": True}, note,
                            _shot(c, _next_n(c.tid)))
    else:
        try:
            sess.executor.start(start_url)
        except NeedsScreen as e:
            if task["kind"] != "task":
                raise
            return _needs_screen(c, str(e))
    _activity(c.tid, f"Agent started on task #{c.tid}: {task['title']}")

    if decision is not None and pending:
        r = _apply_decision(c, pending, decision, live=False)
        if r is not None:
            return r
    return _loop(c)


def _needs_screen(c: "_Ctx", why: str) -> str:
    """A background task that can't be done this way: ask before ever using the screen."""
    params = dict(c.params, mode="screen")
    params["route"] = dict(params.get("route") or {}, reason=why[:200], by="executor")
    store.update_task(c.tid, params=params, title=workflows.title_for("task", params))
    store.add_task_step(c.tid, None, {"type": "use_screen"}, why, None)
    pending = {"type": "use_screen", "question": workflows.USE_SCREEN_QUESTION, "reason": why[:300],
               "app": params.get("app"), "summary": "Use your screen (Take Over) for: " + str(params.get("goal"))[:120]}
    _activity(c.tid, f"Task #{c.tid} needs your screen: {why[:120]}")
    return _set_status(c.tid, "awaiting_approval", pending=pending)


def _stop_from_overlay(task_id: int, reason: str) -> None:
    try:
        _stopped(task_id, reason)
        with _lock:
            sess = _registry.get(task_id)
            if sess is not None:
                sess.cancel.set()
    finally:
        db.reset_thread_connection()


def _shot(c: _Ctx, n: int) -> str | None:
    if c.ex is None:
        return None
    return c.ex.screenshot(_shots_dir(c.tid) / f"step-{n}.jpg")


def _loop(c: _Ctx) -> str:
    while True:
        _check_cancel(c.sess)
        steps = _steps(c.tid)
        used = _model_steps(steps)
        if used >= c.max_steps:
            where = ""
            try:
                first = c.last_obs.splitlines()[:2]
                where = " Last page: " + " / ".join(x.split(": ", 1)[-1] for x in first) if first else ""
            except Exception:  # noqa: BLE001
                pass
            return _set_status(c.tid, "failed", pending=None,
                               result=f"Stopped after {used} steps without finishing (the step limit is "
                                      f"{c.max_steps}).{where}")

        if c.max_seconds is not None and c.active_seconds() >= c.max_seconds:
            mins = c.max_seconds / 60
            return _set_status(c.tid, "failed", pending=None,
                               result=f"Stopped after {mins:g} minute{'s' if mins != 1 else ''} in control without "
                                      f"finishing (the Take Over limit is {mins:g} min, Settings › agent).")
        ctl = c.sess.control
        if ctl is not None and ctl.pause_reason:
            r = _human_pause(c, ctl.pause_reason)
            if r is not None:
                return r
            continue

        try:
            obs, elements = c.ex.observe()
        except ActionError as e:
            obs, elements = f"(couldn't read the page: {e})", {}
        c.last_obs, c.elements = obs, elements

        thought, action, err = _decide(c, steps, obs, used + 1)
        _check_cancel(c.sess)
        if ctl is not None and ctl.pause_reason:
            continue          # you took over while the model was thinking: pause before anything happens
        if err:
            c.errors += 1
            store.add_task_step(c.tid, thought or None, action, f"Error: {err}", None)
            if c.errors >= MAX_CONSECUTIVE_ERRORS:
                return _set_status(c.tid, "failed", pending=None,
                                   result=f"The agent kept producing actions it couldn't carry out. Last problem: {err}")
            continue

        r = _step(c, thought, action, elements, steps)
        if r is not None:
            return r


def _decide(c: _Ctx, steps: list[dict], obs: str, step_no: int) -> tuple[str, dict | None, str | None]:
    msg = prompt.build_message(c.goal, c.profile, c.kb, steps, obs, step_no, c.max_steps, c.extra,
                               where="CURRENT SCREEN" if c.kind == "screen" else "CURRENT PAGE")
    c.extra = None
    messages = [{"role": "user", "content": msg}]
    last_err = None
    for attempt in range(JSON_RETRIES + 1):
        try:
            out = models.chat_json(messages, role="agent", system=c.system)
        except models.ModelUnavailable:
            raise
        except (json.JSONDecodeError, ValueError) as e:
            last_err = "the reply was not valid JSON"
            messages = messages[:1] + [{"role": "user", "content": "Your previous reply was not valid JSON. "
                                        "Reply with only one JSON object: {\"thought\": \"...\", \"action\": {...}}"}]
            log.info("task %s: invalid JSON from model (%s)", c.tid, e)
            continue
        try:
            thought, action = prompt.parse_decision(out, c.kind)
        except prompt.InvalidAction as e:
            return "", {"type": "invalid", "raw": out if isinstance(out, (dict, list)) else str(out)[:300]}, str(e)
        problem = prompt.validate(action, c.elements, c.kind)
        if problem:
            return thought, action, problem
        return thought, action, None
    return "", None, f"{last_err} (after {JSON_RETRIES + 1} tries). Reply with one JSON object only."


def _element_for(c: _Ctx, action: dict) -> dict | None:
    ref = action.get("ref")
    if ref is not None:
        return c.elements.get(ref)
    if action["type"] == "press":
        return c.ex.focused()
    return None


def _repeats(steps: list[dict], action: dict) -> int:
    n = 0
    key = prompt.describe_action(action)
    for s in reversed(steps):
        a = s.get("action") if isinstance(s.get("action"), dict) else None
        if a is None or prompt.describe_action(a) != key:
            break
        n += 1
    return n


def _step(c: _Ctx, thought: str, action: dict, elements: dict, steps: list[dict]) -> str | None:
    action = {k: v for k, v in action.items() if k not in RESERVED_KEYS}   # the model can't pre-approve anything
    t = action["type"]
    n = _next_n(c.tid)

    if t == "done" and c.fill and _truthy(c.params.get("cvc")) and c.card_saved and not _cvc_asked(steps):
        summary = str(action.get("summary") or thought or "Filled in the form.")
        return _cvc_pause(c, thought, then_done=summary)
    if t == "done":
        push = _done_pushback(c, steps, elements)
        if push:
            store.add_task_step(c.tid, thought, action, push, None)
            c.extra = push
            return None
        summary = str(action.get("summary") or thought or "Done.")
        store.add_task_step(c.tid, thought, action, "Finished.", _shot(c, n))
        _activity(c.tid, f"Task #{c.tid} finished: {summary[:120]}")
        return _set_status(c.tid, "done", pending=None, result=summary)
    if t == "fail":
        reason = str(action.get("reason") or thought or "The agent gave up.")
        store.add_task_step(c.tid, thought, action, "Gave up.", _shot(c, n))
        return _set_status(c.tid, "failed", pending=None, result=f"The agent couldn't finish: {reason}")
    if t == "extract":
        store.add_task_step(c.tid, thought, action, f"Saved note: {action.get('note')}", None)
        c.errors = 0
        return None
    if t == "ask_user":
        if c.kind == "web" and getattr(c.ex, "background", False) and SIGNIN_RE.search(str(action.get("question") or "")):
            return _signin_pause(c, n, thought, action)
        return _pause(c, n, thought, action, None, None, "question")

    el = _element_for(c, action)
    if (t == "type" and c.kind == "web" and getattr(c.ex, "background", False) and el
            and str(el.get("type") or "").lower() == "password"):
        return _signin_pause(c, n, thought, action)
    if c.kind == "screen":
        front = (getattr(c.ex, "observed", None) or {})
        action = dict(action, app=front.get("app"))
        if hasattr(c.ex, "set_step"):
            c.ex.set_step(thought or prompt.describe_action(action))
        if t == "type":
            from .screen import secure_field_question
            target = el if el is not None else c.ex.focused()
            q = secure_field_question(action, target) or policy.typing_refusal(action, target)
            if q:
                return _pause(c, n, thought, {"type": "ask_user", "question": q, "app": front.get("app")}, None, None,
                              "question")
            r, action = _fill_typing(c, thought, action, target, steps)
            if r is not _GO:
                return r
    if t == "type":
        known = _known_text(c.goal, c.profile, c.kb, steps, c.last_obs, c.params)
        bad = prompt.invented_data(str(action.get("text") or ""), known, el)
        if bad:
            c.errors += 1
            store.add_task_step(c.tid, thought, action,
                                f"Error: {bad} is not in the user's profile, the goal or anything the user told you. "
                                "Don't invent personal data — use ask_user to get it.", None)
            return None

    reason = policy.needs_approval(action, el, executor=c.kind)
    card_ok = False
    if reason and action.get("card") and _card_covered(steps, action.get("card_host")):
        reason, card_ok = None, True       # you approved the card on this page already (this task)
    if not reason and c.kind == "desktop" and t not in ("extract", "wait", "ask_user", "done", "fail"):
        reason = _sensitive_app_reason(c, steps)
    if not reason and c.kind == "screen" and t not in ("extract", "wait", "ask_user", "done", "fail", "open_app",
                                                       "switch_app"):
        reason = _screen_app_reason(c, steps)
    if not reason and el and el.get("confirms") and t in ("click", "press"):
        reason = f"The page asks to confirm: “{el['confirms'][:160]}”"
    approved = False
    if reason and _preapproved(c, action, el, steps):
        approved = True
        reason = None
    if reason:
        return _pause(c, n, thought, action, el, reason, "action")

    nudge = _empty_fields_nudge(c, action, el, elements, steps)
    if nudge:
        store.add_task_step(c.tid, thought, action, nudge, _shot(c, n))
        return None

    if _repeats(steps, action) >= 2:
        c.extra = (f"You have already done “{prompt.describe_action(action)}” {_repeats(steps, action)} times in a "
                   "row. It is not helping — do something different.")
    try:
        note = c.ex.act(action, el, approved=approved or card_ok)
        c.errors = 0
        c.focus_changes = 0
    except HumanOverride as e:
        store.add_task_step(c.tid, thought, dict(action, interrupted=True),
                            "Not finished: you took over the mouse/keyboard, so Jarvis stopped mid-step.", None)
        return _human_pause(c, str(e))
    except NeedsForeground as e:
        store.add_task_step(c.tid, thought, action, f"{e} Jarvis didn't bring it forward on its own.", None)
        return _pause(c, n, thought, dict(action, foreground=True), el,
                      f"This step needs {e.app} in front for a second — OK? (Jarvis gives the focus straight back.)",
                      "action")
    except FocusChanged as e:
        c.focus_changes += 1
        store.add_task_step(c.tid, thought, action, str(e), None)
        if c.focus_changes >= 6:
            return _set_status(c.tid, "failed", pending=None,
                               result="The front window kept changing under Jarvis, so it stopped. " + str(e))
        c.extra = str(e)
        return None
    except ActionError as e:
        c.errors += 1
        store.add_task_step(c.tid, thought, action, f"Error: {e}", _shot(c, n))
        if c.errors >= MAX_CONSECUTIVE_ERRORS:
            return _set_status(c.tid, "failed", pending=None,
                               result=f"The agent kept hitting errors on the page. Last one: {e}")
        return None
    if approved:
        action = dict(action, preapproved=True)
        note = "Pre-approved (you approved this expense report). " + note
    store.add_task_step(c.tid, thought, action, note, _shot(c, n))
    return None


_GO = object()


def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() in ("true", "1", "yes")


def _cvc_asked(steps: list[dict]) -> bool:
    return any(isinstance(s.get("action"), dict) and s["action"].get("type") == "paused"
               and s["action"].get("by") == "cvc" for s in steps)


def _card_covered(steps: list[dict], host: str | None) -> bool:
    """One approval covers the card fields of that page (host) for the rest of the task."""
    for s in steps:
        a = s.get("action") if isinstance(s.get("action"), dict) else {}
        if not host:
            return False            # an unknown page is never covered by an earlier approval
        if a.get("approved") and a.get("card") and (a.get("card_host") or "") == host:
            return True
    return False


def _page_host(c: _Ctx) -> str:
    h = ""
    try:
        if c.ex is not None and hasattr(c.ex, "page_host"):
            h = c.ex.page_host() or ""
    except Exception:  # noqa: BLE001
        h = ""
    return h                        # the live page only: no fallback for card binding


def _fill_typing(c: _Ctx, thought: str, action: dict, target: dict | None, steps: list[dict]):
    """Take Over typing rules for forms: the security code is the user's (a pause), card placeholders
    go only into card fields and get card_host / card_last4 for the approval. Returns (_GO, action) to
    carry on, or (result, action) when the step ended here."""
    from ..fill import card as _card
    from ..fill.fields import CARD_KINDS, LABELS, element_kind
    from .executor import short_label
    text = str(action.get("text") or "")
    kind = element_kind(target)
    if kind == "cvc" or _card.wants_cvc(text):
        if _cvc_asked(steps):
            msg = ("The user types the security code themselves and already did. Leave that field alone and carry "
                   "on with the other fields (or reply done).")
            store.add_task_step(c.tid, thought, dict(action, text="(not typed)"), f"Error: {msg}", None)
            c.extra = msg
            return None, action
        return _cvc_pause(c, thought, then_done=None), action
    keys = _card.placeholders_in(text)
    if not keys:
        return _GO, action
    problem = None
    the = _card.masked()            # the summary: reading the real card (Keychain) only happens at type time
    if the is None:
        problem = "No payment card is saved in Jarvis (Settings › Autofill), so leave the card fields empty."
    else:
        allowed = set(CARD_KINDS)    # positively classified card fields only (never an unknown field)
        if "card_zip" in keys:
            allowed |= {"zip"}
        if "card_name" in keys:
            allowed |= {"name", "first_name", "last_name"}
        if kind not in allowed:
            problem = (f"{short_label(target)} is {'not a recognised field' if kind is None else 'the ' + LABELS.get(kind, kind) + ' field'}, "
                       "not a card field. Type card placeholders only into the card fields.")
        elif not (target or {}).get("web"):
            problem = "That field isn't part of the web page (card details never go into the browser's own controls)."
        elif not _page_host(c):
            problem = "Jarvis can't tell which website this is, so it won't enter the card here."
    if problem:
        c.errors += 1
        store.add_task_step(c.tid, thought, action, f"Error: {problem}", None)
        c.extra = problem
        if c.errors >= MAX_CONSECUTIVE_ERRORS:
            return _set_status(c.tid, "failed", pending=None, result=f"Stopped: {problem}"), action
        return None, action
    return _GO, dict(action, card=True, card_host=_page_host(c), card_last4=the["last4"])


def _cvc_pause(c: _Ctx, thought: str, then_done: str | None) -> str | None:
    """The security code is never stored or typed by Jarvis: give the Mac back until you've typed it."""
    ctl = c.sess.control
    if ctl is not None:
        ctl.request_pause(CVC_REASON)
    front = getattr(c.ex, "observed", None) or {}
    pending = {"type": "paused", "reason": CVC_REASON, "cvc": True, "app": front.get("app"),
               "title": front.get("window_title"), "screenshot": None,
               "summary": "Type your card’s security code into the form yourself, then press Resume"}
    if then_done:
        pending["then_done"] = then_done[:500]
    store.add_task_step(c.tid, thought or None, {"type": "paused", "by": "cvc"},
                        CVC_REASON + " (Jarvis never stores or types it).", None)
    st = _set_status(c.tid, "awaiting_approval", pending=pending)
    if st == "cancelled":
        return "cancelled"
    _activity(c.tid, f"Takeover #{c.tid} is waiting for you to type the security code")
    return _park(c, pending)


def _empty_fields_nudge(c: _Ctx, action: dict, el: dict | None, elements: dict, steps: list[dict]) -> str | None:
    """Small models like to press Search / Continue before filling the form. The first time a form's
    submit is clicked while its text fields are empty, say so instead of clicking (once per button)."""
    if action["type"] != "click" or not el or not el.get("submit") or not el.get("form"):
        return None
    form = el["form"]
    empties = [e for _, e in sorted(elements.items())
               if e.get("form") == form and not e.get("disabled") and not e.get("readonly")
               and e.get("role") in ("textbox", "searchbox", "textarea") and not (e.get("value") or "").strip()]
    if not empties:
        return None
    key = {"form": form.get("action"), "button": el.get("name")}
    for s in steps:
        a = s.get("action") if isinstance(s.get("action"), dict) else {}
        if a.get("nudge") == key or (a.get("nudge") and a.get("ref") == el.get("ref")):
            return None
    action["nudge"] = key
    names = ", ".join(f"[{e['ref']}] “{(e.get('name') or e.get('placeholder') or '')[:40]}”" for e in empties[:6])
    return (f"Not clicked yet: these fields of the form are still empty: {names}. Fill the ones you have data for "
            f"(from the goal, profile or answers) first; leave the others empty and then click "
            f"[{el['ref']}] “{el.get('name')}” again.")


def _done_pushback(c: _Ctx, steps: list[dict], elements: dict) -> str | None:
    """Small models like to say "done" right before the final button. Push back once."""
    if c.task["kind"] not in ("fill_form", "book_travel", "cancel_subscription", "custom", "expense_report", "task"):
        return None
    if c.kind != "web":
        return None
    for s in steps:
        a = s.get("action") if isinstance(s.get("action"), dict) else {}
        if a.get("type") == "user_decision" or a.get("approval") or a.get("approved") or a.get("preapproved"):
            return None
        if "Waiting for your approval" in str(s.get("observation") or ""):
            return None
        if "Not finished yet" in str(s.get("observation") or ""):
            return None
    for ref in sorted(elements):
        e = elements[ref]
        if e.get("disabled") or e.get("role") not in ("button", "link"):
            continue
        if policy.needs_approval({"type": "click", "ref": ref}, e):
            return (f"Not finished yet: the final step hasn't been done. [{ref}] “{(e.get('name') or '')[:80]}” is "
                    "still on the page. If the form is complete, click it — Jarvis will ask the user for approval "
                    "before anything is sent. (If the goal really is complete, reply done again.)")
    return None


def _screen_app_reason(c: _Ctx, steps: list[dict]) -> str | None:
    """Take Over: Jarvis itself / password managers / Privacy & Security → every action; Terminal,
    System Settings... → the first action in that app (until you approved one there)."""
    front = getattr(c.ex, "observed", None) or {}
    info = policy.app_reason(front.get("app"), front.get("bundle_id"), front.get("window_title"))
    if not info:
        return None
    if info["every"]:
        return info["reason"]
    for s in steps:
        a = s.get("action") if isinstance(s.get("action"), dict) else {}
        if a.get("approved") and policy._norm_app(a.get("app")) == policy._norm_app(front.get("app")):
            return None
    return info["reason"]


def _sensitive_app_reason(c: _Ctx, steps: list[dict]) -> str | None:
    """Terminal, Script Editor, Shortcuts, System Settings...: the first action there needs approval."""
    from .desktop import is_sensitive_app
    app = c.params.get("app")
    if not is_sensitive_app(app):
        return None
    for s in steps:
        a = s.get("action") if isinstance(s.get("action"), dict) else {}
        if a.get("approved") or a.get("approval"):
            return None
    return (f"{app} can run commands or change system settings, so Jarvis asks before its first action there")


def _report_approved(steps: list[dict]) -> bool:
    return any(isinstance(s.get("action"), dict) and s["action"].get("type") == "user_decision"
               and s["action"].get("approved") and s["action"].get("of") == "report" for s in steps)


def _host(url: str | None) -> str:
    from urllib.parse import urlparse
    try:
        return (urlparse(str(url or "")).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _preapproved(c: _Ctx, action: dict, el: dict | None, steps: list[dict]) -> bool:
    """An approved expense report's own final submit: once, only the submit button of a form, only on
    the submit_url's host (both the live page and the form's resolved action). Nothing else."""
    from urllib.parse import urljoin
    if c.task["kind"] != "expense_report" or not _report_approved(steps):
        return False
    if any(isinstance(s.get("action"), dict) and s["action"].get("preapproved") for s in steps):
        return False
    if action["type"] not in ("click", "press") or not el:
        return False
    if action["type"] == "press" and policy.normalize_key(action.get("key")).split("+")[-1] not in policy.ACTIVATE_BASES:
        return False
    form = el.get("form")
    if not el.get("submit") or not isinstance(form, dict):
        return False  # no form → no auto-approval; the normal policy applies
    kw = policy.keyword_hit(policy._label(el))
    if kw not in (None, "submit", "send"):
        return False  # "pay", "delete", "confirm purchase"... still need the user
    want = _host(c.params.get("submit_url"))
    page_url = c.ex.current_url() if c.ex is not None and hasattr(c.ex, "current_url") else None
    if not want or not page_url or _host(page_url) != want:
        return False
    action_url = urljoin(page_url, form.get("action") or page_url)
    return _host(action_url) == want


# ---------------------------------------------------------------- pausing

def _pause(c: _Ctx, n: int, thought: str, action: dict, el: dict | None, reason: str | None, kind: str) -> str | None:
    if kind == "action" and el and hasattr(c.ex, "point_at"):
        try:
            c.ex.point_at(el, "Waiting for your approval")
        except Exception:  # noqa: BLE001
            pass
    shot = _shot(c, n)
    url = title = None
    try:
        first = c.last_obs.splitlines()
        url = next((x[5:] for x in first[:3] if x.startswith("URL: ")), None)
        title = next((x[7:] for x in first[:3] if x.startswith("TITLE: ")), None)
    except Exception:  # noqa: BLE001
        pass
    resume = c.ex.resume_state() if c.ex else {}
    if kind == "question":
        q = str(action.get("question") or "").strip()
        pending = {"type": "question", "question": q, "reason": "The agent needs an answer from you",
                   "action": action, "screenshot": shot, "url": url, "title": title, "resume": resume}
        obs = f"Waiting for your answer: {q}"
    else:
        desc = c.ex.descriptor_for(el) if (el and hasattr(c.ex, "descriptor_for")) else None
        pending = {"type": "action", "action": action, "element": compact(el), "descriptor": desc,
                   "reason": reason, "screenshot": shot, "url": url, "title": title, "resume": resume,
                   "summary": (_summary(action, el) if c.kind == "screen" else
                               f"{prompt.describe_action(action)} on “{(el or {}).get('name') or ''}”".strip())}
        obs = f"Waiting for your approval: {reason}"
    if c.kind == "screen":
        front = getattr(c.ex, "observed", None) or {}
        pending["app"] = front.get("app")
        pending["title"] = pending.get("title") or front.get("window_title")
    store.add_task_step(c.tid, thought, dict(action, approval="requested") if kind == "action" else action, obs, shot)
    st = _set_status(c.tid, "awaiting_approval", pending=pending)
    if st == "cancelled":
        return "cancelled"
    _activity(c.tid, f"Task #{c.tid} is waiting for you: {reason or pending.get('question')}")
    return _park(c, pending)


def _signin_pause(c: _Ctx, n: int, thought: str, action: dict) -> str | None:
    """The site wants you to sign in (Jarvis's browser has no logins and never types passwords): bring its
    window on-screen — without taking the focus — and wait until you've signed in there."""
    host = _host(c.ex.current_url() if hasattr(c.ex, "current_url") else None) or "the site"
    q = f"Sign in to {host} in Jarvis's browser, then press Resume"
    shot = _shot(c, n)
    try:
        c.ex.show_window(activate=False)
    except Exception:  # noqa: BLE001
        log.info("couldn't bring the agent's browser on-screen", exc_info=True)
    pending = {"type": "signin", "question": q, "reason": "The site needs you to sign in", "host": host,
               "url": c.ex.current_url() if hasattr(c.ex, "current_url") else None, "screenshot": shot,
               "resume": c.ex.resume_state() if c.ex else {}, "summary": q}
    store.add_task_step(c.tid, thought, {"type": "ask_user", "question": q, "signin": True},
                        f"Waiting for you to sign in to {host}.", shot)
    st = _set_status(c.tid, "awaiting_approval", pending=pending)
    if st == "cancelled":
        return "cancelled"
    _activity(c.tid, f"Task #{c.tid} needs you to sign in to {host}")
    return _park(c, pending)


def _summary(action: dict, el: dict | None) -> str:
    name = (el or {}).get("name") or ""
    t = action.get("type")
    if action.get("card"):
        return f"Enter your card (•••• {action.get('card_last4') or ''}) into “{name[:60] or 'the card field'}”"
    if t == "press":
        return f"Press {action.get('key')}" + (f" in {action['app']}" if action.get("app") else "")
    if t == "click" and name:
        return f"Click “{name[:60]}”" + (f" in {action['app']}" if action.get("app") else "")
    return f"{prompt.describe_action(action)} on “{name}”".strip() if name else prompt.describe_action(action)


def _human_pause(c: _Ctx, reason: str) -> str | None:
    """Take Over: you touched the mouse / keyboard (or pressed Pause). Park until Resume or Stop."""
    n = _next_n(c.tid)
    shot = _shot(c, n)
    front = getattr(c.ex, "observed", None) or {}
    pending = {"type": "paused", "reason": reason, "screenshot": shot, "app": front.get("app"),
               "title": front.get("window_title"), "summary": "Paused — Resume when you're ready"}
    store.add_task_step(c.tid, None, {"type": "paused", "by": "user"}, reason, shot)
    st = _set_status(c.tid, "awaiting_approval", pending=pending)
    if st == "cancelled":
        return "cancelled"
    _activity(c.tid, f"Takeover #{c.tid} paused: {reason}")
    return _park(c, pending)


def _park(c: _Ctx, pending: dict) -> str | None:
    """Keep the browser open and wait for approve()/cancel(). None = continue the loop."""
    sess = c.sess
    with _lock:
        sess.status = "awaiting_approval"
        sess.waiting = True
        sess.settled.set()
    screen = c.kind == "screen"
    if not screen:
        threading.Thread(target=_drain_from_thread, daemon=True, name="jarvis-queue").start()
    if screen and hasattr(c.ex, "on_park"):
        try:
            c.ex.on_park(pending)
        except Exception:  # noqa: BLE001
            log.exception("on_park failed")
    parked_at = time.monotonic()
    wait_s = min(_park_seconds(), 15 * 60) if screen else _park_seconds()
    deadline = parked_at + wait_s
    decision = None
    while decision is None:
        if sess.control is not None and sess.control.stop_reason:
            raise _Stop(_stopped(c.tid, sess.control.stop_reason))
        if sess.cancel.is_set():
            raise _Stop("cancelled")
        if sess.stop.is_set():
            if screen:
                raise _Stop(_set_status(c.tid, "failed", pending=None,
                                        result="Interrupted: Jarvis shut down while this takeover was waiting for you."))
            raise _Stop("awaiting_approval")   # resumes by replay on approve()
        try:
            decision = sess.inbox.get(timeout=0.25)
        except queue.Empty:
            if time.monotonic() >= deadline:
                with _lock:
                    try:
                        decision = sess.inbox.get_nowait()
                    except queue.Empty:
                        sess.waiting = False
                        if screen:
                            raise _Stop(_set_status(
                                c.tid, "failed", pending=None,
                                result=f"Stopped: Jarvis waited {wait_s / 60:g} minutes for you and gave your Mac back."))
                        if _registry.get(sess.task_id) is sess:
                            del _registry[sess.task_id]
                        log.info("task %s parked too long; closing its browser (approve() will replay)", c.tid)
                        raise _Stop("awaiting_approval")
    c.parked_total += time.monotonic() - parked_at
    if decision.get("shutdown"):
        if screen:
            raise _Stop(_set_status(c.tid, "failed", pending=None,
                                    result="Interrupted: Jarvis shut down while this takeover was waiting for you."))
        raise _Stop("awaiting_approval")
    with _lock:
        sess.status = "running"
    if not decision.get("approved"):
        raise _Stop(_reject(c.tid, pending, decision.get("note")))
    if not decision.get("resume", True) and not screen:
        _set_status(c.tid, "approved", pending=dict(pending, approved=True, note=decision.get("note")))
        raise _Stop("approved")
    _set_status(c.tid, "running")
    if screen and hasattr(c.ex, "on_resume"):
        c.ex.on_resume(pending)
        _check_cancel(sess)
    return _apply_decision(c, pending, decision, live=True)


def _drain_from_thread() -> None:
    try:
        _drain_queue()
    finally:
        db.reset_thread_connection()


def _reject(task_id: int, pending: dict | None, note: str | None) -> str:
    pending = pending or {}
    if pending.get("type") == "paused":
        store.add_task_step(task_id, None, {"type": "user_decision", "approved": False, "of": "pause"},
                            "You stopped the takeover.", None)
        return _stopped(task_id, "Stopped by you.")
    what = pending.get("summary") or pending.get("question") or pending.get("reason") or "the pending step"
    store.add_task_step(task_id, None, {"type": "user_decision", "approved": False, "note": note},
                        "You rejected: " + what + (f" — “{note}”" if note else ""), None)
    _activity(task_id, f"Task #{task_id} rejected" + (f": {note}" if note else ""))
    res = "You rejected " + (f"“{what}”" if what else "the step") + "; nothing was submitted."
    if note:
        res += f" Your note: {note}"
    return _set_status(task_id, "rejected", result=res)


def _apply_decision(c: _Ctx, pending: dict, decision: dict, live: bool) -> str | None:
    """Perform the approved pending step (or record the answer). None = continue the loop."""
    note = decision.get("note")
    n = _next_n(c.tid)
    if pending.get("type") == "paused" and pending.get("cvc"):
        store.add_task_step(c.tid, "You resumed.", {"type": "resumed", "after": "cvc"},
                            "You typed the security code and resumed.", None)
        if pending.get("then_done"):
            _activity(c.tid, f"Task #{c.tid} finished: {str(pending['then_done'])[:120]}")
            return _set_status(c.tid, "done", pending=None, result=pending["then_done"])
        _set_status(c.tid, "running", pending=None)
        c.extra = ("The user typed the security code themselves. Don't touch that field; fill the remaining fields "
                   "you have data for, then reply done.")
        return None
    if pending.get("type") == "paused":
        store.add_task_step(c.tid, "You resumed.", {"type": "resumed"},
                            "You resumed. Jarvis looks at the screen again.", None)
        _set_status(c.tid, "running", pending=None)
        c.extra = ("The user paused you and then resumed. The screen may have changed: look at the CURRENT SCREEN "
                   "before acting.")
        return None
    if pending.get("type") == "signin":
        store.add_task_step(c.tid, "You signed in.", {"type": "resumed", "after": "signin"},
                            f"You signed in to {pending.get('host') or 'the site'} and resumed.", None)
        try:
            if hasattr(c.ex, "hide_window"):
                c.ex.hide_window()
        except Exception:  # noqa: BLE001
            pass
        _set_status(c.tid, "running", pending=None)
        c.extra = ("The user signed in themselves in Jarvis's browser. Look at the CURRENT PAGE again and carry on "
                   "with the goal; don't ask for a password.")
        return None
    if pending.get("type") == "question":
        answer = (note or "").strip() or "(the user approved without an answer — continue with what you have)"
        store.add_task_step(c.tid, "The user answered.", {"type": "user_answer", "text": answer}, answer, None)
        _set_status(c.tid, "running", pending=None)
        return None
    if pending.get("type") in REPORT_PENDING:
        store.add_task_step(c.tid, "You approved the expense report.",
                            {"type": "user_decision", "approved": True, "of": "report", "note": note},
                            note or "Approved.", None)
        _set_status(c.tid, "running", pending=None)
        return None

    action = dict(pending.get("action") or {})
    action.pop("approval", None)
    el = None
    if action.get("ref") is not None or pending.get("descriptor"):
        if live and action.get("ref") is not None:
            # the same page is still open: make sure the element is still there
            _, elements = c.ex.observe()
            el = elements.get(action["ref"])
            if el is None and pending.get("descriptor"):
                from .executor import match_element
                el = match_element(pending["descriptor"], elements)
        else:
            el = c.ex.find(pending.get("descriptor"))
        if el is None:
            msg = ("You approved it, but the element is no longer on the page, so nothing was clicked. "
                   "The agent will look at the page again.")
            store.add_task_step(c.tid, "Approved by you.", dict(action, approved=True), msg, _shot(c, n))
            _set_status(c.tid, "running", pending=None)
            c.extra = msg
            return None
        action["ref"] = el["ref"]
    elif action.get("type") == "press" and live:
        el = c.ex.focused()
    try:
        result = c.ex.act(action, el, approved=True)
    except HumanOverride as e:
        store.add_task_step(c.tid, "Approved by you.", dict(action, approved=True, interrupted=True),
                            "Not done: you took over the mouse/keyboard before Jarvis could do it.", None)
        _set_status(c.tid, "running", pending=None)
        return _human_pause(c, str(e))
    except ActionError as e:
        store.add_task_step(c.tid, "Approved by you.", dict(action, approved=True), f"Error: {e}", _shot(c, n))
        _set_status(c.tid, "running", pending=None)
        c.extra = f"The approved action failed: {e}"
        return None
    obs = "Approved by you" + (f" (“{note}”)" if note else "") + ". " + result
    store.add_task_step(c.tid, "Approved by you.", dict(action, approved=True), obs, _shot(c, n))
    _set_status(c.tid, "running", pending=None)
    _activity(c.tid, f"Task #{c.tid}: approved step performed")
    if note:
        c.extra = f"The user approved the last step and said: {note}"
    return None
