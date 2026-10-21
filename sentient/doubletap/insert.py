"""Put the draft where the cursor is.

    insert(text, context) -> "ax" | "paste" | "failed:<reason>"

1. Accessibility: set AXSelectedText on the focused element — inserts at the cursor, replaces
   only a selection the user made, keeps the app's undo — then verify by re-reading AXValue.
2. Fallback: save the clipboard (every pasteboard type), put the text on it, post ⌘V to the
   target app, restore the previous clipboard ~0.5s later (unless something else changed it).
"""
from __future__ import annotations

import threading
import time

from . import axutil

# apps whose AX text setters claim success but don't change anything (Electron/Chromium editors)
PASTE_FIRST = {"com.tinyspeck.slackmacgap", "com.hnc.Discord", "com.microsoft.VSCode", "com.microsoft.teams2",
               "org.whispersystems.signal-desktop", "com.superhuman.electron", "com.google.Chrome",
               "com.brave.Browser", "com.microsoft.edgemac", "company.thebrowser.Browser", "notion.id",
               "com.linear", "net.whatsapp.WhatsApp"}
KEY_V = 9
RESTORE_AFTER_S = 0.5


class Clipboard:
    """NSPasteboard + CGEvent ⌘V. Swappable in tests."""

    def snapshot(self) -> list[dict]:
        from AppKit import NSPasteboard
        pb = NSPasteboard.generalPasteboard()
        saved = []
        for it in pb.pasteboardItems() or []:
            d = {}
            for t in it.types() or []:
                data = it.dataForType_(t)
                if data is not None:
                    d[str(t)] = data
            saved.append(d)
        return saved

    def put(self, text: str) -> int:
        from AppKit import NSPasteboard, NSPasteboardTypeString
        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        pb.setString_forType_(text, NSPasteboardTypeString)
        # tell clipboard managers this is transient
        pb.setString_forType_("", "org.nspasteboard.TransientType")
        return int(pb.changeCount())

    def change_count(self) -> int:
        from AppKit import NSPasteboard
        return int(NSPasteboard.generalPasteboard().changeCount())

    def restore(self, saved: list[dict]) -> None:
        from AppKit import NSPasteboard, NSPasteboardItem
        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        items = []
        for d in saved:
            it = NSPasteboardItem.alloc().init()
            for t, data in d.items():
                it.setData_forType_(data, t)
            items.append(it)
        if items:
            pb.writeObjects_(items)

    def post_paste(self, pid: int | None) -> bool:
        try:
            import Quartz as Q
            src = Q.CGEventSourceCreate(Q.kCGEventSourceStateHIDSystemState)
            down = Q.CGEventCreateKeyboardEvent(src, KEY_V, True)
            up = Q.CGEventCreateKeyboardEvent(src, KEY_V, False)
            Q.CGEventSetFlags(down, Q.kCGEventFlagMaskCommand)
            Q.CGEventSetFlags(up, Q.kCGEventFlagMaskCommand)
            if pid:
                Q.CGEventPostToPid(pid, down)
                Q.CGEventPostToPid(pid, up)
            else:
                Q.CGEventPost(Q.kCGHIDEventTap, down)
                Q.CGEventPost(Q.kCGHIDEventTap, up)
            return True
        except Exception:
            return False


def _ctx(context, name, default=None):
    if isinstance(context, dict):
        return context.get(name, default)
    return getattr(context, name, default)


def insert_ax(text: str, context, a=None) -> tuple[bool, str]:
    a = a or axutil.ax()
    el = _ctx(context, "element")
    pid = _ctx(context, "pid")
    if el is None and pid:
        el = a.attr(a.app_element(pid), "AXFocusedUIElement")
    if el is None:
        return False, "no focused element"
    if _ctx(context, "insert_after_selection"):
        rng = a.attr(el, "AXSelectedTextRange")
        if isinstance(rng, tuple):
            a.set_attr(el, "AXSelectedTextRange", (rng[0] + rng[1], 0))
            text = "\n\n" + text.lstrip()
    before = a.attr(el, "AXValue")
    n_before = a.attr(el, "AXNumberOfCharacters")
    if not a.set_attr(el, "AXSelectedText", text):
        return False, "AXSelectedText not settable"
    time.sleep(0.03)
    after = a.attr(el, "AXValue")
    if isinstance(after, str):
        b = before if isinstance(before, str) else ""
        probe = text.strip()[:80]
        if after != b and after.count(probe) > b.count(probe):
            return True, "verified"
        return False, "value unchanged after AXSelectedText"
    n_after = a.attr(el, "AXNumberOfCharacters")
    if isinstance(n_before, int) and isinstance(n_after, int):
        if n_after - n_before >= max(1, int(len(text) * 0.8)):
            return True, "verified by length"
        return False, "length unchanged after AXSelectedText"
    return True, "unverifiable (accepted)"


def _frontmost_pid(a) -> int | None:
    try:
        return (a.frontmost() or {}).get("pid")
    except Exception:
        return None


def insert_paste(text: str, context, clipboard: Clipboard | None = None, wait: bool = False,
                 a=None) -> tuple[bool, str]:
    # ⌘V lands in whatever window has focus: only paste when the captured app is frontmost
    a = a or axutil.ax()
    pid = _ctx(context, "pid")
    if pid:
        front = _frontmost_pid(a)
        if front is not None and front != pid:
            return False, "target app is no longer frontmost — not pasting"
    cb = clipboard or Clipboard()
    try:
        saved = cb.snapshot()
    except Exception:
        saved = None
    try:
        mark = cb.put(text)
    except Exception as e:
        return False, f"clipboard: {type(e).__name__}"
    if not cb.post_paste(_ctx(context, "pid")):
        if saved is not None:
            cb.restore(saved)
        return False, "couldn't post ⌘V"

    def restore():
        try:
            if saved is not None and cb.change_count() == mark:
                cb.restore(saved)
        except Exception:
            pass

    if wait:
        time.sleep(RESTORE_AFTER_S)
        restore()
    else:
        threading.Timer(RESTORE_AFTER_S, restore).start()
    return True, "pasted"


def insert(text: str, context, a=None, clipboard: Clipboard | None = None, wait: bool = False) -> str:
    """Insert `text` at the cursor of the captured context. Returns the method used."""
    if not text:
        return "failed:empty draft"
    try:
        a = a or axutil.ax()
        if not a.trusted():
            return "failed:Accessibility permission not granted"
        reason = ""
        if _ctx(context, "bundle_id") not in PASTE_FIRST:
            ok, reason = insert_ax(text, context, a)
            if ok:
                return "ax"
        ok, why = insert_paste(text, context, clipboard, wait=wait, a=a)
        if ok:
            return "paste"
        return f"failed:{why}" + (f" ({reason})" if reason else "")
    except Exception as e:
        return f"failed:{type(e).__name__}: {e}"
