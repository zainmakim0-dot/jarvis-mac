"""What the agent model sees and how its replies are parsed and checked.

Written for a text-only ~14B local model: one JSON object per turn, integer refs, a fixed
action vocabulary, a single worked example, and the context re-sent in full every step (no
chat history to drift in): goal, profile, knowledge snippets, saved notes, the user's answers,
the last few steps with their results, and the current observation.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from .. import config
from .executor import CHECK_ROLES, SELECT_ROLES, TEXT_ROLES

WEB_ACTIONS = {"goto", "click", "type", "select", "check", "scroll", "press", "wait", "extract", "ask_user",
               "done", "fail", "hover"}
DESKTOP_ACTIONS = {"open_app", "click", "type", "select", "check", "press", "scroll", "wait", "extract", "ask_user",
                   "done", "fail", "focus"}
SCREEN_ACTIONS = {"click", "type", "press", "scroll", "open_app", "switch_app", "wait", "extract", "ask_user", "done",
                  "fail"}
NEEDS_REF = {"click", "type", "select", "check", "hover", "focus"}

ALIASES = {
    "fill": "type", "input": "type", "enter_text": "type", "type_text": "type", "fill_in": "type", "write": "type",
    "set_value": "type", "navigate": "goto", "open": "goto", "open_url": "goto", "visit": "goto", "go_to": "goto",
    "select_option": "select", "choose": "select", "pick": "select", "tick": "check", "toggle": "check",
    "finish": "done", "complete": "done", "finished": "done", "stop": "fail", "give_up": "fail", "error": "fail",
    "ask": "ask_user", "question": "ask_user", "ask_human": "ask_user", "note": "extract", "remember": "extract",
    "save": "extract", "key": "press", "keypress": "press", "press_key": "press", "hit": "press", "sleep": "wait",
    "launch": "open_app", "launch_app": "open_app", "press_button": "click", "tap": "click",
    "switch": "switch_app", "switch_to": "switch_app", "switch_to_app": "switch_app", "focus_app": "switch_app",
    "activate_app": "switch_app", "left_click": "click", "mouse_click": "click",
}


class InvalidAction(ValueError):
    """The model's reply isn't a usable action; the message is fed back to it."""


SYSTEM_WEB = """You are Jarvis's browser agent. You operate a web page for the user, one action per turn.
Reply with exactly one JSON object and nothing else:
{"thought": "<one short sentence: what you see and what you will do>", "action": {"type": "<action type>", ...}}

Action types:
  {"type": "type", "ref": 3, "text": "..."}          replace the text in field [3]
  {"type": "select", "ref": 5, "option": "..."}      choose an option of dropdown [5] (use the option's text)
  {"type": "check", "ref": 7, "checked": true}       tick (true) or untick (false) checkbox / radio [7]
  {"type": "click", "ref": 9}                        click button or link [9]
  {"type": "press", "ref": 3, "key": "Enter"}        press a key (ref optional)
  {"type": "scroll", "direction": "down"}            down | up
  {"type": "goto", "url": "https://..."}             open an address
  {"type": "wait", "seconds": 2}
  {"type": "extract", "note": "..."}                 save a fact from the page for later
  {"type": "ask_user", "question": "..."}            ask the user something (pauses the task)
  {"type": "done", "summary": "..."}                 the goal is finished; summarise what you did
  {"type": "fail", "reason": "..."}                  the goal is impossible

Rules:
1. "ref" is the integer in [brackets] in the ELEMENTS list of the CURRENT PAGE. Only use refs from that list.
2. Exactly one action per turn. You will then see the updated page.
3. Personal details (names, emails, phone numbers, addresses, dates, card numbers) must come from the USER PROFILE, the GOAL, KNOWLEDGE or USER ANSWERS. Never make them up. If a required value is missing, use ask_user.
4. On a form: fill every field you have data for (one field per turn), choose dropdowns and tick needed boxes, then click the button that moves on. Leave optional fields empty when you have no data for them — never write free text (bios, comments, messages) the user didn't give you. Don't tick newsletter / marketing boxes unless asked.
5. Buttons that submit, pay, book, confirm, send, delete or cancel a subscription are SAFE for you to click: Jarvis stops and asks the user for approval before it happens. When only that final step is left, click its button. Never use done instead.
6. Look at RECENT STEPS: don't repeat an action that already worked; a field that shows value="..." is already filled. If an action failed, try something different.
7. Use done only when the goal is complete (for example after the user approved the final step and the page confirms it). Use fail only if the goal truly cannot be done.
8. If the site needs the user to sign in / log in, never type or guess a password: use ask_user with a question starting "Sign in to" — the user signs in themselves in Jarvis's browser and then you carry on.

Example reply:
{"thought": "The search form is filled in, so I click Search [9].", "action": {"type": "click", "ref": 9}}"""

SYSTEM_DESKTOP = """You are Jarvis's Mac agent. You operate a native macOS app for the user through its accessibility controls, one action per turn.
Reply with exactly one JSON object and nothing else:
{"thought": "<one short sentence>", "action": {"type": "<action type>", ...}}

Action types:
  {"type": "click", "ref": 4}                        press button / menu item / control [4]
  {"type": "type", "ref": 2, "text": "..."}          set the text of field [2]
  {"type": "select", "ref": 6, "option": "..."}      choose an item of popup / list [6]
  {"type": "check", "ref": 7, "checked": true}       tick or untick checkbox [7]
  {"type": "press", "key": "cmd+n"}                  keyboard shortcut to the app (ref optional: focuses [ref] first)
  {"type": "open_app", "app": "TextEdit"}            open / switch to an app
  {"type": "scroll", "ref": 3, "direction": "down"}
  {"type": "wait", "seconds": 1}
  {"type": "extract", "note": "..."}
  {"type": "ask_user", "question": "..."}
  {"type": "done", "summary": "..."}
  {"type": "fail", "reason": "..."}

Rules:
1. "ref" is the integer in [brackets] in the ELEMENTS list. Only use refs from that list.
2. Exactly one action per turn.
3. Personal details must come from the USER PROFILE, GOAL, KNOWLEDGE or USER ANSWERS. Never make them up; use ask_user.
4. Buttons that send, save over, delete, buy or confirm are SAFE to click: Jarvis asks the user for approval first. When only that step is left, click it.
5. Don't repeat actions that already worked (see RECENT STEPS).

Example reply:
{"thought": "The note body field [2] is empty, so I type the text.", "action": {"type": "type", "ref": 2, "text": "Groceries: milk, eggs"}}"""


SYSTEM_SCREEN = """You are Jarvis in Take Over mode: you operate the user's real Mac — the real mouse and keyboard, in any app — while the user watches. One action per turn.
Reply with exactly one JSON object and nothing else:
{"thought": "<a few words announcing this step to the user, e.g. Clicking 7 in Calculator>", "action": {"type": "<action type>", ...}}

Action types:
  {"type": "click", "ref": 4}                     click element [4] with the mouse
  {"type": "type", "ref": 2, "text": "..."}       click field [2], then type the text (ref optional: types where the text cursor is)
  {"type": "press", "key": "cmd+n"}               a key or shortcut; Return/Enter is its own press
  {"type": "scroll", "direction": "down"}         down | up (ref optional: scrolls over element [ref])
  {"type": "switch_app", "app": "Safari"}         bring a running app to the front
  {"type": "open_app", "app": "Calculator"}       open an app
  {"type": "wait", "seconds": 1}
  {"type": "extract", "note": "..."}              save a fact for later
  {"type": "ask_user", "question": "..."}         ask the user (pauses)
  {"type": "done", "summary": "..."}              the goal is reached; say what you did / the result
  {"type": "fail", "reason": "..."}

Rules:
1. "ref" is the integer in [brackets] in the ELEMENTS list of the FRONT WINDOW. Only use refs from that list. Elements belong to the front app; to use another app, switch_app or open_app first.
2. Exactly one action per turn; then you see the screen again. Never type a whole calculation or several steps at once.
3. Never type passwords. If a password or code is needed, use ask_user.
4. Personal details must come from the USER PROFILE, GOAL, KNOWLEDGE or USER ANSWERS. Never make them up.
5. Buttons or keys that send, pay, buy, delete, quit, close or confirm are SAFE to use: Jarvis asks the user for approval first. When only that step is left, do it.
6. Check RECENT STEPS and WINDOW TEXT: don't repeat a click that already worked. As soon as the window shows the goal is reached, use done.

Example reply:
{"thought": "Clicking 7 in Calculator", "action": {"type": "click", "ref": 7}}"""


def system_prompt(kind: str) -> str:
    if kind == "screen":
        return SYSTEM_SCREEN
    return SYSTEM_DESKTOP if kind == "desktop" else SYSTEM_WEB


# ---------------------------------------------------------------- the per-step message

def describe_action(a: dict | None) -> str:
    if not isinstance(a, dict):
        return "(no action)"
    t = a.get("type")
    ref = f" [{a['ref']}]" if a.get("ref") is not None else ""
    if t == "type":
        return f"type{ref} {json.dumps(str(a.get('text', ''))[:80], ensure_ascii=False)}"
    if t == "select":
        return f"select{ref} {json.dumps(str(a.get('option', ''))[:60], ensure_ascii=False)}"
    if t == "check":
        return f"check{ref} {'true' if a.get('checked', True) else 'false'}"
    if t == "goto":
        return f"goto {a.get('url')}"
    if t == "press":
        return f"press{ref} {a.get('key')}"
    if t == "scroll":
        return f"scroll {a.get('direction', 'down')}"
    if t in ("ask_user",):
        return f"ask_user {json.dumps(str(a.get('question', ''))[:120], ensure_ascii=False)}"
    if t == "extract":
        return f"extract {json.dumps(str(a.get('note', ''))[:120], ensure_ascii=False)}"
    if t == "user_answer":
        return "user answered"
    if t == "user_decision":
        return "user " + ("approved" if a.get("approved") else "rejected")
    if t in ("open_app", "switch_app"):
        return f"{t} {a.get('app')}"
    if t == "paused":
        return "paused by the user"
    if t == "resumed":
        return "user resumed"
    return f"{t}{ref}"


def history_lines(steps: list[dict], limit: int = 6) -> list[str]:
    lines = []
    for s in steps[-limit:]:
        a = s.get("action") if isinstance(s.get("action"), dict) else None
        obs = " ".join(str(s.get("observation") or "").split())
        if len(obs) > 260:
            obs = obs[:257] + "…"
        lines.append(f"{s.get('n')}. {describe_action(a)} → {obs}")
    return lines


def answers_from(steps: list[dict]) -> list[tuple[str, str]]:
    out, q = [], None
    for s in steps:
        a = s.get("action") if isinstance(s.get("action"), dict) else {}
        if a.get("type") == "ask_user":
            q = a.get("question")
        elif a.get("type") == "user_answer":
            out.append((q or "(question)", str(a.get("text") or "")))
            q = None
    return out


def notes_from(steps: list[dict]) -> list[str]:
    return [str(s["action"].get("note")) for s in steps
            if isinstance(s.get("action"), dict) and s["action"].get("type") == "extract" and s["action"].get("note")]


def build_message(goal: str, profile: dict, kb: list[str], steps: list[dict], observation: str, step_no: int,
                  max_steps: int, extra: str | None = None, where: str = "CURRENT PAGE") -> str:
    today = datetime.fromtimestamp(config.now()).strftime("%A %Y-%m-%d")
    parts = [f"GOAL: {goal}", f"TODAY: {today}"]
    if profile:
        parts.append("USER PROFILE (use these exact values):\n" + "\n".join(f"- {k}: {v}" for k, v in profile.items()))
    else:
        parts.append("USER PROFILE: (empty — ask_user for any personal detail you need)")
    if kb:
        parts.append("KNOWLEDGE (from the user's own data; may help):\n" + "\n".join(f"- {k}" for k in kb))
    ans = answers_from(steps)
    if ans:
        parts.append("USER ANSWERS:\n" + "\n".join(f"- Q: {q}\n  A: {a}" for q, a in ans))
    notes = notes_from(steps)
    if notes:
        parts.append("NOTES YOU SAVED:\n" + "\n".join(f"- {n}" for n in notes[-8:]))
    hist = history_lines(steps)
    parts.append("RECENT STEPS (oldest first):\n" + ("\n".join(hist) if hist else "(none yet — this is the first step)"))
    if extra:
        parts.append("NOTE FROM JARVIS: " + extra)
    parts.append(f"{where} (step {step_no} of at most {max_steps}):\n{observation}")
    parts.append('Reply with one JSON object: {"thought": "...", "action": {"type": "...", ...}}')
    return "\n\n".join(parts)


# ---------------------------------------------------------------- parsing + validation

def _to_ref(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    m = re.search(r"\d+", str(v))
    return int(m.group(0)) if m else None


def parse_decision(out, kind: str = "web") -> tuple[str, dict]:
    """Normalise the model's JSON into (thought, action). Raises InvalidAction."""
    known = SCREEN_ACTIONS if kind == "screen" else DESKTOP_ACTIONS if kind == "desktop" else WEB_ACTIONS
    if isinstance(out, list):
        out = next((x for x in out if isinstance(x, dict)), None)
    if not isinstance(out, dict):
        raise InvalidAction('Reply with a JSON object like {"thought": "...", "action": {"type": "click", "ref": 3}}.')
    thought = str(out.get("thought") or out.get("reasoning") or out.get("reason_for_action") or "").strip()
    a = out.get("action", None)
    if isinstance(a, list):
        a = next((x for x in a if isinstance(x, dict)), a[0] if a else None)
    if isinstance(a, str):
        a = {"type": a, **{k: v for k, v in out.items() if k not in ("thought", "action")}}
    elif a is None:
        a = {k: v for k, v in out.items() if k != "thought"} if ("type" in out or "action_type" in out) else None
    if isinstance(a, dict) and "type" not in a:
        if "action_type" in a:
            a["type"] = a.pop("action_type")
        elif len(a) == 1 and isinstance(next(iter(a.values())), dict):  # {"click": {"ref": 3}}
            k, v = next(iter(a.items()))
            a = {"type": k, **v}
        elif "name" in a and isinstance(a["name"], str) and a["name"].lower() in known | set(ALIASES):
            a["type"] = a.pop("name")
    if not isinstance(a, dict) or not a.get("type"):
        raise InvalidAction('Your reply has no "action" with a "type". Use e.g. {"thought": "...", "action": '
                            '{"type": "click", "ref": 3}}.')
    a = dict(a)
    t = str(a["type"]).strip().lower().replace("-", "_").replace(" ", "_")
    if t == "uncheck":
        t = "check"
        a["checked"] = False
    t = ALIASES.get(t, t)
    if t not in known:
        raise InvalidAction(f"Unknown action type {a['type']!r}. Use one of: {', '.join(sorted(known))}.")
    a["type"] = t
    # common synonyms for the arguments
    for key in ("ref", "element", "element_id", "id", "index", "target", "element_ref"):
        if key in a and _to_ref(a.get(key)) is not None:
            a["ref"] = _to_ref(a[key])
            break
    for k in ("element", "element_id", "id", "index", "target", "element_ref"):
        a.pop(k, None)
    if t == "type" and a.get("text") is None:
        for k in ("value", "content", "input", "string"):
            if a.get(k) is not None:
                a["text"] = a.pop(k)
                break
    if t == "select" and a.get("option") is None:
        for k in ("value", "label", "text", "choice"):
            if a.get(k) is not None:
                a["option"] = a.pop(k)
                break
    if t == "goto" and not a.get("url"):
        for k in ("href", "link", "address"):
            if a.get(k):
                a["url"] = a.pop(k)
    if t == "done" and not a.get("summary"):
        a["summary"] = a.pop("result", None) or a.pop("message", None) or a.pop("text", None) or thought or "Done."
    if t == "fail" and not a.get("reason"):
        a["reason"] = a.pop("message", None) or a.pop("text", None) or thought or "The agent gave up."
    if t == "ask_user" and not a.get("question"):
        a["question"] = a.pop("text", None) or a.pop("message", None) or ""
    if t == "extract" and not a.get("note"):
        a["note"] = a.pop("text", None) or a.pop("value", None) or thought
    if t == "press" and not a.get("key"):
        a["key"] = a.pop("keys", None) or a.pop("text", None)
    if t in ("open_app", "switch_app") and not a.get("app"):
        a["app"] = a.pop("name", None) or a.pop("text", None) or a.pop("application", None)
    if t == "check" and "checked" in a and not isinstance(a["checked"], bool):
        a["checked"] = str(a["checked"]).strip().lower() not in ("false", "0", "no", "off", "")
    if t == "check" and "checked" not in a:
        a["checked"] = True
    if t == "scroll":
        a["direction"] = str(a.get("direction") or a.get("dir") or "down").lower()
        a.pop("dir", None)
    return thought, a


def validate(action: dict, elements: dict[int, dict], kind: str = "web") -> str | None:
    """Problems that should be fed back to the model instead of executed."""
    t = action["type"]
    ref = action.get("ref")
    if kind == "screen" and t == "type" and ref is None:
        pass  # Take Over may type where the text cursor already is
    elif t in NEEDS_REF or (t == "press" and ref is not None) or (t == "scroll" and ref is not None):
        if ref is None:
            return f'{t} needs "ref": the [number] of an element from the ELEMENTS list.'
        if ref not in elements:
            return (f"There is no element [{ref}] on this page (refs change when the page changes). "
                    + candidates(t, elements))
        el = elements[ref]
        if el.get("disabled") and t in ("click", "type", "select", "check"):
            return f"[{ref}] “{el.get('name') or el.get('role')}” is disabled right now. Fill the required fields first or try another element."
        role = el.get("role")
        if t == "type" and (role not in TEXT_ROLES or el.get("tag") == "select"):
            return f"[{ref}] “{el.get('name') or role}” is a {role}, not a text field. " + candidates(t, elements)
        if t == "select" and role not in SELECT_ROLES:
            return f"[{ref}] “{el.get('name') or role}” is a {role}, not a dropdown. " + candidates(t, elements)
        if t == "check" and role not in CHECK_ROLES:
            return f"[{ref}] “{el.get('name') or role}” is a {role}, not a checkbox. " + candidates(t, elements)
    if t == "type" and action.get("text") is None:
        return 'type needs "text".'
    if t == "type" and not isinstance(action.get("text"), str):
        action["text"] = str(action["text"])
    if t == "select" and action.get("option") in (None, ""):
        return 'select needs "option": the text of one of the options.'
    if t == "goto" and not action.get("url"):
        return 'goto needs "url".'
    if t == "press" and not action.get("key"):
        return 'press needs "key", e.g. "Enter".'
    if t == "ask_user" and not str(action.get("question") or "").strip():
        return 'ask_user needs "question".'
    if t in ("open_app", "switch_app") and not str(action.get("app") or "").strip():
        return f'{t} needs "app", e.g. "Safari".'
    return None


def candidates(t: str, elements: dict[int, dict], limit: int = 8) -> str:
    """'Text fields on this page: [23] “Destination”, …' — the elements an action of type t can target."""
    if t == "type":
        kind, ok = "Text fields", lambda e: e.get("role") in TEXT_ROLES and e.get("tag") != "select"
    elif t == "select":
        kind, ok = "Dropdowns", lambda e: e.get("role") in SELECT_ROLES
    elif t == "check":
        kind, ok = "Checkboxes", lambda e: e.get("role") in CHECK_ROLES
    else:
        kind, ok = "Buttons and links", lambda e: e.get("role") not in TEXT_ROLES | SELECT_ROLES
    found = [e for _, e in sorted(elements.items()) if ok(e) and not e.get("disabled")]
    if not found:
        return f"There are no {kind.lower()} on this page."
    shown = ", ".join(f"[{e['ref']}] “{(e.get('name') or e.get('placeholder') or e.get('role') or '')[:40]}”"
                      for e in found[:limit])
    return f"{kind} on this page: {shown}" + (" …" if len(found) > limit else "") + "."


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NUMBER_RE = re.compile(r"\+?\d[\d ().-]{6,}\d")


def invented_data(text: str, known: str, field: dict | None = None) -> str | None:
    """An email / long number in `text` that appears nowhere the agent could have learned it."""
    if not text:
        return None
    typ = ((field or {}).get("type") or "").lower()
    if typ in ("date", "number", "time", "datetime-local", "month", "range"):
        return None
    low = known.lower()
    for e in EMAIL_RE.findall(text):
        if e.lower() not in low:
            return f"the email address {e}"
    digits_known = re.sub(r"\D", "", known)
    for n in NUMBER_RE.findall(text):
        d = re.sub(r"\D", "", n)
        if len(d) >= 7 and d not in digits_known and not re.fullmatch(r"(19|20)\d{6}", d):
            return f"the number {n.strip()}"
    return None
