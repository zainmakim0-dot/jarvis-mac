"""The executor interface the runner drives, shared by the web and desktop executors.

    class Executor:
        kind: "web" | "desktop" | "screen"
        start(start_url=None)                       open the browser / attach to the app
        observe() -> (text, elements_by_ref)        text for the model + {ref: element dict}
        act(action, element) -> str                 perform one action, return a short note
        screenshot(path) -> str | None              small image for the user's review
        close()
        resume_state() -> dict                      enough to re-create the session after a restart
        restore(state) -> str                       re-open from resume_state() (replays typed values)
        find(descriptor) -> element | None          re-locate an element after a restore

Element dicts are plain JSON (they are stored in task.pending): ref, tag, role, name, type, value,
placeholder, options, checked, disabled, href, submit, form={method, action, submit_name}.
"""
from __future__ import annotations

import json

TEXT_ROLES = {"textbox", "searchbox", "textarea", "combobox", "spinbutton", "slider", "AXTextField", "AXTextArea",
              "AXComboBox", "AXSearchField"}
SELECT_ROLES = {"select", "listbox", "AXPopUpButton", "AXComboBox"}
CHECK_ROLES = {"checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio", "AXCheckBox", "AXRadioButton"}


class ExecutorError(RuntimeError):
    """The executor can't run at all (browser won't start, no Accessibility permission...)."""


class ActionError(RuntimeError):
    """One action failed; the message is fed back to the model as the next observation."""


class FocusChanged(ActionError):
    """Take Over: the front app/window isn't the one the model looked at, so nothing was done.
    The runner re-observes instead of counting it as the model's mistake."""


class HumanOverride(Exception):
    """Take Over: the person touched the mouse/keyboard (or asked to pause) mid-action. The action
    was abandoned before any further event was posted; the runner pauses the task."""


class StopRequested(Exception):
    """Take Over: the person pressed Esc / Stop. Nothing more may happen; the task ends cancelled."""


class NeedsForeground(ActionError):
    """Background Mac-app work: the app ignored the change while it was in the background (the value
    didn't change). Nothing more is tried silently; the runner asks "This step needs <app> in front
    for a second — OK?" and only an approved retry may bring the app forward (then gives the focus back)."""

    def __init__(self, app: str | None, detail: str = ""):
        self.app = app or "the app"
        super().__init__(detail or f"{self.app} ignored the change while it was in the background.")


class NeedsScreen(ExecutorError):
    """Background work can't be done this way (e.g. the app has no usable Accessibility tree). For a
    "Give Jarvis a task" task the runner turns this into the question "use your screen for a moment?"."""


class Executor:
    kind = "base"

    def start(self, start_url: str | None = None) -> None:
        raise NotImplementedError

    def observe(self) -> tuple[str, dict[int, dict]]:
        raise NotImplementedError

    def act(self, action: dict, element: dict | None, approved: bool = False) -> str:
        raise NotImplementedError

    def screenshot(self, path) -> str | None:
        return None

    def close(self) -> None:
        pass

    def focused(self) -> dict | None:
        """The element that has keyboard focus (for judging press(Enter) without a ref)."""
        return None

    def resume_state(self) -> dict:
        return {}

    def restore(self, state: dict) -> str:
        raise NotImplementedError

    def find(self, descriptor: dict | None) -> dict | None:
        if not descriptor:
            return None
        _, elements = self.observe()
        return match_element(descriptor, elements)


# ---------------------------------------------------------------- element helpers

DESC_KEYS = ("tag", "role", "name", "type", "id", "attr_name", "option_value")


def descriptor(el: dict | None, elements: dict[int, dict] | None = None) -> dict | None:
    """What identifies `el` again on a freshly loaded page (refs are reassigned)."""
    if not el:
        return None
    d = {k: el.get(k) for k in DESC_KEYS if el.get(k) not in (None, "")}
    if el.get("form"):
        d["form_action"] = (el["form"] or {}).get("action")
    if elements:
        same = [e for e in sorted(elements.values(), key=lambda e: e.get("ref", 0)) if _same(d, e)]
        d["nth"] = next((i for i, e in enumerate(same) if e.get("ref") == el.get("ref")), 0)
    return d


def _same(d: dict, e: dict) -> bool:
    for k in DESC_KEYS:
        if d.get(k) not in (None, "") and d.get(k) != e.get(k):
            return False
    fa = d.get("form_action")
    if fa and (e.get("form") or {}).get("action") != fa:
        return False
    return True


def match_element(d: dict | None, elements: dict[int, dict]) -> dict | None:
    if not d:
        return None
    cands = [e for e in sorted(elements.values(), key=lambda e: e.get("ref", 0)) if _same(d, e)]
    if not cands:
        # labels sometimes carry live values ("Confirm booking — $412"); fall back to role + id/name attr
        loose = {k: d.get(k) for k in ("tag", "role", "id", "attr_name") if d.get(k)}
        if len(loose) >= 3 or loose.get("id"):
            cands = [e for e in elements.values() if all(e.get(k) == v for k, v in loose.items())]
    if not cands:
        return None
    n = d.get("nth") or 0
    return cands[n] if n < len(cands) else cands[0]


def compact(el: dict | None) -> dict | None:
    """The element as stored in pending (no huge option lists / internals)."""
    if not el:
        return None
    out = {k: v for k, v in el.items() if not k.startswith("_") and k not in ("in_view",)}
    if isinstance(out.get("options"), list) and len(out["options"]) > 12:
        out["options"] = out["options"][:12] + ["…"]
    if isinstance(out.get("value"), str) and len(out["value"]) > 120:
        out["value"] = out["value"][:120] + "…"
    return out


def _q(s) -> str:
    return json.dumps(str(s), ensure_ascii=False)


def format_element(el: dict) -> str:
    """One line per element, written for a small text-only model."""
    role = el.get("role") or el.get("tag") or "element"
    parts = [f"[{el['ref']}] {role}"]
    name = (el.get("name") or "").strip()
    parts.append(_q(name[:100]) if name else '""')
    typ = (el.get("type") or "").lower()
    if role in ("textbox", "searchbox") and typ and typ not in ("text", "search"):
        parts.append(f"type={typ}")
        if typ == "date":
            parts.append("(format YYYY-MM-DD)")
    if "value" in el and role not in ("button", "link"):
        if role in ("select", "listbox", "AXPopUpButton"):
            parts.append(f"selected={_q(el.get('value') or '')}")
        else:
            parts.append(f"value={_q(el.get('value') or '')}")
    if el.get("placeholder") and not el.get("value"):
        parts.append(f"placeholder={_q(el['placeholder'])}")
    if el.get("options"):
        opts = ", ".join(_q(o) for o in el["options"][:20])
        more = f", …+{len(el['options']) - 20 + (el.get('options_more') or 0)} more" if len(el["options"]) > 20 or el.get(
            "options_more") else ""
        parts.append(f"options=[{opts}{more}]")
    if role in CHECK_ROLES or "checked" in el:
        parts.append(f"checked={'true' if el.get('checked') else 'false'}")
    if el.get("required"):
        parts.append("required")
    if el.get("disabled"):
        parts.append("disabled")
    if el.get("readonly"):
        parts.append("read-only")
    if el.get("submit"):
        parts.append("(submits the form)")
    if el.get("confirms"):
        parts.append(f"(asks to confirm: {_q(el['confirms'][:80])})")
    if el.get("href") and role == "link":
        href = el["href"]
        parts.append(f"-> {href[:90]}")
    return " ".join(parts)


def short_label(el: dict | None) -> str:
    if not el:
        return "element"
    name = (el.get("name") or el.get("placeholder") or el.get("role") or "element").strip()
    return f"[{el.get('ref')}] “{name[:60]}”"
