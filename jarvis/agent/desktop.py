"""Desktop executor: operate a native macOS app through the Accessibility API (pyobjc).

- observe(): the target app's focused window AX tree → numbered elements (role, title, value,
  description) + a text excerpt of its static text. Refs are kept stable across observations
  for elements that are still there (CFEqual on the AXUIElement).
- click → AXPress (or AXConfirm / AXPick / AXOpen); type → AXFocused + set AXValue, falling back
  to keyboard events posted with CGEventPostToPid (the user's cursor and frontmost app are not
  touched); press(key) with modifiers → CGEventPostToPid; select on a popup → press it and pick
  the matching menu item; open_app → `open -a`.
- Needs Accessibility permission (AXIsProcessTrusted); start() raises ExecutorError with the
  System Settings path if it's missing.
- Background (settings.agent.background, the default): the app is opened with `open -g` and never
  activated; the cursor is never moved. Every change is read back: if the app ignored it while in the
  background (the value didn't change), NeedsForeground is raised and the runner asks "This step needs
  <app> in front for a second — OK?"; only that approved retry brings the app forward, and the app you
  were using gets the focus straight back. An app whose window exposes no controls at all raises
  NeedsScreen at start (a "Give Jarvis a task" task then asks to use your screen).
- A transparent, click-through overlay window draws the virtual cursor at the target's frame — in the
  background only when that spot of the target app's window is actually visible (never over your app).
  AppKit windows can only be created on the main thread, so the overlay is drawn only when this
  runs on the main thread or inside a running NSApplication (the menu bar app); otherwise it is
  skipped (logged once) and everything else works the same.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
import time
from pathlib import Path

from .executor import (ActionError, CHECK_ROLES, Executor, ExecutorError, NeedsForeground, NeedsScreen, format_element,
                       short_label)

log = logging.getLogger("jarvis.agent.desktop")

AX_SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
MAX_ELEMENTS = 90
MAX_NODES = 2500
MAX_DEPTH = 30

ROLE_MAP = {
    "AXButton": "button", "AXTextField": "textbox", "AXSecureTextField": "textbox", "AXTextArea": "textarea",
    "AXSearchField": "searchbox", "AXComboBox": "combobox", "AXCheckBox": "checkbox", "AXRadioButton": "radio",
    "AXPopUpButton": "select", "AXMenuButton": "button", "AXLink": "link", "AXMenuItem": "menuitem",
    "AXSlider": "slider", "AXIncrementor": "spinbutton", "AXDisclosureTriangle": "button", "AXTab": "tab",
    "AXCell": "cell", "AXRow": "row", "AXSwitch": "switch", "AXColorWell": "button", "AXDateField": "textbox",
}
INTERACTIVE = set(ROLE_MAP) - {"AXCell", "AXRow"}
TEXT_ROLES = {"AXStaticText", "AXHeading"}

# US-layout virtual key codes
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "forwarddelete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126, "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96,
}
MODS = {"cmd": "command", "command": "command", "meta": "command", "ctrl": "control", "control": "control",
        "alt": "option", "option": "option", "opt": "option", "shift": "shift", "fn": "fn"}


# Apps that can run commands / change the system: only when literally the task's declared app,
# and even then the runner asks before the first action in them.
SENSITIVE_APPS = {"terminal", "com.apple.terminal", "iterm", "iterm2", "com.googlecode.iterm2", "script editor",
                  "com.apple.scripteditor2", "automator", "com.apple.automator", "shortcuts", "com.apple.shortcuts",
                  "system settings", "system preferences", "com.apple.systempreferences", "com.apple.settings",
                  "warp", "dev.warp.warp-stable", "ghostty", "com.mitchellh.ghostty", "kitty", "alacritty",
                  "hyper", "console", "activity monitor"}
from .policy import CODE_APPS  # noqa: E402  (one list of code-capable apps for both executors)
SENSITIVE_APPS |= CODE_APPS
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]")
SYNTHETIC_TAG = 0x4A415256          # same tag as Take Over's events: a running takeover never mistakes them for you


def _norm_app(name: str | None) -> str:
    n = " ".join(str(name or "").strip().lower().split())
    for suffix in (".app",):
        n = n.removesuffix(suffix)
    return n.rsplit("/", 1)[-1]


def is_sensitive_app(name: str | None) -> bool:
    return _norm_app(name) in SENSITIVE_APPS


def _bundle_name(bundle_id: str) -> str | None:
    """The app name for a bundle id ('com.apple.TextEdit' → 'textedit'), if installed."""
    try:
        from AppKit import NSWorkspace
        url = NSWorkspace.sharedWorkspace().URLForApplicationWithBundleIdentifier_(bundle_id)
        return _norm_app(url.path()) if url is not None else None
    except Exception:  # noqa: BLE001
        return None


def same_app(requested: str | None, declared: str | None) -> bool:
    """Case-insensitive name or bundle-id match between what the model asks for and the task's app."""
    r, d = _norm_app(requested), _norm_app(declared)
    if not r or not d:
        return False
    if r == d:
        return True
    names_r = {r} | ({_bundle_name(requested)} if "." in r else set())
    names_d = {d} | ({_bundle_name(declared)} if "." in d else set())
    return bool((names_r & names_d) - {None})


def _setting_background() -> bool:
    try:
        from .. import config
        v = config.load_settings().get("agent", {}).get("background", True)
    except Exception:  # noqa: BLE001
        v = True
    return str(v).lower() not in ("false", "0", "no", "off")


def frontmost_pid() -> int | None:
    try:
        from AppKit import NSWorkspace
        a = NSWorkspace.sharedWorkspace().frontmostApplication()
        return int(a.processIdentifier()) if a is not None else None
    except Exception:  # noqa: BLE001
        return None


def activate_pid(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        from AppKit import NSRunningApplication
        a = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        return bool(a is not None and a.activateWithOptions_(0))
    except Exception:  # noqa: BLE001
        return False


def visible_at(x: float, y: float, pid: int | None) -> bool:
    """Is the spot (x, y) — global top-left coordinates — showing a window of `pid` right now (the
    frontmost normal window there belongs to it)? Jarvis's own overlay windows are skipped."""
    if not pid:
        return False
    try:
        import os as _os
        import Quartz as Q
        info = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements,
                                            Q.kCGNullWindowID) or []
        me = _os.getpid()
        for w in info:      # front to back
            owner = int(w.get("kCGWindowOwnerPID", -1))
            if owner == me or int(w.get("kCGWindowLayer", 0)) != 0 or float(w.get("kCGWindowAlpha", 1)) == 0:
                continue
            b = w.get("kCGWindowBounds") or {}
            bx, by = float(b.get("X", 0)), float(b.get("Y", 0))
            if bx <= x <= bx + float(b.get("Width", 0)) and by <= y <= by + float(b.get("Height", 0)):
                return owner == int(pid)
    except Exception:  # noqa: BLE001
        return False
    return False


def _same_text(a, b) -> bool:
    return " ".join(str(a or "").split()) == " ".join(str(b or "").split())


def ax_trusted() -> bool:
    try:
        from ApplicationServices import AXIsProcessTrusted
        return bool(AXIsProcessTrusted())
    except Exception:  # noqa: BLE001
        return False


def _ax():
    import ApplicationServices as AS
    return AS


def _attr(el, name):
    AS = _ax()
    try:
        err, val = AS.AXUIElementCopyAttributeValue(el, name, None)
    except Exception:  # noqa: BLE001
        return None
    return val if err == 0 else None


def _point_size(el) -> tuple[float, float, float, float] | None:
    AS = _ax()
    pos, size = _attr(el, "AXPosition"), _attr(el, "AXSize")
    if pos is None or size is None:
        return None
    try:
        ok1, p = AS.AXValueGetValue(pos, AS.kAXValueCGPointType, None)
        ok2, s = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
        if ok1 and ok2:
            return float(p.x), float(p.y), float(s.width), float(s.height)
    except Exception:  # noqa: BLE001
        return None
    return None


def _s(v, limit=200) -> str:
    if v is None:
        return ""
    try:
        t = str(v)
    except Exception:  # noqa: BLE001
        return ""
    return " ".join(t.split())[:limit]


_CANON_TO_MAC = {"Enter": "return", "NumpadEnter": "enter", "Space": "space", "Tab": "tab", "Escape": "escape",
                 "Backspace": "backspace", "Delete": "forwarddelete", "ArrowUp": "up", "ArrowDown": "down",
                 "ArrowLeft": "left", "ArrowRight": "right", "PageUp": "pageup", "PageDown": "pagedown",
                 "Home": "home", "End": "end"}
_CANON_MODS = {"Meta": "command", "Control": "control", "Alt": "option", "Shift": "shift"}


def parse_key(key: str) -> tuple[int, list[str]]:
    """'cmd+shift+n' → (keycode, ['command', 'shift']). Uses the same normalisation as the policy."""
    from .policy import normalize_key
    norm = normalize_key(key)
    if not norm:
        raise ActionError("press needs a key")
    parts = norm.split("+")
    if norm.endswith("++"):
        parts = norm[:-2].split("+") + ["+"]
    *mods, base = parts
    if any(m not in _CANON_MODS for m in mods):
        raise ActionError(f"Unknown modifier in {key!r}")
    k = _CANON_TO_MAC.get(base, base.lower())
    if k not in KEYCODES:
        raise ActionError(f"Unknown key {key!r}")
    return KEYCODES[k], [_CANON_MODS[m] for m in mods]


class DesktopExecutor(Executor):
    kind = "desktop"

    def __init__(self, task_id: int | None = None, app: str | None = None, background: bool | None = None):
        self.task_id = task_id
        self.background = _setting_background() if background is None else bool(background)
        self.declared_app = app          # the only app this task may open / operate
        self.app_name = app
        self.pid: int | None = None
        self.app_el = None
        self._els: dict[int, object] = {}     # ref -> AXUIElement
        self._elements: dict[int, dict] = {}
        self._next_ref = 1
        self.overlay = None

    # ------------------------------------------------------------ lifecycle

    def start(self, start_url: str | None = None) -> None:
        if not ax_trusted():
            raise ExecutorError(
                "Jarvis needs Accessibility permission to operate Mac apps. Turn it on in System Settings → "
                f"Privacy & Security → Accessibility for the app running Jarvis ({AX_SETTINGS_URL}), then try again.")
        if self.app_name:
            self._attach(self.app_name, launch=True)
            if self.background:
                self._check_usable()
        try:
            self.overlay = Overlay.create()
        except Exception as e:  # noqa: BLE001
            log.info("cursor overlay unavailable: %s", e)
            self.overlay = None

    def _check_usable(self) -> None:
        """A window with no controls and no text at all can't be worked through Accessibility."""
        win = self._window()
        if win is None:
            return              # no window yet: the agent can open one (cmd+n)
        found, texts = self.walk(win)
        if not found and not texts:
            raise NeedsScreen(f"{self.app_name} doesn't show its controls to Jarvis, so it can't be worked in "
                              "the background.")

    def _running_app(self, name: str):
        from AppKit import NSRunningApplication, NSWorkspace
        low = name.lower().removesuffix(".app")
        for a in NSWorkspace.sharedWorkspace().runningApplications():
            n = _s(a.localizedName()).lower()
            b = _s(a.bundleIdentifier()).lower()
            if n == low or b == low:
                return a
        # NSWorkspace's list only refreshes on a running main run loop (not in a worker thread);
        # ask Launch Services directly for apps started after this process launched.
        try:
            r = subprocess.run(["lsappinfo", "info", "-only", "pid", name.removesuffix(".app")],
                               capture_output=True, text=True, timeout=5)
            m = re.search(r'"pid"\s*=\s*(\d+)', r.stdout)
            if m:
                return NSRunningApplication.runningApplicationWithProcessIdentifier_(int(m.group(1)))
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    def _attach(self, name: str, launch: bool = False) -> str:
        a = self._running_app(name)
        launched = False
        if a is None and launch:
            # -g: open it behind your work; it never comes to the front by itself
            cmd = ["open", "-g", "-a", name] if self.background else ["open", "-a", name]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
            if r.returncode != 0:
                raise ActionError(f"Couldn't open the app {name!r}: {r.stderr.strip()[:200]}")
            launched = True
            for _ in range(40):
                time.sleep(0.25)
                a = self._running_app(name)
                if a is not None:
                    break
        if a is None:
            raise ActionError(f"The app {name!r} isn't running")
        self.app_name = _s(a.localizedName()) or name
        self.pid = int(a.processIdentifier())
        self.app_el = _ax().AXUIElementCreateApplication(self.pid)
        self._els.clear()
        if launched:
            time.sleep(0.8)
        return f"{'Opened' if launched else 'Using'} {self.app_name}."

    def close(self) -> None:
        if self.overlay is not None:
            try:
                self.overlay.hide()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ observe

    def _window(self):
        if self.app_el is None:
            return None
        for attr in ("AXFocusedWindow", "AXMainWindow"):
            w = _attr(self.app_el, attr)
            if w is not None:
                return w
        ws = _attr(self.app_el, "AXWindows") or []
        return ws[0] if len(ws) else None

    def _ref_for(self, el) -> int:
        try:
            from CoreFoundation import CFEqual
        except Exception:  # noqa: BLE001
            CFEqual = None  # noqa: N806
        for ref, old in self._els.items():
            try:
                if (CFEqual(old, el) if CFEqual else old == el):
                    return ref
            except Exception:  # noqa: BLE001
                continue
        ref = self._next_ref
        self._next_ref += 1
        return ref

    def walk(self, root) -> tuple[list[tuple[object, dict]], list[str]]:
        """(interactive elements with their AX objects, static texts) under `root`."""
        found, texts = [], []
        stack = [(root, 0)]
        seen = 0
        while stack and seen < MAX_NODES:
            el, depth = stack.pop()
            seen += 1
            role = _s(_attr(el, "AXRole"), 60)
            if role in TEXT_ROLES:
                t = _s(_attr(el, "AXValue")) or _s(_attr(el, "AXTitle")) or _s(_attr(el, "AXDescription"))
                if t:
                    texts.append(t)
            elif role in INTERACTIVE and len(found) < MAX_ELEMENTS:
                found.append((el, self._describe(el, role)))
            if depth < MAX_DEPTH and role not in ("AXMenuBar",):
                kids = _attr(el, "AXChildren") or []
                for k in reversed(list(kids)):
                    stack.append((k, depth + 1))
        return found, texts

    def _describe(self, el, role: str) -> dict:
        title = _s(_attr(el, "AXTitle"), 120)
        desc = _s(_attr(el, "AXDescription"), 120)
        if not title:
            tui = _attr(el, "AXTitleUIElement")
            if tui is not None:
                title = _s(_attr(tui, "AXValue"), 120) or _s(_attr(tui, "AXTitle"), 120)
        name = title or desc or _s(_attr(el, "AXPlaceholderValue"), 120) or _s(_attr(el, "AXHelp"), 120) \
            or _s(_attr(el, "AXIdentifier"), 60) or _s(_attr(el, "AXRoleDescription"), 60)
        d = {"role": ROLE_MAP.get(role, role), "ax_role": role, "name": name, "tag": role}
        if desc and desc != name:
            d["description"] = desc
        v = _attr(el, "AXValue")
        r = d["role"]
        if r in CHECK_ROLES or r == "switch":
            try:
                d["checked"] = bool(int(v)) if v is not None else False
            except (TypeError, ValueError):
                d["checked"] = False
        elif v is not None and r not in ("button", "menuitem", "link"):
            d["value"] = "••••••" if role == "AXSecureTextField" and _s(v) else _s(v, 200)
        enabled = _attr(el, "AXEnabled")
        if enabled is not None and not bool(enabled):
            d["disabled"] = True
        if _attr(el, "AXFocused"):
            d["focused"] = True
        ph = _s(_attr(el, "AXPlaceholderValue"), 80)
        if ph and ph != name:
            d["placeholder"] = ph
        frame = _point_size(el)
        if frame:
            d["frame"] = [round(x) for x in frame]
        return d

    def observe(self) -> tuple[str, dict[int, dict]]:
        if self.app_el is None:
            return ("No app is open yet. Use open_app to open one.\nELEMENTS (0):\n(none)", {})
        win = self._window()
        if win is None:
            return (f"APP: {self.app_name}\n{self.app_name} has no open window. Try press cmd+n or open_app.\n"
                    "ELEMENTS (0):\n(none)", {})
        found, texts = self.walk(win)
        els, elements = {}, {}
        for ax, d in found:
            ref = self._ref_for(ax)
            d["ref"] = ref
            els[ref] = ax
            elements[ref] = d
        self._els, self._elements = els, elements
        title = _s(_attr(win, "AXTitle"), 120)
        lines = [f"APP: {self.app_name}", f"WINDOW: {title}"]
        text = "\n".join(dict.fromkeys(texts))[:2500]
        lines += ["WINDOW TEXT:", text or "(none)"]
        lines.append(f"ELEMENTS ({len(elements)}):")
        lines += [format_element(e) for e in elements.values()] or ["(no controls found)"]
        return "\n".join(lines), elements

    def focused(self) -> dict | None:
        el = _attr(self.app_el, "AXFocusedUIElement") if self.app_el is not None else None
        if el is None:
            return None
        ref = self._ref_for(el)
        if ref in self._elements:
            return self._elements[ref]
        return self._describe(el, _s(_attr(el, "AXRole"), 60))

    # ------------------------------------------------------------ act

    def _show_cursor(self, el: dict | None, label: str) -> None:
        if self.overlay is None or not el or not el.get("frame"):
            return
        x, y, w, h = el["frame"]
        tx, ty = x + min(w / 2, 40), y + h / 2
        if self.background and not visible_at(tx, ty, self.pid):
            self.overlay.hide()           # that spot isn't on screen: never draw over the app you're using
            self.overlay.pos = None
            return
        self.overlay.glide(tx, ty, label)

    def point_at(self, el: dict, label: str) -> None:
        self._show_cursor(el, label)

    def act(self, action: dict, element: dict | None, approved: bool = False) -> str:
        AS = _ax()
        t = action.get("type")
        if t == "open_app":
            want = str(action.get("app") or "")
            if not self.declared_app:
                raise ActionError("This task has no declared app, so the agent can't open apps.")
            if not same_app(want, self.declared_app):
                raise ActionError(f"This task may only use {self.declared_app}; opening {want!r} isn't allowed.")
            return self._attach(self.declared_app, launch=True)
        if t == "wait":
            s = max(0.2, min(float(action.get("seconds") or 1), 10))
            time.sleep(s)
            return f"Waited {s:g}s."
        if self.pid is None:
            raise ActionError("No app is open. Use open_app first.")
        if t == "press":
            if action.get("ref") is not None:
                self._ax_el(action["ref"])
                AS.AXUIElementSetAttributeValue(self._ax_el(action["ref"]), "AXFocused", True)
            code, mods = parse_key(action.get("key"))
            self._post_key(code, mods)
            time.sleep(0.3)
            return f"Pressed {action.get('key')}."
        if t == "scroll":
            self._scroll(str(action.get("direction") or "down"))
            return f"Scrolled {action.get('direction') or 'down'}."
        ref = action.get("ref")
        ax = self._ax_el(ref)
        el = element or self._elements.get(ref) or {}
        if t == "click":
            self._show_cursor(el, f"Clicking “{(el.get('name') or '')[:40]}”")
            self._press(ax)
            time.sleep(0.35)
            return f"Pressed {short_label(el)}."
        if t == "focus":
            AS.AXUIElementSetAttributeValue(ax, "AXFocused", True)
            return f"Focused {short_label(el)}."
        front = bool(action.get("foreground")) and approved
        if t == "type":
            text = str(action.get("text") or "")
            if CONTROL_CHARS.search(text):
                # a newline typed into Messages / Terminal sends or runs it; Return is a separate,
                # approval-gated press action
                raise ActionError("The text contains a line break, tab or other control character, which Jarvis "
                                  "won't type into a Mac app. Type a single line; to press Return use the press "
                                  "action (it asks the user first).")
            self._show_cursor(el, f"Typing into “{(el.get('name') or '')[:40]}”…")
            if front:
                return self._in_front(lambda: self._type_keys(ax, text), f"Typed {json.dumps(text[:120])} into "
                                      f"{short_label(el)} (with {self.app_name} in front for a moment).")
            AS.AXUIElementSetAttributeValue(ax, "AXFocused", True)
            err = AS.AXUIElementSetAttributeValue(ax, "AXValue", text)
            if err != 0 or self._ignored(ax, text):
                # not settable (or ignored): select all and type it as keystrokes to this app only
                self._type_keys(ax, text)
            time.sleep(0.2)
            if self.background and self._ignored(ax, text):
                raise NeedsForeground(self.app_name, f"{self.app_name} didn't take the text while it was in the "
                                                     "background.")
            return f"Typed {json.dumps(text[:120])} into {short_label(el)}."
        if t == "check":
            want = bool(action.get("checked", True))
            if bool(el.get("checked")) != want:
                self._show_cursor(el, f"{'Ticking' if want else 'Unticking'} “{(el.get('name') or '')[:40]}”")
                if front:
                    return self._in_front(lambda: self._press(ax), f"{'Ticked' if want else 'Unticked'} "
                                          f"{short_label(el)} (with {self.app_name} in front for a moment).")
                self._press(ax)
                if self.background:
                    time.sleep(0.15)
                    now = _attr(ax, "AXValue")
                    try:
                        if now is not None and bool(int(now)) != want:
                            raise NeedsForeground(self.app_name, f"{self.app_name} didn't change the checkbox while "
                                                                 "it was in the background.")
                    except (TypeError, ValueError):
                        pass
            return f"{'Ticked' if want else 'Unticked'} {short_label(el)}."
        if t == "select":
            return self._select(ax, el, str(action.get("option") or ""))
        raise ActionError(f"The Mac executor can't do {t!r}.")

    def _ignored(self, ax, text: str) -> bool:
        """The field still doesn't show the text (only when its value can be read back at all)."""
        if _s(_attr(ax, "AXRole"), 60) == "AXSecureTextField":
            return False                  # its value can't be read back
        now = _attr(ax, "AXValue")
        if now is None or not isinstance(now, str):
            return False
        want = " ".join(str(text).split())
        return not (_same_text(now, text) or (want and want in " ".join(now.split())))

    def _type_keys(self, ax, text: str) -> None:
        AS = _ax()
        AS.AXUIElementSetAttributeValue(ax, "AXFocused", True)
        self._post_key(KEYCODES["a"], ["command"])
        self._type_text(text)

    def _in_front(self, fn, note: str) -> str:
        """You approved bringing the app forward for this one step: do it, then give the focus back."""
        prev = frontmost_pid()
        activate_pid(self.pid)
        end = time.monotonic() + 1.5
        while time.monotonic() < end and frontmost_pid() != self.pid:
            time.sleep(0.05)
        try:
            fn()
            time.sleep(0.2)
        finally:
            if prev and prev != self.pid:
                activate_pid(prev)
        return note

    def _ax_el(self, ref):
        if ref is None or int(ref) not in self._els:
            raise ActionError(f"There is no element [{ref}] in the window.")
        return self._els[int(ref)]

    def _press(self, ax) -> None:
        AS = _ax()
        try:
            err, names = AS.AXUIElementCopyActionNames(ax, None)
            names = list(names or []) if err == 0 else []
        except Exception:  # noqa: BLE001
            names = []
        for a in ("AXPress", "AXConfirm", "AXPick", "AXOpen", "AXShowMenu"):
            if a in names or not names:
                err = AS.AXUIElementPerformAction(ax, a)
                if err == 0:
                    return
        raise ActionError("That element can't be pressed (it offers: " + ", ".join(names[:6]) + ")")

    def _select(self, ax, el: dict, option: str) -> str:
        self._press(ax)
        time.sleep(0.35)
        menu_items = []
        for kid in _attr(ax, "AXChildren") or []:
            if _s(_attr(kid, "AXRole")) == "AXMenu":
                menu_items += list(_attr(kid, "AXChildren") or [])
        want = option.lower().strip()
        names = []
        for it in menu_items:
            title = _s(_attr(it, "AXTitle"))
            names.append(title)
            if title.lower() == want or (want and want in title.lower()):
                self._press(it)
                return f"Selected {json.dumps(title)} in {short_label(el)}."
        self._post_key(KEYCODES["escape"], [])
        raise ActionError(f"No option {json.dumps(option)}. Options: " + ", ".join(json.dumps(n) for n in names if n))

    def _post_key(self, code: int, mods: list[str], down_up: bool = True) -> None:
        import Quartz as Q
        flags = 0
        for m in mods:
            flags |= {"command": Q.kCGEventFlagMaskCommand, "shift": Q.kCGEventFlagMaskShift,
                      "option": Q.kCGEventFlagMaskAlternate, "control": Q.kCGEventFlagMaskControl,
                      "fn": Q.kCGEventFlagMaskSecondaryFn}[m]
        for down in (True, False):
            ev = Q.CGEventCreateKeyboardEvent(None, code, down)
            Q.CGEventSetFlags(ev, flags)
            Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, SYNTHETIC_TAG)
            Q.CGEventPostToPid(self.pid, ev)
            time.sleep(0.01)

    def _type_text(self, text: str) -> None:
        import Quartz as Q
        if CONTROL_CHARS.search(text):  # never inject Return / Tab / controls as keystrokes
            raise ActionError("Refusing to type control characters as keystrokes.")
        for ch in text:
            for down in (True, False):
                ev = Q.CGEventCreateKeyboardEvent(None, 0, down)
                Q.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
                Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, SYNTHETIC_TAG)
                Q.CGEventPostToPid(self.pid, ev)
            time.sleep(0.004)

    def _scroll(self, direction: str) -> None:
        import Quartz as Q
        amount = {"up": 6, "down": -6}.get(direction, -6)
        ev = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitLine, 1, amount)
        Q.CGEventPostToPid(self.pid, ev)

    # ------------------------------------------------------------ screenshots, resume

    def screenshot(self, path) -> str | None:
        if self.pid is None:
            return None
        try:
            import Quartz as Q
            info = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly, Q.kCGNullWindowID) or []
            wid = next((w["kCGWindowNumber"] for w in info
                        if int(w.get("kCGWindowOwnerPID", -1)) == self.pid and int(w.get("kCGWindowLayer", 1)) == 0),
                       None)
            if wid is None:
                return None
            p = Path(path).with_suffix(".jpg")
            p.parent.mkdir(parents=True, exist_ok=True)
            r = subprocess.run(["screencapture", "-x", "-o", "-t", "jpg", "-l", str(wid), str(p)],
                               capture_output=True, timeout=15)
            return str(p) if r.returncode == 0 and p.exists() else None
        except Exception as e:  # noqa: BLE001
            log.info("desktop screenshot failed: %s", e)
            return None

    def descriptor_for(self, el: dict | None) -> dict | None:
        if not el:
            return None
        return {k: el.get(k) for k in ("ax_role", "role", "name", "description") if el.get(k)} | {
            "nth": [e for e in self._elements.values()
                    if e.get("ax_role") == el.get("ax_role") and e.get("name") == el.get("name")].index(el)
            if el in self._elements.values() else 0}

    def find(self, descriptor: dict | None) -> dict | None:
        if not descriptor:
            return None
        _, elements = self.observe()
        cands = [e for e in elements.values() if all(e.get(k) == descriptor.get(k)
                                                     for k in ("ax_role", "name") if descriptor.get(k))]
        n = descriptor.get("nth") or 0
        return cands[n] if n < len(cands) else (cands[0] if cands else None)

    def resume_state(self) -> dict:
        return {"executor": "desktop", "app": self.app_name}

    def restore(self, state: dict) -> str:
        app = self.declared_app or (state or {}).get("app")
        if not app:
            return "Nothing to re-open."
        return self._attach(app, launch=True)


# ---------------------------------------------------------------- overlay cursor

class Overlay:
    """A transparent, click-through window that draws the virtual cursor over the target app."""

    _warned = False

    @classmethod
    def create(cls) -> "Overlay | None":
        from AppKit import NSApplication
        from Foundation import NSThread
        main = bool(NSThread.isMainThread())
        app = NSApplication.sharedApplication() if main else _shared_app_if_running()
        if not main and (app is None or not app.isRunning()):
            if not cls._warned:
                log.info("virtual cursor overlay skipped: AppKit needs the main thread / a running NSApplication")
                cls._warned = True
            return None
        return cls(main)

    def __init__(self, on_main: bool):
        self.on_main = on_main
        self.pos = None
        self._win = None
        self._view = None
        self._call(self._build)

    def _call(self, fn, *args):
        from Foundation import NSThread
        if NSThread.isMainThread():
            fn(*args)
            return
        done = threading.Event()

        def run():
            try:
                fn(*args)
            finally:
                done.set()
        from PyObjCTools import AppHelper
        AppHelper.callAfter(run)
        done.wait(1.0)

    def _build(self):
        import AppKit as AK
        from .desktop_overlay import CursorView
        rect = AK.NSMakeRect(0, 0, 340, 70)
        win = AK.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, AK.NSWindowStyleMaskBorderless, AK.NSBackingStoreBuffered, False)
        win.setOpaque_(False)
        win.setBackgroundColor_(AK.NSColor.clearColor())
        win.setIgnoresMouseEvents_(True)
        win.setHasShadow_(False)
        win.setLevel_(AK.NSScreenSaverWindowLevel)
        win.setCollectionBehavior_(AK.NSWindowCollectionBehaviorCanJoinAllSpaces
                                   | AK.NSWindowCollectionBehaviorStationary
                                   | AK.NSWindowCollectionBehaviorIgnoresCycle)
        view = CursorView.alloc().initWithFrame_(rect)
        win.setContentView_(view)
        self._win, self._view = win, view

    def _move(self, x: float, y: float, label: str | None):
        import AppKit as AK
        screen_h = AK.NSScreen.screens()[0].frame().size.height
        # AX coordinates are top-left based; AppKit's are bottom-left. The tip sits at (8, 62) in the view.
        self._win.setFrameOrigin_(AK.NSMakePoint(x - 8, screen_h - y - 62))
        if label is not None:
            self._view.setLabel_(label)
        self._win.orderFrontRegardless()

    def glide(self, x: float, y: float, label: str | None = None, ms: int = 420) -> None:
        if self._win is None:
            return
        start = self.pos or (x - 120, y - 80)
        frames = max(1, int(ms / 16))
        for i in range(1, frames + 1):
            t = i / frames
            k = 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2
            px, py = start[0] + (x - start[0]) * k, start[1] + (y - start[1]) * k
            self._call(self._move, px, py, label if i == 1 else None)
            if not self.on_main:
                time.sleep(0.016)
            else:
                _spin(0.016)
        self.pos = (x, y)

    def hide(self):
        if self._win is not None:
            self._call(self._win.orderOut_, None)


def _shared_app_if_running():
    try:
        import AppKit as AK
        return AK.NSApp()  # the real NSApp, or None if no NSApplication was ever created
    except Exception:  # noqa: BLE001
        return None


def _spin(seconds: float) -> None:
    from Foundation import NSDate, NSRunLoop
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))
