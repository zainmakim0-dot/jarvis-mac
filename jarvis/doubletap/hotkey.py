"""Double-tap hotkey: a pure state machine plus the NSEvent listener that feeds it.

A *tap* is the chosen modifier pressed and released on its own (no other key or modifier in
between) within TAP_MAX_S. Two taps where the second press comes within `interval_ms` of the
first release fire. Holding the key, chording (⌥+letter, ⌥+⇧), typing between the taps, or
tapping the same modifier on the other side all reset the detector.

Events fed to `DoubleTapDetector.feed`:
    ("flags", keycode, down: bool, t: float[, others_held: bool])   a modifier changed
    ("key", keycode, t)                                              a regular key went down
`t` is in seconds (any monotonic clock — NSEvent.timestamp() in the listener).
"""
from __future__ import annotations

import json
import os
import time

from .. import config

TAP_MAX_S = 0.30

# setting name → virtual keycode
KEYCODES = {
    "right_option": 61, "left_option": 58,
    "right_command": 54, "left_command": 55,
    "right_control": 62, "left_control": 59,
    "right_shift": 60, "left_shift": 56,
    "fn": 63,
}
# keycode → device-dependent flag bit (IOKit NX_DEVICE*KEYMASK); distinguishes left from right
DEVICE_BITS = {
    59: 0x00000001,  # left control
    56: 0x00000002,  # left shift
    60: 0x00000004,  # right shift
    55: 0x00000008,  # left command
    54: 0x00000010,  # right command
    58: 0x00000020,  # left option
    61: 0x00000040,  # right option
    62: 0x00002000,  # right control
    63: 0x00800000,  # fn (NSEventModifierFlagFunction; no left/right)
}
# device-independent class bits
SHIFT, CONTROL, OPTION, COMMAND, FN = 0x20000, 0x40000, 0x80000, 0x100000, 0x800000
CLASS_OF = {59: CONTROL, 62: CONTROL, 56: SHIFT, 60: SHIFT, 55: COMMAND, 54: COMMAND, 58: OPTION, 61: OPTION, 63: FN}
_ALL_DEVICE = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x20 | 0x40 | 0x2000


# "either side" choices: a tap on the left or the right key counts
KEY_GROUPS = {"command": (55, 54), "option": (58, 61)}


def keycode_for(name: str) -> int:
    return keycodes_for(name)[0]


def keycodes_for(name: str) -> tuple[int, ...]:
    if name in KEY_GROUPS:
        return KEY_GROUPS[name]
    if name not in KEYCODES:
        raise ValueError(f"unknown double-tap key {name!r}; choose one of {', '.join([*KEY_GROUPS, *KEYCODES])}")
    return (KEYCODES[name],)


def modifier_down(keycode: int, flags: int) -> bool:
    """For a flagsChanged event on `keycode`, is that specific key now down?"""
    bit = DEVICE_BITS.get(keycode)
    if bit is None:
        return False
    if flags & bit:
        return True
    # Some keyboards/drivers don't report device bits: fall back to the class bit, but only if
    # the other side's device bit isn't what's keeping the class bit set.
    if not (flags & _ALL_DEVICE) and keycode in CLASS_OF:
        return bool(flags & CLASS_OF[keycode])
    return False


def others_held(keycode: int, flags: int) -> bool:
    """Any modifier other than `keycode` currently held (incl. the same modifier on the other side)?"""
    mine = DEVICE_BITS.get(keycode, 0)
    if flags & _ALL_DEVICE & ~mine:
        return True
    my_class = CLASS_OF.get(keycode, 0)
    # fn is ignored here: macOS also sets it for arrow/function keys
    return any(cls != my_class and flags & cls for cls in (SHIFT, CONTROL, OPTION, COMMAND))


class DoubleTapDetector:
    def __init__(self, key: str | int = "right_option", interval_ms: int = 350, tap_max_s: float = TAP_MAX_S):
        self.keycodes = {key} if isinstance(key, int) else set(keycodes_for(key))
        self.keycode = min(self.keycodes)
        self.interval = interval_ms / 1000.0
        self.tap_max = tap_max_s
        self.reset()

    def reset(self) -> None:
        self._down_at: float | None = None   # our key is currently down since
        self._dirty = False                  # something else happened while it was down
        self._last_tap: float | None = None  # release time of a valid first tap

    def feed(self, event) -> bool:
        """Feed one event; returns True when a double tap completes."""
        kind = event[0]
        if kind == "key":
            # typing (or a chord with our modifier) invalidates everything
            if self._down_at is not None:
                self._dirty = True
            self._last_tap = None
            return False
        if kind != "flags":
            return False
        keycode, down, t = event[1], bool(event[2]), float(event[3])
        others = bool(event[4]) if len(event) > 4 else False
        if keycode not in self.keycodes:
            # another modifier (including our modifier on the other side)
            if self._down_at is not None:
                self._dirty = True
            if down:
                self._last_tap = None
            return False
        if down:
            if self._down_at is not None:      # duplicate down (shouldn't happen) → treat as fresh
                self._last_tap = None
            if self._last_tap is not None and t - self._last_tap > self.interval:
                self._last_tap = None          # too slow: this press starts over
            self._down_at, self._dirty = t, others
            return False
        # release of our key
        if self._down_at is None:
            return False
        held = t - self._down_at
        valid = not self._dirty and not others and 0 <= held <= self.tap_max
        self._down_at, self._dirty = None, False
        if not valid:
            self._last_tap = None
            return False
        if self._last_tap is not None:
            self._last_tap = None
            return True
        self._last_tap = t
        return False


# ---------------------------------------------------------------- listener

_prompted = False


def accessibility_granted(prompt: bool = False) -> bool:
    """AXIsProcessTrusted; with prompt=True, offers the system prompt (once per process)."""
    global _prompted
    from . import axutil
    if prompt and not _prompted:
        _prompted = True
        return axutil.ax().trusted(prompt=True)
    return axutil.ax().trusted(prompt=False)


def heartbeat_path():
    return config.home() / "doubletap.heartbeat"


def write_heartbeat(key: str, interval_ms: int, extra: dict | None = None) -> None:
    try:
        data = {"ts": time.time(), "pid": os.getpid(), "key": key, "interval_ms": interval_ms,
                "accessibility": accessibility_granted()}
        data.update(extra or {})
        heartbeat_path().write_text(json.dumps(data))
    except Exception:
        pass


class ListenerHandle:
    def __init__(self, detector, monitors, timer, key, interval_ms):
        self.detector = detector
        self.monitors = monitors
        self.timer = timer
        self.key = key
        self.interval_ms = interval_ms
        self.running = True

    def stop(self) -> None:
        if not self.running:
            return
        self.running = False
        try:
            from AppKit import NSEvent
            for m in self.monitors:
                NSEvent.removeMonitor_(m)
        except Exception:
            pass
        try:
            if self.timer is not None:
                self.timer.invalidate()
        except Exception:
            pass
        try:
            heartbeat_path().unlink()
        except Exception:
            pass


def event_tuple(ev) -> tuple | None:
    """Translate an NSEvent into a detector event."""
    from AppKit import NSEventTypeFlagsChanged, NSEventTypeKeyDown
    t = float(ev.timestamp())
    typ = ev.type()
    if typ == NSEventTypeFlagsChanged:
        kc = int(ev.keyCode())
        flags = int(ev.modifierFlags())
        return ("flags", kc, modifier_down(kc, flags), t, others_held(kc, flags))
    if typ == NSEventTypeKeyDown:
        return ("key", int(ev.keyCode()), t)
    return None


def start_listener(on_fire, key: str | None = None, interval_ms: int | None = None):
    """Install global + local NSEvent monitors. Must be called on the main thread of a running
    (or about to run) NSApplication. Returns (handle, None) or (None, reason)."""
    s = config.load_settings().get("doubletap", {})
    key = key or s.get("key", "right_option")
    interval_ms = int(interval_ms or s.get("interval_ms", 350))
    try:
        detector = DoubleTapDetector(key, interval_ms)
    except ValueError as e:
        return None, str(e)
    if not accessibility_granted(prompt=True):
        return None, ("Accessibility permission is not granted. Open System Settings → Privacy & Security → "
                      "Accessibility and enable the app running Jarvis (Terminal, or Jarvis), then restart it.")
    try:
        from AppKit import NSEvent, NSEventMaskFlagsChanged, NSEventMaskKeyDown, NSTimer
    except Exception as e:  # pragma: no cover
        return None, f"AppKit unavailable: {e}"

    stats = {"events": 0, "flag_events": 0, "fires": 0, "last_event": None, "error": None}

    def handle(ev):
        try:
            tup = event_tuple(ev)
            stats["events"] += 1
            stats["last_event"] = time.time()
            if tup is not None and tup[0] == "flags":
                stats["flag_events"] += 1
            if tup is not None and detector.feed(tup):
                stats["fires"] += 1
                on_fire()
        except Exception as e:  # noqa: BLE001 — never break the monitor, but say what went wrong
            stats["error"] = f"{type(e).__name__}: {e}"[:300]
            import traceback
            traceback.print_exc()

    def local(ev):
        handle(ev)
        return ev

    mask = NSEventMaskFlagsChanged | NSEventMaskKeyDown
    g = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, handle)
    if g is None:
        return None, "could not install a global key monitor (Accessibility / Input Monitoring missing?)"
    loc = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, local)
    write_heartbeat(key, interval_ms, stats)
    timer = NSTimer.scheduledTimerWithTimeInterval_repeats_block_(2.0, True,
                                                                  lambda _t: write_heartbeat(key, interval_ms, stats))
    return ListenerHandle(detector, [m for m in (g, loc) if m is not None], timer, key, interval_ms), None


def heartbeat() -> dict | None:
    """Read the heartbeat file (D's status view). Adds `alive` (written in the last 30s)."""
    try:
        d = json.loads(heartbeat_path().read_text())
        d["alive"] = time.time() - float(d.get("ts", 0)) < 30
        return d
    except Exception:
        return None
