"""What needs the user's approval.

    needs_approval(action, element) -> str | None    # a human-readable reason, or None

Rules (deliberately conservative, cheap and explainable):
- Typing, selecting, ticking, scrolling, waiting, reading: never.
- Clicking a button-like element whose label/value matches settings.agent.approval_keywords
  ("Confirm booking — $412", "Submit", "Pay now", "Cancel subscription"...).
- Clicking a submit button of a POST form (it sends data somewhere), unless its label is plainly
  navigational ("Next", "Continue", "Search"...), or of any form whose action URL looks like a
  checkout / payment / confirmation endpoint.
- Plain links only navigate, so they are judged by where they go (the URL), not their label.
- Pressing Enter inside a form is judged as clicking that form's submit button.
- goto(url) to a checkout / payment / confirm URL.

`element` is the observation dict for the target (web: role, name, type, value, href, submit,
form={method, action, submit_name}; desktop: role, name, value). It may be None.
"""
from __future__ import annotations

import re

from .. import config

CONSEQUENTIAL_URL = re.compile(
    r"/(checkout|pay|payment|payments|purchase|place[-_]?order|confirm|confirmation|unsubscribe|delete)(?=$|[/?#._-])",
    re.I)
# Labels that only move you through a flow; used to excuse submit buttons of POST forms.
SAFE_LABELS = re.compile(
    r"^\s*(next|continue|go|search|find|filter|apply|sort|back|previous|prev|view|show|see|select|choose|"
    r"sign in|log in|login|check availability|update|refresh|add|save draft|preview|review)\b", re.I)
SAFE_PHRASES = ("sign in", "log in", "sign-in", "login")
NEVER = {"type", "set_value", "select", "check", "scroll", "wait", "extract", "ask_user", "done", "fail", "hover",
         "focus", "activate", "open_app"}


def _keywords() -> list[str]:
    try:
        return [k.lower() for k in config.load_settings()["agent"].get("approval_keywords", []) if k]
    except Exception:  # unreadable settings must not crash the agent; fall back to defaults
        return [k.lower() for k in config.DEFAULTS["agent"]["approval_keywords"]]


def keyword_hit(text: str) -> str | None:
    """The approval keyword found in `text` (as a whole word / phrase), or None."""
    t = " ".join((text or "").lower().replace("_", " ").split())
    if not t:
        return None
    for phrase in SAFE_PHRASES:
        t = t.replace(phrase, " ")
    for kw in _keywords():
        if re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?:s|es|ed)?(?![a-z0-9])", t):
            return kw
    return None


def _label(el: dict) -> str:
    parts = [el.get("name"), el.get("text"), el.get("label")]
    if (el.get("type") or "").lower() in ("submit", "button", "image", "reset") or el.get("role") == "button":
        parts.append(el.get("value"))
    seen, out = set(), []
    for p in parts:
        p = (str(p) if p is not None else "").strip()
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return " / ".join(out)


def _quote(el: dict) -> str:
    lab = _label(el) or el.get("role") or "element"
    return f"“{lab[:80]}”"


def _is_link(el: dict) -> bool:
    href = (el.get("href") or "").strip()
    return (el.get("role") == "link" or el.get("tag") == "a") and bool(href) and not href.startswith(
        ("javascript:", "#")) and not el.get("submit")


def _form_reason(form: dict | None, label: str, who: str) -> str | None:
    if not form:
        return None
    action = form.get("action") or ""
    if CONSEQUENTIAL_URL.search(action.split("://", 1)[-1]):
        return f"{who} sends the form to {action}, which looks like a checkout/confirmation step"
    if (form.get("method") or "get").lower() == "post" and not SAFE_LABELS.search(label or ""):
        return f"{who} submits a form (it sends your data to the site)"
    return None


def needs_approval(action: dict, element: dict | None) -> str | None:
    if not action:
        return None
    kind = (action.get("type") or "").lower()
    el = element or {}
    if kind in NEVER:
        return None

    if kind == "goto":
        url = action.get("url") or ""
        if CONSEQUENTIAL_URL.search(url.split("://", 1)[-1]):
            return f"Opening {url} looks like a checkout / payment / confirmation step"
        return None

    if kind in ("click", "press_element"):
        label = _label(el)
        if _is_link(el):
            href = el.get("href") or ""
            if CONSEQUENTIAL_URL.search(href.split("://", 1)[-1]):
                return f"The link {_quote(el)} goes to {href}, which looks like a checkout / confirmation step"
            return None
        kw = keyword_hit(label)
        if kw:
            return f"Clicking {_quote(el)} looks consequential (matches “{kw}”)"
        if el.get("submit"):
            r = _form_reason(el.get("form"), label, f"Clicking {_quote(el)}")
            if r:
                return r
        return None

    if kind == "press":
        key = (action.get("key") or "").lower()
        if key not in ("enter", "return", "numpadenter", "kpenter"):
            # desktop shortcuts like cmd+enter / cmd+s can send or save
            if re.search(r"(cmd|meta|command)\+(enter|return|s|d)$", key):
                return f"The shortcut {action.get('key')} may send or save something"
            return None
        if (el.get("tag") == "textarea") or el.get("role") in ("textarea", "multiline"):
            return None
        form = el.get("form")
        if form:
            submit_name = form.get("submit_name") or ""
            kw = keyword_hit(submit_name)
            if kw:
                return f"Pressing Enter submits the form (its button is “{submit_name}”, matches “{kw}”)"
            r = _form_reason(form, submit_name, "Pressing Enter")
            if r:
                return r
        elif el.get("role") == "button" or (el.get("type") or "") == "submit":
            return needs_approval({"type": "click"}, el)
        return None

    # unknown action types on an element: judge by its label
    kw = keyword_hit(_label(el))
    return f"{kind} on {_quote(el)} looks consequential (matches “{kw}”)" if kw else None
