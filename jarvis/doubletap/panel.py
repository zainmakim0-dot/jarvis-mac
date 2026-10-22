"""The floating Double Tap panel: a translucent, rounded, non-activating NSPanel near the caret.

    "Drafting in your voice…" → the draft (selectable, scrollable)
    ↩ Insert · ⌘R Redo · esc Dismiss · type to steer   (typing + ↩ regenerates with that instruction)

The panel is non-activating, so the target app stays frontmost; it still becomes key so you can
type an instruction. All methods must be called on the main thread (app.py uses callAfter).
"""
from __future__ import annotations

import objc
from AppKit import (NSBackingStoreBuffered, NSColor, NSEvent, NSEventModifierFlagCommand, NSFont,
                    NSMakeRect, NSPanel, NSScreen, NSScrollView, NSTextField, NSTextView, NSVisualEffectView, NSWindowCollectionBehaviorCanJoinAllSpaces,
                    NSWindowCollectionBehaviorFullScreenAuxiliary, NSWindowStyleMaskBorderless,
                    NSWindowStyleMaskNonactivatingPanel, NSStatusWindowLevel)
from Foundation import NSObject

WIDTH, HEIGHT = 460, 238
PAD = 14
FOOTER = "↩ Insert  ·  ⌘R Redo  ·  esc Dismiss  ·  type to steer"


class DTPanel(NSPanel):
    """Borderless panels refuse key status by default; we need it for the instruction field."""

    def canBecomeKeyWindow(self):
        return True

    def canBecomeMainWindow(self):
        return False

    def performKeyEquivalent_(self, event):
        try:
            chars = (event.charactersIgnoringModifiers() or "").lower()
            if event.modifierFlags() & NSEventModifierFlagCommand and chars == "r":
                ctl = getattr(self, "_dt_controller", None)
                if ctl:
                    ctl._redo()
                return True
        except Exception:
            pass
        return objc.super(DTPanel, self).performKeyEquivalent_(event)

    def cancelOperation_(self, sender):
        ctl = getattr(self, "_dt_controller", None)
        if ctl:
            ctl._dismiss()


class DTFieldDelegate(NSObject):
    def control_textView_doCommandBySelector_(self, control, textView, selector):
        ctl = getattr(self, "_dt_controller", None)
        if ctl is None:
            return False
        if selector == b"insertNewline:" or selector == "insertNewline:":
            ctl._enter()
            return True
        if selector == b"cancelOperation:" or selector == "cancelOperation:":
            ctl._dismiss()
            return True
        return False


def _label(text, size=11, bold=False, color=None):
    f = NSTextField.labelWithString_(text)
    f.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size))
    f.setTextColor_(color or NSColor.secondaryLabelColor())
    f.setLineBreakMode_(4)  # truncate tail
    return f


class Panel:
    """on_insert(text), on_redo(instructions|None), on_dismiss()"""

    def __init__(self, on_insert, on_redo, on_dismiss):
        self.on_insert, self.on_redo, self.on_dismiss = on_insert, on_redo, on_dismiss
        self.text = ""
        self.ready = False
        self.visible = False
        self._build()

    # ------------------------------------------------------------ construction
    def _build(self):
        style = NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
        p = DTPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, WIDTH, HEIGHT), style, NSBackingStoreBuffered, False)
        p._dt_controller = self
        p.setLevel_(NSStatusWindowLevel)
        p.setFloatingPanel_(True)
        p.setHidesOnDeactivate_(False)
        p.setOpaque_(False)
        p.setBackgroundColor_(NSColor.clearColor())
        p.setHasShadow_(True)
        p.setMovableByWindowBackground_(True)
        p.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary)
        p.setReleasedWhenClosed_(False)

        fx = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, WIDTH, HEIGHT))
        fx.setMaterial_(13)        # NSVisualEffectMaterialHUDWindow
        fx.setBlendingMode_(0)     # behind window
        fx.setState_(1)            # active
        fx.setWantsLayer_(True)
        fx.layer().setCornerRadius_(14.0)
        fx.layer().setMasksToBounds_(True)
        p.setContentView_(fx)

        self.header = _label("Double Tap", 11, bold=True)
        self.header.setFrame_(NSMakeRect(PAD, HEIGHT - PAD - 16, WIDTH - 2 * PAD, 16))
        fx.addSubview_(self.header)

        sv_h = HEIGHT - PAD - 22 - 34 - 26 - PAD
        sv = NSScrollView.alloc().initWithFrame_(NSMakeRect(PAD, HEIGHT - PAD - 22 - sv_h, WIDTH - 2 * PAD, sv_h))
        sv.setHasVerticalScroller_(True)
        sv.setDrawsBackground_(False)
        sv.setBorderType_(0)
        tv = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, WIDTH - 2 * PAD, sv_h))
        tv.setEditable_(False)
        tv.setSelectable_(True)
        tv.setDrawsBackground_(False)
        tv.setFont_(NSFont.systemFontOfSize_(13.5))
        tv.setTextColor_(NSColor.labelColor())
        tv.textContainer().setWidthTracksTextView_(True)
        tv.setVerticallyResizable_(True)
        tv.setHorizontallyResizable_(False)
        sv.setDocumentView_(tv)
        fx.addSubview_(sv)
        self.textview = tv

        self.field = NSTextField.alloc().initWithFrame_(NSMakeRect(PAD, PAD + 22, WIDTH - 2 * PAD, 26))
        self.field.setPlaceholderString_("Steer it: “shorter”, “decline politely”, “ask for Friday”… then ↩")
        self.field.setFont_(NSFont.systemFontOfSize_(12.5))
        self.field.setBezelStyle_(1)   # rounded
        self.field.setFocusRingType_(1)
        self.delegate = DTFieldDelegate.alloc().init()
        self.delegate._dt_controller = self
        self.field.setDelegate_(self.delegate)
        fx.addSubview_(self.field)

        self.footer = _label(FOOTER, 10.5)
        self.footer.setFrame_(NSMakeRect(PAD, PAD, WIDTH - 2 * PAD, 16))
        fx.addSubview_(self.footer)
        self.panel = p

    # ------------------------------------------------------------ positioning
    def _place(self, caret_rect):
        screens = NSScreen.screens()
        if not screens:
            return
        primary_h = screens[0].frame().size.height
        target = None
        if caret_rect and len(caret_rect) == 4:
            x, y, w, h = caret_rect
            # AX: top-left origin; Cocoa: bottom-left
            target = (x, primary_h - (y + h), primary_h - y)
        if target is None:
            m = NSEvent.mouseLocation()
            target = (m.x, m.y - 10, m.y + 10)
        cx, below_y, above_y = target
        scr = next((s for s in screens if _contains(s.frame(), cx, below_y)), NSScreen.mainScreen() or screens[0])
        vf = scr.visibleFrame()
        ox = min(max(cx - 24, vf.origin.x + 8), vf.origin.x + vf.size.width - WIDTH - 8)
        oy = below_y - 8 - HEIGHT
        if oy < vf.origin.y + 8:
            oy = above_y + 8
        oy = min(max(oy, vf.origin.y + 8), vf.origin.y + vf.size.height - HEIGHT - 8)
        self.panel.setFrameOrigin_((ox, oy))

    # ------------------------------------------------------------ states
    def show_loading(self, header: str = "Double Tap", caret_rect=None, message: str = "Drafting in your voice…"):
        self.ready, self.text = False, ""
        self.header.setStringValue_(header)
        self._set_text(message, dim=True)
        self.footer.setStringValue_("esc Dismiss")
        if not self.visible:
            self._place(caret_rect)
        self.panel.orderFrontRegardless()
        self.panel.makeKeyWindow()
        self.panel.makeFirstResponder_(self.field)
        self.visible = True

    def append_chunk(self, chunk: str):
        if self.ready:
            return
        if not self.text:
            self._set_text("")
        self.text += chunk
        self._set_text(self.text, dim=True)

    def show_draft(self, text: str, header: str | None = None):
        self.text, self.ready = text, True
        if header:
            self.header.setStringValue_(header)
        self._set_text(text)
        self.footer.setStringValue_(FOOTER)
        if not self.visible:
            self.panel.orderFrontRegardless()
            self.visible = True
        self.panel.makeKeyWindow()
        self.panel.makeFirstResponder_(self.field)

    def show_error(self, message: str):
        self.ready, self.text = False, ""
        self._set_text(message, dim=False, error=True)
        self.footer.setStringValue_("⌘R Retry  ·  esc Dismiss")

    def hide(self):
        self.visible = False
        self.panel.orderOut_(None)
        self.field.setStringValue_("")

    def _set_text(self, s: str, dim: bool = False, error: bool = False):
        self.textview.setString_(s)
        self.textview.setTextColor_(NSColor.systemRedColor() if error else
                                    NSColor.secondaryLabelColor() if dim else NSColor.labelColor())

    # ------------------------------------------------------------ actions
    def _enter(self):
        instr = str(self.field.stringValue() or "").strip()
        if instr:
            self.on_redo(instr)
        elif self.ready and self.text:
            self.on_insert(self.text)

    def _redo(self):
        instr = str(self.field.stringValue() or "").strip()
        self.on_redo(instr or None)

    def _dismiss(self):
        self.hide()
        self.on_dismiss()


def _contains(frame, x, y) -> bool:
    return (frame.origin.x <= x <= frame.origin.x + frame.size.width and
            frame.origin.y <= y <= frame.origin.y + frame.size.height)
