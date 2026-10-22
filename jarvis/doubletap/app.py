"""Wire it together: hotkey → capture → draft (background) → panel / insert.

    attach() -> DoubleTap      hook into an already-running NSApplication (the menu bar app)
    main()                     `jarvis doubletap`: standalone accessory app

Activity is logged with metadata only (app, kind, chars, ms) — never the text.
"""
from __future__ import annotations

import sys
import threading
import time

from .. import config, store
from . import context as ctxmod
from . import draft as draftmod
from . import hotkey
from . import insert as insertmod
from .textutil import display_name


def _main_thread(fn, *args):
    from PyObjCTools import AppHelper
    AppHelper.callAfter(fn, *args)


def _later(delay, fn, *args):
    from PyObjCTools import AppHelper
    AppHelper.callLater(delay, fn, *args)


def _log(message: str, data: dict) -> None:
    try:
        store.log_activity("doubletap", message, data)
    except Exception:
        pass


class DoubleTap:
    def __init__(self, settings: dict | None = None):
        s = (settings or config.load_settings()).get("doubletap", {})
        self.key = s.get("key", "right_option")
        self.interval_ms = int(s.get("interval_ms", 350))
        self.confirm = bool(s.get("confirm", True))
        self.handle = None
        self.error: str | None = None
        self.busy = False          # a draft is in flight
        self.ctx: ctxmod.Context | None = None
        self.panel = None
        self.gen = 0               # generation counter: stale drafts are dropped
        self.last: dict = {}

    # ------------------------------------------------------------ lifecycle
    def start(self) -> "DoubleTap":
        self.handle, self.error = hotkey.start_listener(self.on_fire, self.key, self.interval_ms)
        return self

    def stop(self) -> None:
        if self.handle:
            self.handle.stop()
            self.handle = None
        if self.panel:
            self.panel.hide()

    def status(self) -> dict:
        return {"running": bool(self.handle and self.handle.running), "error": self.error, "key": self.key,
                "interval_ms": self.interval_ms, "confirm": self.confirm,
                "accessibility": hotkey.accessibility_granted(), "busy": self.busy, "last": self.last}

    def _panel(self):
        if self.panel is None:
            from .panel import Panel
            self.panel = Panel(self._insert_from_panel, self._redo, self._dismissed)
        return self.panel

    # ------------------------------------------------------------ flow
    def on_fire(self) -> None:
        """Main thread (NSEvent monitor callback)."""
        if self.panel is not None and self.panel.visible:
            if self.panel.ready and self.panel.text:
                self._insert_from_panel(self.panel.text)   # second double tap = insert
            return
        if self.busy:
            return
        ctx = ctxmod.capture()
        self.ctx = ctx
        if not ctx.thread_text and not ctx.already_typed and not ctx.selected_text:
            _log("nothing to reply to", {"app": ctx.app, "kind": ctx.kind, "notes": ctx.notes})
        # a small "writing…" panel either way, so you know Jarvis heard you
        p = self._panel()
        who = ctx.recipient and display_name(ctx.recipient)
        p.show_loading(self._header(ctx, who), ctx.caret_rect)
        self._start_draft(None)

    def _header(self, ctx, who) -> str:
        app = ctx.app or "Double Tap"
        return f"Reply to {who} · {app}" if who else f"Reply · {app}"

    def _start_draft(self, instructions: str | None) -> None:
        self.busy = True
        self.gen += 1
        gen = self.gen
        ctx = self.ctx
        stream = None
        if self.confirm and self.panel is not None:
            stream = lambda chunk: _main_thread(self._chunk, gen, chunk)
        threading.Thread(target=self._draft_worker, args=(gen, ctx, instructions, stream), daemon=True).start()

    def _draft_worker(self, gen, ctx, instructions, stream) -> None:
        t0 = time.monotonic()
        try:
            res = draftmod.draft_reply(ctx, instructions=instructions, stream=stream)
            _main_thread(self._drafted, gen, res, None)
        except Exception as e:
            msg = str(e) if isinstance(e, draftmod.models.ModelUnavailable) else f"Drafting failed: {type(e).__name__}: {e}"
            _main_thread(self._drafted, gen, None, msg)
        finally:
            self.last_ms = int((time.monotonic() - t0) * 1000)

    def _chunk(self, gen, chunk) -> None:
        if gen == self.gen and self.panel is not None and self.panel.visible:
            self.panel.append_chunk(chunk)

    def _drafted(self, gen, res, error) -> None:
        if gen != self.gen:
            return
        self.busy = False
        ctx = self.ctx
        meta = {"app": ctx.app if ctx else "", "kind": ctx.kind if ctx else "", "ms": (res or {}).get("ms"),
                "chars": len((res or {}).get("text") or ""), "model": (res or {}).get("model"),
                "examples": (res or {}).get("examples_used"), "kb_hits": len((res or {}).get("kb_hits") or [])}
        if error:
            _log("draft failed", {**meta, "error": error[:200]})
            if self.panel is not None and self.panel.visible:
                self.panel.show_error(error)
            else:
                print(f"Double Tap: {error}", file=sys.stderr)
            return
        self.last = meta
        _log("drafted a reply", meta)
        if self.confirm:
            if self.panel is not None and self.panel.visible:
                self.panel.show_draft(res["text"])
        else:
            if self.panel is not None and self.panel.visible:
                self.panel.hide()
            elif self.panel is not None:
                return          # you dismissed the "writing…" panel: don't insert
            self._do_insert(res["text"])

    def _redo(self, instructions) -> None:
        if self.panel is not None:
            self.panel.show_loading(self.panel.header.stringValue(), None,
                                    "Redrafting…" if not instructions else "Redrafting with your note…")
        self._start_draft(instructions)

    def _dismissed(self) -> None:
        self.gen += 1        # drop any in-flight draft
        self.busy = False
        _log("dismissed", {"app": self.ctx.app if self.ctx else ""})

    def _insert_from_panel(self, text: str) -> None:
        if self.panel is not None:
            self.panel.hide()
        self.gen += 1
        self.busy = False
        self._do_insert(text)

    def _do_insert(self, text: str) -> None:
        ctx = self.ctx
        if ctx is None:
            return
        _reactivate(ctx.pid)
        _later(0.15, self._insert_now, text, ctx)

    def _insert_now(self, text, ctx) -> None:
        t0 = time.monotonic()
        method = insertmod.insert(text, ctx)
        _log("inserted" if not method.startswith("failed") else "insert failed",
             {"app": ctx.app, "kind": ctx.kind, "chars": len(text), "method": method.split(":")[0],
              "reason": method.split(":", 1)[1][:120] if method.startswith("failed") else None,
              "ms": int((time.monotonic() - t0) * 1000)})


def _reactivate(pid) -> None:
    if not pid:
        return
    try:
        from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
    except Exception:
        pass


_instance: DoubleTap | None = None


def attach(settings: dict | None = None) -> DoubleTap:
    """Install Double Tap into the running NSApplication (call on the main thread). Returns the
    controller; check `.error` (e.g. Accessibility missing) and `.status()`."""
    global _instance
    if _instance is not None and _instance.handle is not None:
        return _instance
    _instance = DoubleTap(settings).start()
    return _instance


def instance() -> DoubleTap | None:
    return _instance


def main() -> None:
    """Standalone accessory app: `jarvis doubletap`."""
    from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
    from PyObjCTools import AppHelper
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    sys.stdout.reconfigure(line_buffering=True)
    s = config.load_settings()
    granted = hotkey.accessibility_granted(prompt=True)
    key = s["doubletap"]["key"]
    print(f"Double Tap — tap {key.replace('_', ' ')} twice in any text field to draft a reply in your voice.")
    print(f"Accessibility: {'granted' if granted else 'NOT granted'}")
    if not granted:
        print("  Grant it: System Settings → Privacy & Security → Accessibility → enable the app running this\n"
              "  (Terminal / iTerm / Jarvis), then run `jarvis doubletap` again.\n"
              "  open 'x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility'")
    dt = attach(s)
    if dt.error:
        print(f"Listener not running: {dt.error}")
        if not granted:
            sys.exit(1)
    else:
        print(f"Listening (double tap within {dt.interval_ms} ms; confirm panel: {'on' if dt.confirm else 'off'}). Ctrl-C to quit.")
    try:
        AppHelper.runEventLoop(installInterrupt=True)
    except KeyboardInterrupt:
        pass
    finally:
        dt.stop()
