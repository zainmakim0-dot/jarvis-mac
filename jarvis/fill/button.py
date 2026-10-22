"""The big "⟡ Fill with Jarvis" button: a floating, non-activating pill at the top-right of the page area.

    FillButton(on_fill, on_dismiss)    thread-safe: show(state) / hide() / hide_now() / flash_error(text)

It never becomes key or main (a borderless non-activating NSPanel), so the browser keeps the
keyboard focus and stays the active app; it covers only its own small rectangle, so clicks
anywhere else go to the page. One click on the pill → on_fill(state); the small × → on_dismiss(state)
(hidden for that page). All AppKit work happens on the main thread; the Objective-C view class
is defined in this module, which is imported only by the running engine.
"""
from __future__ import annotations

import AppKit as AK
import objc

from .fields import summary_text
from .watcher import button_origin

VIOLET = (0.55, 0.36, 0.96)          # the Take Over accent
VIOLET_DEEP = (0.40, 0.22, 0.86)
GLYPH = "⟡"
HEIGHT = 50.0
CLOSE_W = 30.0


def _rgba(c, a=1.0):
    return AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(c[0], c[1], c[2], a)


def _on_main(fn) -> None:
    from Foundation import NSThread
    if NSThread.isMainThread():
        fn()
        return
    from PyObjCTools import AppHelper
    AppHelper.callAfter(fn)


class FillPillView(AK.NSView):
    def initWithFrame_(self, frame):
        self = objc.super(FillPillView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._title = f"{GLYPH}  Fill with Jarvis"
        self._caption = ""
        self._hover = False
        self._hover_close = False
        self._pressed = False
        self.cb = None              # (name: "fill" | "dismiss") -> None
        self._area = None
        return self

    def isOpaque(self):
        return False

    def acceptsFirstMouse_(self, event):
        return True

    def setTitle_caption_(self, title, caption):
        self._title, self._caption = title, caption
        self.setNeedsDisplay_(True)

    def updateTrackingAreas(self):
        if self._area is not None:
            self.removeTrackingArea_(self._area)
        opts = (AK.NSTrackingMouseEnteredAndExited | AK.NSTrackingMouseMoved | AK.NSTrackingActiveAlways
                | AK.NSTrackingInVisibleRect)
        self._area = AK.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(self.bounds(), opts, self, None)
        self.addTrackingArea_(self._area)
        objc.super(FillPillView, self).updateTrackingAreas()

    def _in_close(self, event) -> bool:
        p = self.convertPoint_fromView_(event.locationInWindow(), None)
        return p.x >= self.bounds().size.width - CLOSE_W - 4

    def mouseEntered_(self, event):
        self._hover = True
        self.setNeedsDisplay_(True)

    def mouseMoved_(self, event):
        c = self._in_close(event)
        if c != self._hover_close:
            self._hover_close = c
            self.setNeedsDisplay_(True)

    def mouseExited_(self, event):
        self._hover = self._hover_close = self._pressed = False
        self.setNeedsDisplay_(True)

    def mouseDown_(self, event):
        self._pressed = True
        self.setNeedsDisplay_(True)

    def mouseUp_(self, event):
        was = self._pressed
        self._pressed = False
        self.setNeedsDisplay_(True)
        p = self.convertPoint_fromView_(event.locationInWindow(), None)
        if not was or not AK.NSPointInRect(p, self.bounds()) or self.cb is None:
            return
        try:
            self.cb("dismiss" if self._in_close(event) else "fill")
        except Exception:  # noqa: BLE001 — never raise into AppKit
            pass

    def drawRect_(self, rect):
        AK.NSColor.clearColor().set()
        AK.NSRectFillUsingOperation(rect, AK.NSCompositingOperationClear)
        b = AK.NSInsetRect(self.bounds(), 1.5, 1.5)
        r = b.size.height / 2
        path = AK.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(b, r, r)
        lift = 0.06 if (self._hover and not self._hover_close) else 0.0
        if self._pressed and not self._hover_close:
            lift = -0.05
        top = tuple(min(1.0, x + lift) for x in VIOLET)
        bottom = tuple(min(1.0, max(0.0, x + lift)) for x in VIOLET_DEEP)
        grad = AK.NSGradient.alloc().initWithStartingColor_endingColor_(_rgba(top), _rgba(bottom))
        grad.drawInBezierPath_angle_(path, -90)
        AK.NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.28).set()
        path.setLineWidth_(1.0)
        path.stroke()
        w, h = self.bounds().size.width, self.bounds().size.height
        white = AK.NSColor.colorWithCalibratedWhite_alpha_(1.0, 1.0)
        soft = AK.NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.80)
        title_attrs = {AK.NSFontAttributeName: AK.NSFont.systemFontOfSize_weight_(15, AK.NSFontWeightSemibold),
                       AK.NSForegroundColorAttributeName: white}
        cap_attrs = {AK.NSFontAttributeName: AK.NSFont.systemFontOfSize_weight_(11.5, AK.NSFontWeightRegular),
                     AK.NSForegroundColorAttributeName: soft}
        AK.NSAttributedString.alloc().initWithString_attributes_(self._title, title_attrs) \
            .drawAtPoint_(AK.NSMakePoint(20, h - 26))
        if self._caption:
            AK.NSAttributedString.alloc().initWithString_attributes_(self._caption, cap_attrs) \
                .drawAtPoint_(AK.NSMakePoint(21, 9))
        # the × (dismiss for this page), behind a hairline
        x0 = w - CLOSE_W - 6
        AK.NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.25).set()
        AK.NSRectFill(AK.NSMakeRect(x0, 12, 1, h - 24))
        cx, cy = x0 + CLOSE_W / 2 + 1, h / 2
        if self._hover_close:
            AK.NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.22).set()
            AK.NSBezierPath.bezierPathWithOvalInRect_(AK.NSMakeRect(cx - 10, cy - 10, 20, 20)).fill()
        x = AK.NSBezierPath.bezierPath()
        x.moveToPoint_(AK.NSMakePoint(cx - 4, cy - 4))
        x.lineToPoint_(AK.NSMakePoint(cx + 4, cy + 4))
        x.moveToPoint_(AK.NSMakePoint(cx - 4, cy + 4))
        x.lineToPoint_(AK.NSMakePoint(cx + 4, cy - 4))
        x.setLineWidth_(1.6)
        x.setLineCapStyle_(AK.NSLineCapStyleRound)
        (white if self._hover_close else soft).set()
        x.stroke()

    def accessibilityLabel(self):
        return "Fill with Jarvis"


def _text_width(s: str, size: float, weight) -> float:
    attrs = {AK.NSFontAttributeName: AK.NSFont.systemFontOfSize_weight_(size, weight)}
    return float(AK.NSAttributedString.alloc().initWithString_attributes_(s, attrs).size().width)


def caption_for(st: dict) -> str:
    n = int(st.get("count") or 0)
    what = summary_text(st.get("kinds") or {})
    tail = "you press Pay" if st.get("has_card") else "nothing is submitted"
    return f"{what} · {n} field{'s' if n != 1 else ''} · {tail}"


class FillButton:
    def __init__(self, on_fill=None, on_dismiss=None):
        self.on_fill = on_fill
        self.on_dismiss = on_dismiss
        self._panel = None
        self._view = None
        self._state: dict | None = None
        self._visible = False
        self._error_until = 0.0

    # ------------------------------------------------------------ thread-safe API
    def show(self, st: dict) -> None:
        _on_main(lambda: self._show(dict(st)))

    def hide(self) -> None:
        _on_main(self._hide)

    hide_now = hide

    def flash_error(self, text: str) -> None:
        def run():
            import time
            self._error_until = time.monotonic() + 5
            if self._view is not None and self._state is not None:
                self._view.setTitle_caption_(f"{GLYPH}  Couldn’t start", text[:70])
                self._place(self._state, force=True)
        _on_main(run)

    @property
    def visible(self) -> bool:
        return self._visible

    # ------------------------------------------------------------ main thread
    def _build(self) -> None:
        if self._panel is not None:
            return
        p = AK.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            AK.NSMakeRect(0, 0, 280, HEIGHT), AK.NSWindowStyleMaskBorderless | AK.NSWindowStyleMaskNonactivatingPanel,
            AK.NSBackingStoreBuffered, False)
        p.setOpaque_(False)
        p.setBackgroundColor_(AK.NSColor.clearColor())
        p.setHasShadow_(True)
        p.setReleasedWhenClosed_(False)
        p.setFloatingPanel_(True)
        p.setBecomesKeyOnlyIfNeeded_(True)
        p.setHidesOnDeactivate_(False)
        p.setWorksWhenModal_(True)
        p.setLevel_(AK.NSFloatingWindowLevel)
        p.setCollectionBehavior_(AK.NSWindowCollectionBehaviorCanJoinAllSpaces
                                 | AK.NSWindowCollectionBehaviorFullScreenAuxiliary
                                 | AK.NSWindowCollectionBehaviorIgnoresCycle)
        p.setAppearance_(AK.NSAppearance.appearanceNamed_(AK.NSAppearanceNameDarkAqua))
        p.setTitle_("Fill with Jarvis")
        v = FillPillView.alloc().initWithFrame_(AK.NSMakeRect(0, 0, 280, HEIGHT))
        v.cb = self._clicked
        p.setContentView_(v)
        self._panel, self._view = p, v

    def _show(self, st: dict) -> None:
        import time
        self._build()
        self._state = st
        if time.monotonic() >= self._error_until:
            self._view.setTitle_caption_(f"{GLYPH}  Fill with Jarvis", caption_for(st))
        self._place(st)

    def _place(self, st: dict, force: bool = False) -> None:
        cap = self._view._caption
        width = max(_text_width(f"{GLYPH}  Fill with Jarvis", 15, AK.NSFontWeightSemibold) + 20,
                    _text_width(cap, 11.5, AK.NSFontWeightRegular) + 21) + 18 + CLOSE_W + 8
        width = min(420.0, max(230.0, width))
        screens = AK.NSScreen.screens()
        primary_h = float(screens[0].frame().size.height) if screens else 900.0
        wf = st.get("win_frame")
        if wf:
            x, y = button_origin(wf, (width, HEIGHT), primary_h)
        else:
            vf = AK.NSScreen.mainScreen().visibleFrame()
            x, y = vf.origin.x + vf.size.width - width - 24, vf.origin.y + 24
        frame = AK.NSMakeRect(x, y, width, HEIGHT)
        self._panel.setFrame_display_(frame, True)
        self._view.setFrame_(AK.NSMakeRect(0, 0, width, HEIGHT))
        self._view.setNeedsDisplay_(True)
        if not self._visible or force:
            if not self._visible:
                self._panel.setAlphaValue_(0.0)
            self._panel.orderFrontRegardless()
            AK.NSAnimationContext.beginGrouping()
            AK.NSAnimationContext.currentContext().setDuration_(0.18)
            self._panel.animator().setAlphaValue_(1.0)
            AK.NSAnimationContext.endGrouping()
        self._visible = True

    def _hide(self) -> None:
        if self._panel is not None and self._visible:
            self._panel.orderOut_(None)
        self._visible = False

    def _clicked(self, name: str) -> None:
        st = self._state
        if st is None:
            return
        if name == "dismiss":
            self._hide()
            if self.on_dismiss is not None:
                self.on_dismiss(st)
        else:
            self._hide()
            if self.on_fill is not None:
                self.on_fill(st)
