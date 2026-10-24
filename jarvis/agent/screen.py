"""Take Over: Jarvis operates your whole Mac — the real pointer and keyboard, in any app — while you watch.

    ScreenExecutor(task_id, only_app=None, allow_keyboard=True, decide=None)

How it differs from the desktop executor (one declared app, in the background, through AX actions):
- observe(): the frontmost app and its focused window (numbered AX elements with their on-screen
  centre), the app's menu bar (and the items of an open menu), the other running apps. Chrome /
  Electron apps get AXManualAccessibility / AXEnhancedUserInterface so their web content shows up.
- act(): click = glide the *real* cursor to the element's centre (~250 ms of mouse-moved events) and
  click with real mouse events; type = click to focus, then real key events with the text attached
  (never into a password field); press = a key + modifiers; scroll; open_app / switch_app; wait.
  Every event Jarvis posts carries SYNTHETIC_TAG in kCGEventSourceUserData.
- Focus guard: before each mouse/keyboard action the front app + window is compared with what the
  model observed (and, for clicks, which app owns the spot under the cursor). Anything different →
  FocusChanged: nothing is done and the runner looks again. Jarvis never types into a window that
  appeared meanwhile.
- Human override: a listen-only CGEventTap on the main run loop (it never consumes events). Esc →
  stop at once ("Stopped — you pressed Esc"). Any *human* mouse movement / click / scroll / key
  (events without our tag) while Jarvis acts → pause ("You moved the mouse — Jarvis paused"), with
  Resume / Stop. Classification is a pure function (classify_event, OverrideClassifier).
- Overlay (main thread, click-through, every screen, every Space incl. full-screen): a glowing
  violet border at the screen edge, a status pill under the menu bar ("Jarvis is in control · <step>
  · press esc to stop"), the violet virtual cursor showing where it is about to click, a 3-second
  countdown before the first action. When Jarvis waits for approval the pill shows what it wants to
  do with Approve / Reject — buttons in a non-activating panel (no keyboard shortcuts: a global
  monitor can't swallow keys, so the key would also reach the app underneath).
- Screenshots of the front window per step when Screen Recording is granted; skipped otherwise.
- Payment cards (Fill with Jarvis): the model types placeholders ({{card_number}}...); act() swaps in the
  saved card's values from the Keychain only when the runner says the user approved it, reports
  "card number (•••• 4242)", masks card numbers in every later observation, and takes no more
  screenshots in that task once card data is on the page.

AppKit needs the main thread, so this only runs inside the Jarvis engine process (`jarvis backend`,
started by Jarvis.app), whose main thread runs the AppKit loop. host_ready() says whether it can.
"""
from __future__ import annotations

import logging
import math
import os
import re
import subprocess
import threading
import time

from .desktop import (AX_SETTINGS_URL, CONTROL_CHARS, INTERACTIVE, KEYCODES, DesktopExecutor, Overlay, _attr, _ax, _norm_app,
                      _point_size, _s, ax_trusted, parse_key)
from .executor import (ActionError, ExecutorError, FocusChanged, HumanOverride, StopRequested, format_element,
                       short_label)

log = logging.getLogger("jarvis.agent.screen")

SYNTHETIC_TAG = 0x4A415256          # "JARV": stamped into kCGEventSourceUserData of every event Jarvis posts
ESC_KEYCODE = 53

# CGEventType values (CGEventTypes.h)
LEFT_DOWN, LEFT_UP, RIGHT_DOWN, RIGHT_UP, MOUSE_MOVED, LEFT_DRAGGED, RIGHT_DRAGGED = 1, 2, 3, 4, 5, 6, 7
KEY_DOWN, KEY_UP, FLAGS_CHANGED, SCROLL_WHEEL = 10, 11, 12, 22
OTHER_DOWN, OTHER_UP, OTHER_DRAGGED = 25, 26, 27
TAP_DISABLED_TIMEOUT, TAP_DISABLED_USER = 0xFFFFFFFE, 0xFFFFFFFF
MOVE_TYPES = {MOUSE_MOVED, LEFT_DRAGGED, RIGHT_DRAGGED, OTHER_DRAGGED}
CLICK_TYPES = {LEFT_DOWN, RIGHT_DOWN, OTHER_DOWN}
HUMAN_TYPES = MOVE_TYPES | CLICK_TYPES | {KEY_DOWN, FLAGS_CHANGED, SCROLL_WHEEL}
WATCHED_TYPES = sorted(HUMAN_TYPES)
# modifier class bits (shift, control, option, command)
MOD_MASK = 0x20000 | 0x40000 | 0x80000 | 0x100000

MAX_ELEMENTS = 80
MAX_NODES = 3000
WALK_BUDGET_S = 2.5
CHROMIUM_BUNDLES = ("com.google.chrome", "org.chromium.", "com.microsoft.edgemac", "com.brave.browser",
                    "com.vivaldi.", "com.operasoftware.", "company.thebrowser.", "com.github.electron",
                    "com.tinyspeck.slackmacgap", "com.microsoft.vscode", "com.hnc.discord", "notion.id",
                    "com.figma.desktop", "com.spotify.client", "md.obsidian")
APP_NAME_RE = re.compile(r"^[\w][\w .&+'()-]{0,59}$")
PAUSE_WHAT = {"mouse": "You moved the mouse — Jarvis paused", "click": "You clicked — Jarvis paused",
              "scroll": "You scrolled — Jarvis paused", "key": "You pressed a key — Jarvis paused"}


# ================================================================ pure logic (unit-tested)

def classify_event(etype: int, keycode: int = 0, flags: int = 0, user_data: int = 0,
                   tag: int = SYNTHETIC_TAG) -> str:
    """What one input event is: "synthetic" (posted by Jarvis), "esc" (the human pressed Esc with no
    modifiers), "human" (the person used the mouse / keyboard) or "ignore" (key-ups, mouse-ups...)."""
    if user_data == tag:
        return "synthetic"
    if etype == KEY_DOWN and keycode == ESC_KEYCODE and not (flags & MOD_MASK):
        return "esc"
    if etype in HUMAN_TYPES:
        return "human"
    return "ignore"


class OverrideClassifier:
    """Turns the event stream into decisions, depending on what Jarvis is doing.

    mode: "countdown" (taking over in 3…: only Esc counts), "active" (Jarvis is acting: human input
    pauses), "grace" (just resumed / approved: only Esc), "parked" (waiting for the user: only Esc),
    "off" (nothing). Small jitter (< MOVE_THRESHOLD px within MOVE_WINDOW s) is not a human taking
    over, and an untagged event right where / when Jarvis just posted one is its own echo.
    feed(...) -> None | ("esc", None) | ("pause", "mouse" | "click" | "scroll" | "key")
    """
    MOVE_THRESHOLD = 6.0
    MOVE_WINDOW = 0.6
    ECHO_S = 0.25
    ECHO_PX = 3.0

    def __init__(self, tag: int = SYNTHETIC_TAG):
        self.tag = tag
        self.mode = "countdown"
        self._moved = 0.0
        self._move_t = 0.0
        self._last_xy: tuple[float, float] | None = None
        self._syn_t = -1e9
        self._syn_xy: tuple[float, float] | None = None
        self._syn_key: int | None = None
        self._lock = threading.Lock()

    def note_synthetic(self, x: float | None = None, y: float | None = None, keycode: int | None = None,
                       t: float | None = None) -> None:
        with self._lock:
            self._syn_t = time.monotonic() if t is None else t
            if x is not None and y is not None:
                self._syn_xy = (float(x), float(y))
            self._syn_key = keycode

    def _echo(self, etype: int, keycode: int, t: float, x, y) -> bool:
        if t - self._syn_t > self.ECHO_S:
            return False
        if etype in (KEY_DOWN, FLAGS_CHANGED):
            return self._syn_key is not None and keycode == self._syn_key
        if x is None or y is None or self._syn_xy is None:
            return False
        return math.hypot(x - self._syn_xy[0], y - self._syn_xy[1]) <= self.ECHO_PX

    def feed(self, etype: int, keycode: int = 0, flags: int = 0, user_data: int = 0, dx: float = 0.0,
             dy: float = 0.0, t: float | None = None, x: float | None = None, y: float | None = None):
        t = time.monotonic() if t is None else t
        with self._lock:
            if self.mode == "off":
                return None
            kind = classify_event(etype, keycode, flags, user_data, self.tag)
            if kind in ("synthetic", "ignore"):
                return None
            if self._echo(etype, keycode, t, x, y):
                return None
            if kind == "esc":
                return ("esc", None)
            if self.mode != "active":
                return None
            if etype in MOVE_TYPES:
                dist = math.hypot(dx, dy)
                if not dist and x is not None and y is not None and self._last_xy is not None:
                    dist = math.hypot(x - self._last_xy[0], y - self._last_xy[1])
                if x is not None and y is not None:
                    self._last_xy = (x, y)
                if t - self._move_t > self.MOVE_WINDOW:
                    self._moved = 0.0
                self._move_t = t
                self._moved += dist
                return ("pause", "mouse") if self._moved >= self.MOVE_THRESHOLD else None
            if etype in CLICK_TYPES:
                return ("pause", "click")
            if etype == SCROLL_WHEEL:
                return ("pause", "scroll")
            return ("pause", "key")

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self.mode = mode
            self._moved = 0.0


class TakeoverControl:
    """Shared state between the event tap (main thread), the overlay, the task worker and the API."""

    def __init__(self):
        self._lock = threading.Lock()
        self.classifier = OverrideClassifier()
        self.stop_reason: str | None = None
        self.pause_reason: str | None = None
        self.step = ""
        self.on_stop = None          # (reason) -> None   the runner: mark cancelled, wake the worker
        self.on_change = None        # () -> None         the overlay: redraw

    @property
    def mode(self) -> str:
        return self.classifier.mode

    def set_mode(self, mode: str) -> None:
        self.classifier.set_mode(mode)
        self._changed()

    def stop(self, reason: str = "Stopped by you.", notify: bool = True) -> bool:
        """Stop for good (idempotent). Returns True the first time."""
        with self._lock:
            if self.stop_reason:
                return False
            self.stop_reason = reason
        self.classifier.set_mode("off")
        self._changed()
        if notify and self.on_stop is not None:
            try:
                self.on_stop(reason)
            except Exception:  # noqa: BLE001
                log.exception("takeover on_stop failed")
        return True

    def request_pause(self, reason: str) -> bool:
        with self._lock:
            if self.stop_reason or self.pause_reason or self.classifier.mode not in ("active", "grace", "countdown"):
                return False
            self.pause_reason = reason
        self._changed()
        return True

    def clear_pause(self) -> None:
        with self._lock:
            self.pause_reason = None
        self._changed()

    def checkpoint(self) -> None:
        """Called before every event Jarvis posts: stop or pause wins over the action."""
        if self.stop_reason:
            raise StopRequested(self.stop_reason)
        if self.pause_reason:
            raise HumanOverride(self.pause_reason)

    def handle_event(self, etype, keycode=0, flags=0, user_data=0, dx=0.0, dy=0.0, t=None, x=None, y=None):
        verdict = self.classifier.feed(etype, keycode, flags, user_data, dx, dy, t, x, y)
        if verdict is None:
            return None
        if verdict[0] == "esc":
            self.stop("Stopped — you pressed Esc")
        else:
            self.request_pause(PAUSE_WHAT.get(verdict[1], PAUSE_WHAT["mouse"]))
        return verdict

    def _changed(self) -> None:
        cb = self.on_change
        if cb is not None:
            try:
                cb()
            except Exception:  # noqa: BLE001
                pass


def focus_problem(observed: dict | None, current: dict | None) -> str | None:
    """Why the front app/window is no longer the one the model looked at (None = same)."""
    if not observed or not observed.get("pid"):
        return "Jarvis hasn't looked at the screen yet"
    if not current or not current.get("pid"):
        return "Jarvis can't tell which app is in front"
    if current["pid"] != observed["pid"]:
        return (f"{current.get('app') or 'Another app'} came to the front (Jarvis was working in "
                f"{observed.get('app') or 'another app'})")
    ow, cw = observed.get("window_id"), current.get("window_id")
    if ow and cw and ow != cw:
        return f"a different {current.get('app') or ''} window is in front now (“{current.get('window_title') or ''}”)"
    if (not ow or not cw) and (observed.get("window_title") or "") != (current.get("window_title") or ""):
        return f"the front window changed to “{current.get('window_title') or ''}”"
    return None


def is_secure(el: dict | None) -> bool:
    if not el:
        return False
    return bool(el.get("secure")) or "AXSecureTextField" in (el.get("ax_role"), el.get("subrole"), el.get("tag"))


def secure_field_question(action: dict, el: dict | None) -> str | None:
    """Take Over never types into password fields: the type action becomes a question to the user."""
    if (action or {}).get("type") != "type" or not is_secure(el):
        return None
    name = (el.get("name") or "password").strip()[:60]
    return (f"Jarvis doesn't type passwords. Please type it yourself into “{name}”, then reply here "
            "(for example “done”) and Jarvis will carry on.")


def safe_app_name(name: str | None) -> str:
    n = " ".join(str(name or "").split()).removesuffix(".app")
    if not n or not APP_NAME_RE.match(n) or n.startswith("-"):
        raise ActionError(f"{name!r} doesn't look like an app name. Use the name shown in OTHER RUNNING APPS, "
                          "e.g. \"Safari\".")
    return n


def format_screen_element(el: dict) -> str:
    line = format_element(el)
    c = el.get("center")
    return f"{line} @({c[0]},{c[1]})" if c else line


def same_app_name(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and _norm_app(a) == _norm_app(b)


# ================================================================ macOS plumbing

def _quartz():
    import Quartz as Q
    return Q


def _on_main(fn, wait: bool = True, timeout: float = 2.0):
    """Run fn on the AppKit main thread (directly if we're on it)."""
    from Foundation import NSThread
    if NSThread.isMainThread():
        return fn()
    box: dict = {}
    done = threading.Event()

    def run():
        try:
            box["v"] = fn()
        except Exception as e:  # noqa: BLE001
            box["e"] = e
        finally:
            done.set()
    from PyObjCTools import AppHelper
    AppHelper.callAfter(run)
    if not wait:
        return None
    if not done.wait(timeout):
        raise ExecutorError("The Jarvis engine's main thread didn't answer (is the AppKit loop running?)")
    if "e" in box:
        raise box["e"]
    return box.get("v")


def host_ready() -> tuple[bool, str]:
    """Take Over needs this process's AppKit loop (the Jarvis engine started by Jarvis.app or `jarvis backend`)."""
    try:
        import AppKit
        app = AppKit.NSApp()
        if app is not None and app.isRunning():
            return True, ""
    except Exception:  # noqa: BLE001
        pass
    return False, ("Take Over runs inside the Jarvis engine (it needs its on-screen overlay and Esc monitor). "
                   "Open Jarvis.app — or run `jarvis backend` — and start it from there or with `jarvis takeover`.")


def screen_recording_granted() -> bool:
    try:
        return bool(_quartz().CGPreflightScreenCaptureAccess())
    except Exception:  # noqa: BLE001
        return False


def _app_info(pid: int) -> dict:
    try:
        from AppKit import NSRunningApplication
        a = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if a is None:
            return {"pid": pid}
        return {"pid": pid, "app": _s(a.localizedName()), "bundle_id": _s(a.bundleIdentifier()),
                "path": _s(a.bundleURL().path() if a.bundleURL() is not None else "")}
    except Exception:  # noqa: BLE001
        return {"pid": pid}


def frontmost_pid() -> int | None:
    AS = _ax()
    try:
        app = _attr(AS.AXUIElementCreateSystemWide(), "AXFocusedApplication")
        if app is not None:
            err, pid = AS.AXUIElementGetPid(app, None)
            if err == 0 and pid:
                return int(pid)
    except Exception:  # noqa: BLE001
        pass
    try:
        from AppKit import NSWorkspace
        a = NSWorkspace.sharedWorkspace().frontmostApplication()
        return int(a.processIdentifier()) if a is not None else None
    except Exception:  # noqa: BLE001
        return None


def front_window_id(pid: int) -> int | None:
    """The frontmost normal (layer 0) on-screen window of pid, from the window server's z-order."""
    try:
        Q = _quartz()
        info = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements,
                                            Q.kCGNullWindowID) or []
        for w in info:
            if int(w.get("kCGWindowOwnerPID", -1)) != pid or int(w.get("kCGWindowLayer", 1)) != 0:
                continue
            b = w.get("kCGWindowBounds") or {}
            if float(b.get("Width", 0)) < 2 or float(b.get("Height", 0)) < 2 or float(w.get("kCGWindowAlpha", 1)) == 0:
                continue
            return int(w["kCGWindowNumber"])
    except Exception:  # noqa: BLE001
        pass
    return None


def current_focus() -> dict:
    """{pid, app, bundle_id, window_id, window_title} of the app / window in front right now."""
    pid = frontmost_pid()
    if not pid:
        return {}
    out = _app_info(pid)
    try:
        AS = _ax()
        app_el = AS.AXUIElementCreateApplication(pid)
        win = _attr(app_el, "AXFocusedWindow") or _attr(app_el, "AXMainWindow")
        out["window_title"] = _s(_attr(win, "AXTitle"), 120) if win is not None else ""
    except Exception:  # noqa: BLE001
        out["window_title"] = ""
    out["window_id"] = front_window_id(pid)
    return out


def owner_at(x: float, y: float) -> int | None:
    """Which process owns what is under (x, y): AX hit-test, falling back to the window list
    (skipping this process's own click-through overlay windows)."""
    me = os.getpid()
    AS = _ax()
    try:
        err, el = AS.AXUIElementCopyElementAtPosition(AS.AXUIElementCreateSystemWide(), float(x), float(y), None)
        if err == 0 and el is not None:
            err, pid = AS.AXUIElementGetPid(el, None)
            if err == 0 and pid and int(pid) != me:
                return int(pid)
    except Exception:  # noqa: BLE001
        pass
    try:
        Q = _quartz()
        info = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly, Q.kCGNullWindowID) or []
        for w in info:
            if int(w.get("kCGWindowOwnerPID", -1)) == me or float(w.get("kCGWindowAlpha", 1)) == 0:
                continue
            b = w.get("kCGWindowBounds") or {}
            bx, by, bw, bh = (float(b.get(k, 0)) for k in ("X", "Y", "Width", "Height"))
            if bx <= x < bx + bw and by <= y < by + bh:
                return int(w.get("kCGWindowOwnerPID", -1))
    except Exception:  # noqa: BLE001
        pass
    return None


def display_bounds() -> list[tuple[float, float, float, float]]:
    try:
        Q = _quartz()
        err, ids, n = Q.CGGetActiveDisplayList(16, None, None)
        out = []
        for d in list(ids or [])[: int(n or 0)]:
            r = Q.CGDisplayBounds(d)
            out.append((float(r.origin.x), float(r.origin.y), float(r.size.width), float(r.size.height)))
        return out or [(0.0, 0.0, 1e5, 1e5)]
    except Exception:  # noqa: BLE001
        return [(0.0, 0.0, 1e5, 1e5)]


def _on_some_screen(x: float, y: float, screens) -> bool:
    return any(sx <= x < sx + sw and sy <= y < sy + sh for sx, sy, sw, sh in screens)


def running_apps() -> list[dict]:
    """Regular (Dock) apps: [{pid, app, bundle_id}]."""
    try:
        from AppKit import NSWorkspace
        out = []
        for a in NSWorkspace.sharedWorkspace().runningApplications():
            if int(a.activationPolicy()) != 0:
                continue
            out.append({"pid": int(a.processIdentifier()), "app": _s(a.localizedName()),
                        "bundle_id": _s(a.bundleIdentifier())})
        return out
    except Exception:  # noqa: BLE001
        return []


# ================================================================ real input

class RealInput:
    """Posts real mouse / keyboard events (HID level), each stamped with SYNTHETIC_TAG."""

    def __init__(self, tag: int = SYNTHETIC_TAG, on_post=None):
        Q = _quartz()
        self.Q = Q
        self.tag = tag
        self.on_post = on_post
        self.src = Q.CGEventSourceCreate(Q.kCGEventSourceStatePrivate)   # the user's held keys don't leak in
        try:
            Q.CGEventSourceSetUserData(self.src, tag)
            Q.CGEventSourceSetLocalEventsSuppressionInterval(self.src, 0.0)  # never lock out the user's real input
        except Exception:  # noqa: BLE001
            pass

    def location(self) -> tuple[float, float]:
        p = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return float(p.x), float(p.y)

    def _post(self, ev, x=None, y=None, keycode=None) -> None:
        Q = self.Q
        Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, self.tag)
        if self.on_post is not None:
            self.on_post(x, y, keycode)       # noted before posting, so the tap already knows it
        Q.CGEventPost(Q.kCGHIDEventTap, ev)

    def move(self, x: float, y: float) -> None:
        Q = self.Q
        ev = Q.CGEventCreateMouseEvent(self.src, Q.kCGEventMouseMoved, Q.CGPointMake(x, y), Q.kCGMouseButtonLeft)
        self._post(ev, x, y)

    def click(self, x: float, y: float) -> None:
        Q = self.Q
        p = Q.CGPointMake(x, y)
        down = Q.CGEventCreateMouseEvent(self.src, Q.kCGEventLeftMouseDown, p, Q.kCGMouseButtonLeft)
        up = Q.CGEventCreateMouseEvent(self.src, Q.kCGEventLeftMouseUp, p, Q.kCGMouseButtonLeft)
        for ev in (down, up):
            Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, 1)
        self._post(down, x, y)
        time.sleep(0.06)
        self._post(up, x, y)          # always paired: a button is never left held down

    def key(self, code: int, mods: list[str]) -> None:
        Q = self.Q
        flags = 0
        for m in mods:
            flags |= {"command": Q.kCGEventFlagMaskCommand, "shift": Q.kCGEventFlagMaskShift,
                      "option": Q.kCGEventFlagMaskAlternate, "control": Q.kCGEventFlagMaskControl,
                      "fn": Q.kCGEventFlagMaskSecondaryFn}[m]
        for down in (True, False):
            ev = Q.CGEventCreateKeyboardEvent(self.src, code, down)
            Q.CGEventSetFlags(ev, flags)
            self._post(ev, keycode=code)
            time.sleep(0.012)

    def char(self, ch: str) -> None:
        Q = self.Q
        if CONTROL_CHARS.search(ch):
            raise ActionError("Refusing to type control characters as keystrokes.")
        for down in (True, False):
            ev = Q.CGEventCreateKeyboardEvent(self.src, 0, down)
            Q.CGEventSetFlags(ev, 0)
            Q.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
            self._post(ev, keycode=0)

    def scroll(self, lines: int) -> None:
        Q = self.Q
        ev = Q.CGEventCreateScrollWheelEvent(self.src, Q.kCGScrollEventUnitLine, 1, int(lines))
        x, y = self.location()
        self._post(ev, x, y)


# ================================================================ the Esc / human-input monitor

class OverrideMonitor:
    """A listen-only CGEventTap on the main run loop feeding TakeoverControl.handle_event."""

    def __init__(self, control: TakeoverControl):
        self.control = control
        self.tap = None
        self.source = None
        self._cb = None

    def start(self) -> str | None:
        try:
            return _on_main(self._install)
        except Exception as e:  # noqa: BLE001
            return str(e)

    def _install(self) -> str | None:
        Q = _quartz()
        import CoreFoundation as CF
        mask = 0
        for t in WATCHED_TYPES:
            mask |= 1 << t
        self._cb = self._callback            # keep a reference for as long as the tap lives
        tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly,
                                 mask, self._cb, None)
        if tap is None:
            return "macOS refused the input monitor (Accessibility / Input Monitoring for Jarvis?)"
        src = CF.CFMachPortCreateRunLoopSource(None, tap, 0)
        CF.CFRunLoopAddSource(CF.CFRunLoopGetMain(), src, CF.kCFRunLoopCommonModes)
        Q.CGEventTapEnable(tap, True)
        self.tap, self.source = tap, src
        return None

    def _callback(self, proxy, etype, event, refcon):
        try:
            Q = _quartz()
            if etype in (TAP_DISABLED_TIMEOUT, TAP_DISABLED_USER):
                if self.tap is not None:
                    Q.CGEventTapEnable(self.tap, True)
                return event
            ud = int(Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData))
            kc = int(Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode)) if etype in (
                KEY_DOWN, KEY_UP, FLAGS_CHANGED) else 0
            flags = int(Q.CGEventGetFlags(event))
            dx = dy = 0.0
            if etype in MOVE_TYPES:
                dx = float(Q.CGEventGetIntegerValueField(event, Q.kCGMouseEventDeltaX))
                dy = float(Q.CGEventGetIntegerValueField(event, Q.kCGMouseEventDeltaY))
            loc = Q.CGEventGetLocation(event)
            self.control.handle_event(int(etype), kc, flags, ud, dx, dy, time.monotonic(), float(loc.x), float(loc.y))
        except Exception:  # noqa: BLE001 — never raise into the event system
            pass
        return event

    def stop(self) -> None:
        if self.tap is None:
            return
        tap, src = self.tap, self.source
        self.tap = self.source = None

        def remove():
            import CoreFoundation as CF
            Q = _quartz()
            try:
                Q.CGEventTapEnable(tap, False)
                CF.CFRunLoopRemoveSource(CF.CFRunLoopGetMain(), src, CF.kCFRunLoopCommonModes)
                CF.CFMachPortInvalidate(tap)
            except Exception:  # noqa: BLE001
                pass
        try:
            _on_main(remove, wait=False)
        except Exception:  # noqa: BLE001
            pass


# ================================================================ the overlay

class TakeoverOverlay:
    """Glowing border on every screen + the status pill. All AppKit work happens on the main thread."""

    PILL_LEVEL_OFFSET = 2

    def __init__(self, on_button=None):
        self.on_button = on_button        # (name) -> None; called on the main thread
        self._borders: list = []
        self._pill = None
        self._pill_view = None
        self._subviews: list = []
        self._targets: list = []
        self._timer = None
        self._phase = 0.0
        self._shown = False

    # -------------------------------------------------- building
    def show(self) -> None:
        _on_main(self._build)

    def _build(self) -> None:
        import AppKit as AK
        from .screen_overlay import GlowBorderView, PillView
        behaviour = (AK.NSWindowCollectionBehaviorCanJoinAllSpaces | AK.NSWindowCollectionBehaviorFullScreenAuxiliary
                     | AK.NSWindowCollectionBehaviorStationary | AK.NSWindowCollectionBehaviorIgnoresCycle)
        for screen in AK.NSScreen.screens():
            f = screen.frame()
            win = AK.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                f, AK.NSWindowStyleMaskBorderless, AK.NSBackingStoreBuffered, False)
            win.setOpaque_(False)
            win.setBackgroundColor_(AK.NSColor.clearColor())
            win.setIgnoresMouseEvents_(True)
            win.setHasShadow_(False)
            win.setReleasedWhenClosed_(False)
            win.setLevel_(AK.NSScreenSaverWindowLevel)
            win.setCollectionBehavior_(behaviour)
            view = GlowBorderView.alloc().initWithFrame_(AK.NSMakeRect(0, 0, f.size.width, f.size.height))
            win.setContentView_(view)
            win.orderFrontRegardless()
            self._borders.append((win, view))
        pill = AK.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            AK.NSMakeRect(0, 0, 420, 36), AK.NSWindowStyleMaskBorderless | AK.NSWindowStyleMaskNonactivatingPanel,
            AK.NSBackingStoreBuffered, False)
        pill.setOpaque_(False)
        pill.setBackgroundColor_(AK.NSColor.clearColor())
        pill.setHasShadow_(True)
        pill.setReleasedWhenClosed_(False)
        pill.setFloatingPanel_(True)
        pill.setBecomesKeyOnlyIfNeeded_(True)
        pill.setHidesOnDeactivate_(False)
        pill.setIgnoresMouseEvents_(True)
        pill.setLevel_(AK.NSScreenSaverWindowLevel + self.PILL_LEVEL_OFFSET)
        pill.setCollectionBehavior_(behaviour)
        pill.setAppearance_(AK.NSAppearance.appearanceNamed_(AK.NSAppearanceNameDarkAqua))
        view = PillView.alloc().initWithFrame_(AK.NSMakeRect(0, 0, 420, 36))
        pill.setContentView_(view)
        self._pill, self._pill_view = pill, view
        self._shown = True
        self._timer = AK.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(1 / 20, True, self._tick)
        AK.NSRunLoop.mainRunLoop().addTimer_forMode_(self._timer, AK.NSRunLoopCommonModes)

    def _tick(self, _timer) -> None:
        self._phase += 0.12
        a = 0.78 + 0.22 * math.sin(self._phase)
        for win, _ in self._borders:
            win.setAlphaValue_(a)

    # -------------------------------------------------- updating
    def update(self, text: str, detail: str | None = None, buttons=(), color: str = "violet") -> None:
        """Async: set the pill (text, optional second line, [(label, name, prominent)]) and border colour."""
        try:
            _on_main(lambda: self._update(text, detail, tuple(buttons), color), wait=False)
        except Exception:  # noqa: BLE001
            pass

    def _update(self, text, detail, buttons, color) -> None:
        if not self._shown or self._pill is None:
            return
        import AppKit as AK
        from .screen_overlay import AMBER, VIOLET, ButtonTarget, FirstMouseButton
        c = AMBER if color == "amber" else VIOLET
        for _, v in self._borders:
            v.setColor_(c)
        self._pill_view.setColor_(c)
        for v in self._subviews:
            v.removeFromSuperview()
        self._subviews, self._targets = [], []
        font = AK.NSFont.systemFontOfSize_weight_(13, AK.NSFontWeightSemibold)
        small = AK.NSFont.systemFontOfSize_weight_(12, AK.NSFontWeightRegular)

        def label(s, f, color_):
            t = AK.NSTextField.labelWithString_(s)
            t.setFont_(f)
            t.setTextColor_(color_)
            t.setLineBreakMode_(AK.NSLineBreakByTruncatingTail)
            t.sizeToFit()
            return t

        title = label(text[:140], font, AK.NSColor.colorWithCalibratedWhite_alpha_(0.97, 1))
        sub = label(detail[:160], small, AK.NSColor.colorWithCalibratedWhite_alpha_(0.72, 1)) if detail else None
        btns = []
        for lab, name, prominent in buttons:
            t = ButtonTarget.alloc().init()
            t.name, t.cb = name, self._clicked
            b = FirstMouseButton.buttonWithTitle_target_action_(lab, t, "fire:")
            b.setBezelStyle_(AK.NSBezelStyleRounded)
            b.setKeyEquivalent_("")          # never a keyboard shortcut (the key would also reach the app)
            if prominent:
                b.setBezelColor_(AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(*c, 1.0))
            b.sizeToFit()
            btns.append(b)
            self._targets.append(t)
        tw = title.frame().size.width
        sw = sub.frame().size.width if sub else 0
        bw = sum(b.frame().size.width for b in btns) + 8 * max(0, len(btns) - 1)
        two_rows = bool(sub or btns)
        width = min(780.0, max(300.0, 44 + tw + 18, (44 + sw + 18 + bw + 14) if two_rows else 0))
        height = 72.0 if two_rows else 36.0
        title.setFrame_(AK.NSMakeRect(34, height - 27, width - 34 - 16, 20))
        self._pill_view.addSubview_(title)
        self._subviews.append(title)
        if sub:
            sub.setFrame_(AK.NSMakeRect(34, 12, max(40.0, width - 34 - 16 - bw - 14), 18))
            self._pill_view.addSubview_(sub)
            self._subviews.append(sub)
        x = width - 14
        for b in reversed(btns):
            f = b.frame()
            x -= f.size.width
            b.setFrameOrigin_(AK.NSMakePoint(x, 7))
            x -= 8
            self._pill_view.addSubview_(b)
            self._subviews.append(b)
        screen = AK.NSScreen.screens()[0]
        sf, vf = screen.frame(), screen.visibleFrame()
        top = min(vf.origin.y + vf.size.height, sf.origin.y + sf.size.height - 24)   # under the menu bar / notch
        frame = AK.NSMakeRect(sf.origin.x + (sf.size.width - width) / 2, top - height - 8, width, height)
        self._pill.setFrame_display_(frame, True)
        self._pill_view.setFrame_(AK.NSMakeRect(0, 0, width, height))
        self._pill_view.setNeedsDisplay_(True)
        self._pill.setIgnoresMouseEvents_(not btns)     # click-through unless it has buttons to press
        self._pill.orderFrontRegardless()

    def _clicked(self, name: str) -> None:
        if self.on_button is not None:
            self.on_button(name)

    def hide(self) -> None:
        try:
            _on_main(self._hide, wait=False)
        except Exception:  # noqa: BLE001
            pass

    def _hide(self) -> None:
        if self._timer is not None:
            self._timer.invalidate()
            self._timer = None
        for win, _ in self._borders:
            win.orderOut_(None)
        if self._pill is not None:
            self._pill.orderOut_(None)
        self._borders = []
        self._shown = False


# ================================================================ the executor

class ScreenExecutor(DesktopExecutor):
    kind = "screen"

    def __init__(self, task_id: int | None = None, only_app: str | None = None, allow_keyboard: bool = True,
                 decide=None, countdown: float = 3.0, input_=None, overlay=None, monitor=None, cursor=None):
        super().__init__(task_id=task_id, app=None, background=False)   # Take Over is the opposite of background
        self.only_app = only_app
        self.allow_keyboard = allow_keyboard
        self.decide = decide                  # (approved: bool) -> None, from the pill's buttons
        self.countdown = countdown
        self.control = TakeoverControl()
        self.control.on_change = self._refresh
        self.input = input_
        self.overlay_ui = overlay
        self.monitor = monitor
        self.cursor = cursor
        self.observed: dict = {}
        self._web_enabled: set[int] = set()
        self._parked: dict | None = None
        self._screens = None
        self._secret_numbers: set[str] = set()      # the card typed in this task (masked in observations)
        self._card_typed = False                   # no screenshots once card data is on the page
        self._page_url = None

    # ------------------------------------------------------------ lifecycle
    def start(self, start_url: str | None = None) -> None:
        if not ax_trusted():
            raise ExecutorError(
                "Jarvis needs Accessibility permission to take over your Mac. Turn it on in System Settings → "
                f"Privacy & Security → Accessibility for Jarvis ({AX_SETTINGS_URL}), then try again.")
        ok, why = host_ready()
        if not ok:
            raise ExecutorError(why)
        try:
            AS = _ax()
            AS.AXUIElementSetMessagingTimeout(AS.AXUIElementCreateSystemWide(), 1.0)  # no app may hang us
        except Exception:  # noqa: BLE001
            pass
        if self.input is None:
            self.input = RealInput(on_post=lambda x, y, k: self.control.classifier.note_synthetic(x, y, k))
        if self.monitor is None:
            self.monitor = OverrideMonitor(self.control)
        err = self.monitor.start()
        if err:
            raise ExecutorError(f"Jarvis couldn't start watching for Esc ({err}), so it won't take over your Mac. "
                                f"Check Accessibility for Jarvis in System Settings ({AX_SETTINGS_URL}).")
        if self.overlay_ui is None:
            self.overlay_ui = TakeoverOverlay(on_button=self._button)
        try:
            self.overlay_ui.show()
        except Exception as e:  # noqa: BLE001
            self.monitor.stop()
            raise ExecutorError(f"Jarvis couldn't show its on-screen overlay ({e}), so it won't take over.") from e
        if self.cursor is None:
            try:
                self.cursor = Overlay.create()
                if self.cursor is not None and self.cursor._win is not None:
                    import AppKit as AK
                    win = self.cursor._win
                    _on_main(lambda: (win.setLevel_(AK.NSScreenSaverWindowLevel + 1), win.setCollectionBehavior_(
                        win.collectionBehavior() | AK.NSWindowCollectionBehaviorFullScreenAuxiliary)))
            except Exception as e:  # noqa: BLE001
                log.info("virtual cursor unavailable: %s", e)
                self.cursor = None
        self._count_down("Taking over in {n}…", "Let go of the mouse — press esc to cancel")
        if not self.control.stop_reason:
            self.control.set_mode("active")

    def _count_down(self, text: str, detail: str) -> None:
        self.control.set_mode("countdown")
        n = int(math.ceil(self.countdown))
        end = time.monotonic() + self.countdown
        while n > 0 and not self.control.stop_reason:
            self.overlay_ui.update(text.format(n=n), detail)
            tick_end = min(end, time.monotonic() + 1.0)
            while time.monotonic() < tick_end:
                if self.control.stop_reason:
                    return
                time.sleep(0.05)
            n -= 1

    def close(self) -> None:
        self.control.set_mode("off")
        for part in (self.monitor, self.overlay_ui):
            try:
                if part is not None:
                    (part.stop if hasattr(part, "stop") else part.hide)()
            except Exception:  # noqa: BLE001
                pass
        if self.cursor is not None:
            try:
                self.cursor.hide()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ overlay state
    def _refresh(self) -> None:
        """Called whenever the control changes (from any thread, incl. the event tap on main)."""
        ui = self.overlay_ui
        if ui is None:
            return
        c = self.control
        if c.stop_reason:
            ui.hide()
            if self.cursor is not None:
                try:
                    self.cursor.hide()
                except Exception:  # noqa: BLE001
                    pass
            return
        if c.pause_reason and c.mode != "parked":
            ui.update(c.pause_reason, "Pausing…", (), "amber")
            return
        if c.mode == "active":
            step = (c.step or "Looking at the screen").strip()
            ui.update(f"Jarvis is in control · {step[:70]} · press esc to stop")

    def set_step(self, text: str) -> None:
        self.control.step = " ".join(str(text or "").split())[:90]
        self._refresh()

    def on_park(self, pending: dict) -> None:
        self._parked = dict(self.observed)
        self.control.set_mode("parked")
        typ = pending.get("type")
        if typ == "paused":
            self.overlay_ui.update(pending.get("reason") or "Jarvis paused",
                                   "Your Mac is yours. Resume when you're ready.",
                                   (("Stop", "stop", False), ("Resume", "resume", True)), "amber")
        elif typ == "question":
            q = str(pending.get("question") or "Jarvis has a question")
            self.overlay_ui.update("Jarvis has a question — answer it in Jarvis › Tasks", q,
                                   (("Stop", "stop", False),), "amber")
        else:
            what = pending.get("summary") or "the next step"
            self.overlay_ui.update(f"Jarvis wants to: {what}", pending.get("reason") or "This needs your OK.",
                                   (("Reject", "reject", False), ("Approve", "approve", True)), "amber")

    def on_resume(self, pending: dict) -> None:
        self.control.set_mode("grace")
        self.overlay_ui.update("Continuing…")
        target = self._parked or {}
        self._reactivate(target)
        if (pending or {}).get("type") in ("paused", "question"):
            self._count_down("Resuming in {n}…", "Let go of the mouse — press esc to stop")
        else:
            end = time.monotonic() + 1.0
            while time.monotonic() < end and not self.control.stop_reason:
                time.sleep(0.05)
        self.control.clear_pause()
        if not self.control.stop_reason:
            self.control.set_mode("active")

    def _button(self, name: str) -> None:
        """A pill button (main thread): hand the decision to a worker thread, never block AppKit."""
        if self.overlay_ui is not None:
            self.overlay_ui.update("Working…")

        def run():
            try:
                if name == "stop":
                    self.control.stop("Stopped by you.")
                elif self.decide is not None:
                    self.decide(name in ("approve", "resume"))
            except Exception:  # noqa: BLE001
                log.exception("takeover button %s failed", name)
            finally:
                try:
                    from .. import db
                    db.reset_thread_connection()
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=run, name=f"jarvis-takeover-{name}", daemon=True).start()

    def _reactivate(self, target: dict) -> None:
        """Bring back the app Jarvis was working in (e.g. after you approved from the Jarvis panel)."""
        pid = target.get("pid")
        if not pid or frontmost_pid() == pid:
            return
        try:
            from AppKit import NSRunningApplication
            a = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if a is not None:
                a.activateWithOptions_(0)
        except Exception:  # noqa: BLE001
            pass
        if self._wait_front(pid, 1.0):
            return
        bundle = target.get("bundle_id")
        cmd = ["open", "-b", bundle] if bundle else (["open", "-a", target["app"]] if target.get("app") else None)
        if cmd:
            subprocess.run(cmd, capture_output=True, timeout=10)
            self._wait_front(pid, 3.0)

    def _wait_front(self, pid: int, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if frontmost_pid() == pid:
                return True
            time.sleep(0.1)
        return frontmost_pid() == pid

    # ------------------------------------------------------------ observe
    def _enable_web_ax(self, pid: int, info: dict, app_el) -> None:
        if pid in self._web_enabled:
            return
        self._web_enabled.add(pid)
        AS = _ax()
        bundle = (info.get("bundle_id") or "").lower()
        path = info.get("path") or ""
        electron = bool(path) and (os.path.isdir(os.path.join(path, "Contents/Frameworks/Electron Framework.framework"))
                                   or os.path.isdir(os.path.join(path, "Contents/Frameworks/Chromium Embedded "
                                                                       "Framework.framework")))
        chromium = electron or any(bundle.startswith(b) for b in CHROMIUM_BUNDLES)
        if not chromium:
            return
        for attr in ("AXManualAccessibility", "AXEnhancedUserInterface"):
            try:
                AS.AXUIElementSetAttributeValue(app_el, attr, True)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.4)   # Chromium builds its tree lazily

    def _walk_window(self, root, win_frame):
        found, texts = [], []
        stack = [(root, 0, False)]
        seen = 0
        deadline = time.monotonic() + WALK_BUDGET_S
        screens = self._screens or display_bounds()
        while stack and seen < MAX_NODES and time.monotonic() < deadline:
            el, depth, in_web = stack.pop()
            seen += 1
            role = _s(_attr(el, "AXRole"), 60)
            if role == "AXWebArea":
                in_web = True
            if role == "AXWebArea" and self._page_url is None:
                self._page_url = _attr(el, "AXURL")
            if role in ("AXStaticText", "AXHeading"):
                t = _s(_attr(el, "AXValue")) or _s(_attr(el, "AXTitle")) or _s(_attr(el, "AXDescription"))
                if t:
                    texts.append(self._mask(t))
            elif role in _INTERACTIVE and len(found) < MAX_ELEMENTS:
                d = self._describe_screen(el, role)
                if in_web:
                    d["web"] = True       # part of the page, not the browser's own controls
                c = d.get("center")
                if c and _on_some_screen(c[0], c[1], screens) and (win_frame is None or _inside(c, win_frame)):
                    found.append((el, d))
            if depth < 40 and role != "AXMenuBar":
                kids = _attr(el, "AXChildren") or []
                for k in reversed(list(kids)[:300]):
                    stack.append((k, depth + 1, in_web))
        return found, texts

    def _describe_screen(self, el, role: str) -> dict:
        d = self._describe(el, role)
        sr = _s(_attr(el, "AXSubrole"), 60)
        if sr:
            d["subrole"] = sr
        if role == "AXSecureTextField" or sr == "AXSecureTextField":
            d["secure"] = True
            d["role"] = "textbox"
            if d.get("value"):
                d["value"] = "••••••"
            d.setdefault("placeholder", "password")
        elif d.get("value"):
            d["value"] = self._mask(d["value"])
        if role in ("AXTextField", "AXComboBox", "AXSecureTextField"):
            ident = _s(_attr(el, "AXDOMIdentifier"), 60)
            if ident:
                d["identifier"] = ident
        f = d.get("frame")
        if f and f[2] > 0 and f[3] > 0:
            d["center"] = [round(f[0] + f[2] / 2), round(f[1] + f[3] / 2)]
        return d

    def _menus(self, app_el) -> list[tuple[object, dict]]:
        out = []
        bar = _attr(app_el, "AXMenuBar")
        if bar is None:
            return out
        for item in list(_attr(bar, "AXChildren") or [])[:20]:
            title = _s(_attr(item, "AXTitle"), 40)
            if not title or title == "Apple":
                continue
            d = {"role": "menubaritem", "ax_role": "AXMenuBarItem", "name": title, "tag": "AXMenuBarItem"}
            fr = _point_size(item)
            if fr:
                d["frame"] = [round(x) for x in fr]
                d["center"] = [round(fr[0] + fr[2] / 2), round(fr[1] + fr[3] / 2)]
            out.append((item, d))
            if _attr(item, "AXSelected"):
                for menu in list(_attr(item, "AXChildren") or [])[:1]:
                    for mi in list(_attr(menu, "AXChildren") or [])[:40]:
                        mt = _s(_attr(mi, "AXTitle"), 60)
                        if not mt:
                            continue
                        md = {"role": "menuitem", "ax_role": "AXMenuItem", "name": mt, "tag": "AXMenuItem",
                              "menu": title}
                        if _attr(mi, "AXEnabled") is False:
                            md["disabled"] = True
                        mf = _point_size(mi)
                        if mf:
                            md["frame"] = [round(x) for x in mf]
                            md["center"] = [round(mf[0] + mf[2] / 2), round(mf[1] + mf[3] / 2)]
                        out.append((mi, md))
        return out

    def _mask(self, text):
        if not text or not isinstance(text, str):
            return text
        from ..fill.card import mask_text
        return mask_text(text, tuple(self._secret_numbers))

    def page_host(self) -> str:
        """The host of the web page in the front window (from its AXWebArea's AXURL), if any."""
        from ..fill.watcher import host_of
        return host_of(self._page_url)

    def observe(self) -> tuple[str, dict[int, dict]]:
        focus = current_focus()
        self.observed = focus
        self._page_url = None
        self._screens = display_bounds()
        pid = focus.get("pid")
        others = [a["app"] for a in running_apps() if a["pid"] != pid and a["app"]][:14]
        head = [f"FRONT APP: {focus.get('app') or '(unknown)'}"]
        if self.only_app:
            head.append(f"THIS TAKEOVER MAY ONLY USE: {self.only_app}")
        if not pid:
            self._els, self._elements = {}, {}
            return "\n".join(head + ["Jarvis can't see which app is in front.", "ELEMENTS (0):", "(none)"]), {}
        self.pid = pid
        self.app_name = focus.get("app")
        AS = _ax()
        self.app_el = AS.AXUIElementCreateApplication(pid)
        self._enable_web_ax(pid, focus, self.app_el)
        win = self._window()
        win_frame = _point_size(win) if win is not None else None
        found, texts = self._walk_window(win, win_frame) if win is not None else ([], [])
        menus = self._menus(self.app_el)
        els, elements = {}, {}
        for ax, d in found + menus:
            ref = self._ref_for(ax)
            d["ref"] = ref
            els[ref] = ax
            elements[ref] = d
        self._els, self._elements = els, elements
        head.append(f"FRONT WINDOW: “{focus.get('window_title') or ''}”" if win is not None
                    else "FRONT WINDOW: (none — the app has no open window; try a menu, press cmd+n or switch_app)")
        head.append("OTHER RUNNING APPS: " + (", ".join(others) if others else "(none)"))
        text = "\n".join(dict.fromkeys(texts))[:1500]
        lines = head + ["WINDOW TEXT:", text or "(none)"]
        win_els = [e for e in elements.values() if e.get("role") not in ("menubaritem",)]
        lines.append(f"ELEMENTS ({len(win_els)}):")
        lines += [format_screen_element(e) for e in win_els] or ["(no controls found)"]
        bar = [e for e in elements.values() if e.get("role") == "menubaritem"]
        if bar:
            lines.append("MENU BAR: " + " · ".join(f"[{e['ref']}] {e['name']}" for e in bar))
        return "\n".join(lines), elements

    def focused(self) -> dict | None:
        el = self._focused_ax()
        if el is None:
            return None
        ref = self._ref_for(el)
        if ref in self._elements:
            return self._elements[ref]
        return self._describe_screen(el, _s(_attr(el, "AXRole"), 60))

    def _focused_ax(self):
        AS = _ax()
        try:
            el = _attr(AS.AXUIElementCreateSystemWide(), "AXFocusedUIElement")
            if el is None:
                return None
            err, pid = AS.AXUIElementGetPid(el, None)
            if err == 0 and self.observed.get("pid") and int(pid) != self.observed["pid"]:
                return None
            return el
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------ guards
    def _guard(self) -> None:
        self.control.checkpoint()
        cur = current_focus()
        problem = focus_problem(self.observed, cur)
        if problem:
            raise FocusChanged(f"Not done: {problem}. Jarvis looks at the screen again before acting.")
        if self.only_app and not same_app_name(cur.get("app"), self.only_app):
            raise ActionError(f"This takeover may only use {self.only_app}, but {cur.get('app')} is in front. "
                              f'Use {{"type": "switch_app", "app": "{self.only_app}"}} first.')

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.control.checkpoint()
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))

    def _point(self, el: dict | None) -> tuple[float, float]:
        if not el or not el.get("center"):
            raise ActionError(f"{short_label(el)} has no position on screen; pick another element.")
        x, y = el["center"]
        if not _on_some_screen(x, y, self._screens or display_bounds()):
            raise ActionError(f"{short_label(el)} is off screen; scroll first.")
        return float(x), float(y)

    def _glide_real(self, x: float, y: float, ms: int = 250) -> None:
        sx, sy = self.input.location()
        frames = max(1, int(ms / 16))
        for i in range(1, frames + 1):
            self.control.checkpoint()
            t = i / frames
            k = 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2
            self.input.move(sx + (x - sx) * k, sy + (y - sy) * k)
            time.sleep(0.016)

    def _click_at(self, el: dict, label: str) -> None:
        x, y = self._point(el)
        self._guard()
        if self.cursor is not None:
            try:
                self.cursor.glide(x, y, label, ms=320)
            except Exception:  # noqa: BLE001
                pass
        self._glide_real(x, y)
        self._guard()   # still the same window, right before the button goes down
        owner = owner_at(x, y)
        if owner is not None and owner != self.observed.get("pid"):
            name = _app_info(owner).get("app") or "another window"
            raise FocusChanged(f"Not clicked: {name} is covering that spot. Jarvis looks at the screen again.")
        self.control.checkpoint()
        self.input.click(x, y)

    # ------------------------------------------------------------ act
    def act(self, action: dict, element: dict | None, approved: bool = False) -> str:
        t = action.get("type")
        self.control.checkpoint()
        if t == "wait":
            s = max(0.2, min(float(action.get("seconds") or 1), 10))
            self._sleep(s)
            return f"Waited {s:g}s."
        if t in ("open_app", "switch_app"):
            return self._switch(t, str(action.get("app") or ""))
        if t in ("type", "press") and not self.allow_keyboard:
            raise ActionError("Keyboard input is turned off for this takeover. Use click on the window's buttons.")
        ref = action.get("ref")
        el = element if element is not None else (self._elements.get(ref) if ref is not None else None)
        if ref is not None and el is None:
            raise ActionError(f"There is no element [{ref}] in the front window.")
        if t == "click":
            self._click_at(el, f"Clicking “{(el.get('name') or '')[:40]}”")
            self._sleep(0.35)
            return f"Clicked {short_label(el)}."
        if t == "type":
            return self._type(action, el, approved=approved)
        if t == "press":
            code, mods = parse_key(action.get("key"))
            self._guard()
            if el is not None and ref is not None:
                try:
                    _ax().AXUIElementSetAttributeValue(self._ax_el(ref), "AXFocused", True)
                except Exception:  # noqa: BLE001
                    pass
            self._guard()
            self.input.key(code, mods)
            self._sleep(0.3)
            return f"Pressed {action.get('key')}."
        if t == "scroll":
            direction = str(action.get("direction") or "down")
            if el is not None:
                x, y = self._point(el)
            else:
                win = self._window()
                fr = _point_size(win) if win is not None else None
                if not fr:
                    raise ActionError("There is no window to scroll.")
                x, y = fr[0] + fr[2] / 2, fr[1] + fr[3] / 2
            self._guard()
            self._glide_real(x, y)
            self._guard()
            for _ in range(3):
                self.control.checkpoint()
                self.input.scroll(4 if direction == "up" else -4)
                time.sleep(0.03)
            self._sleep(0.3)
            return f"Scrolled {direction}."
        raise ActionError(f"Take Over can't do {t!r}. Use click, type, press, scroll, switch_app or open_app.")

    def _type(self, action: dict, el: dict | None, approved: bool = False) -> str:
        from ..fill import card as _card
        from ..fill.fields import element_kind
        text = str(action.get("text") or "")
        if _card.wants_cvc(text):
            raise ActionError("Jarvis never types the security code (CVC): the user types it.")
        label = None
        if _card.placeholders_in(text):
            if not approved:
                raise ActionError("Card details need the user's OK first; Jarvis asks before typing them.")
            from ..fill.fields import CARD_KINDS
            allowed = set(CARD_KINDS) | {"zip", "name", "first_name", "last_name"}
            if el is None or not el.get("web") or element_kind(el) not in allowed:
                raise ActionError("Card details only go into the page's own card fields.")
            live = self.page_host()
            if not live or live != (action.get("card_host") or ""):
                raise ActionError("The page changed since you approved entering the card, so nothing was typed. "
                                  "Jarvis will ask again.")
            saved = _card.load_card()
            if saved is None:
                raise ActionError("No payment card is saved in Jarvis (Settings › Autofill).")
            text, label = _card.substitute(text, saved)
            self._secret_numbers.add(saved.number)
            self._card_typed = True
        if element_kind(el) == "password":
            raise ActionError("That is a password field. Jarvis never types passwords — use ask_user.")
        if CONTROL_CHARS.search(text):
            raise ActionError("The text contains a line break, tab or other control character, which Jarvis won't "
                              "type. Type one line; to press Return use the press action (it asks the user first).")
        if is_secure(el):
            raise ActionError("That is a password field. Jarvis never types passwords — use ask_user.")
        if el is not None and not el.get("focused"):
            self._click_at(el, f"Typing into “{(el.get('name') or '')[:40]}”…")
            self._sleep(0.25)
        self._guard()
        fax = self._focused_ax()
        if fax is None:
            raise ActionError("No text field has the keyboard focus in the front app; click a field first (or give "
                              "type a ref).")
        fd = self._describe_screen(fax, _s(_attr(fax, "AXRole"), 60))
        if is_secure(fd) or element_kind(fd) == "password":
            raise ActionError("The focused field is a password field. Jarvis never types passwords — use ask_user.")
        current = fd.get("value") or ""
        if isinstance(current, str) and current and fd.get("ax_role") in ("AXTextField", "AXTextArea", "AXComboBox",
                                                                         "AXSearchField"):
            from ..doubletap.axutil import ax as axu
            if not axu().set_attr(fax, "AXSelectedTextRange", (0, len(current))):
                self._guard()
                self.input.key(KEYCODES["a"], ["command"])
        for i, ch in enumerate(text):
            if i % 12 == 0:
                self._guard()
            else:
                self.control.checkpoint()
            self.input.char(ch)
            time.sleep(0.012)
        self._sleep(0.2)
        where = short_label(el) if el is not None else f"the focused field “{fd.get('name') or ''}”"
        if label:
            return f"Typed {label} into {where}."
        import json
        return f"Typed {json.dumps(self._mask(text)[:120], ensure_ascii=False)} into {where}."

    def _switch(self, t: str, want: str) -> str:
        name = safe_app_name(want)
        if self.only_app and not same_app_name(name, self.only_app):
            raise ActionError(f"This takeover may only use {self.only_app}; {t} {name!r} isn't allowed.")
        target = None
        for a in running_apps():
            if same_app_name(a["app"], name) or (a["bundle_id"] and a["bundle_id"].lower() == name.lower()):
                target = a
                break
        if target is None and t == "switch_app":
            raise ActionError(f"{name} isn't running. Use open_app to open it.")
        self.control.checkpoint()
        if self.overlay_ui is not None:
            self.set_step(f"{'Switching to' if target else 'Opening'} {name}")
        if target is not None:
            self._reactivate(dict(target))
            if frontmost_pid() == target["pid"]:
                return f"{target['app']} is in front now."
        r = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            raise ActionError(f"Couldn't open {name!r}: {(r.stderr or '').strip()[:200]}")
        end = time.monotonic() + 10
        while time.monotonic() < end:
            self.control.checkpoint()
            info = _app_info(frontmost_pid() or 0)
            if same_app_name(info.get("app"), name):
                self._sleep(0.5)
                return f"{info.get('app')} is in front now."
            time.sleep(0.2)
        return f"Asked macOS to open {name}; it isn't in front yet."

    def point_at(self, el: dict, label: str) -> None:
        if self.cursor is None or not el or not el.get("center"):
            return
        try:
            self.cursor.glide(el["center"][0], el["center"][1], label, ms=320)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ screenshots, resume
    def screenshot(self, path) -> str | None:
        if self._card_typed:
            return None              # card data is on the page: no more screenshots in this task
        if not screen_recording_granted():
            return None
        self.pid = self.observed.get("pid") or self.pid
        return super().screenshot(path)

    def resume_state(self) -> dict:
        return {"executor": "screen", "app": self.observed.get("app")}

    def restore(self, state: dict) -> str:
        raise ExecutorError("A takeover can't be resumed after Jarvis restarted. Start it again.")


_INTERACTIVE = INTERACTIVE


def _inside(c, frame) -> bool:
    x, y, w, h = frame
    return x - 2 <= c[0] <= x + w + 2 and y - 2 <= c[1] <= y + h + 2
