"""AppKit views for Take Over's on-screen overlay: the glowing screen border and the status pill.

Kept in its own module because defining Objective-C classes registers them process-wide; it is
imported only when an overlay is actually built (on the main thread of a running NSApplication).
"""
from __future__ import annotations

import AppKit as AK
import objc

VIOLET = (0.55, 0.36, 0.96)
AMBER = (0.98, 0.62, 0.24)


def rgba(c, a: float):
    return AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(c[0], c[1], c[2], a)


class GlowBorderView(AK.NSView):
    """A soft glow hugging the screen edge: layered strokes, brightest at the edge."""

    def initWithFrame_(self, frame):
        self = objc.super(GlowBorderView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._color = VIOLET
        return self

    def isOpaque(self):
        return False

    def setColor_(self, c):
        self._color = tuple(c)
        self.setNeedsDisplay_(True)

    def drawRect_(self, rect):
        AK.NSColor.clearColor().set()
        AK.NSRectFillUsingOperation(rect, AK.NSCompositingOperationClear)
        b = self.bounds()
        # (stroke width, alpha): each stroke's outer edge sits on the screen edge
        for width, alpha in ((30, 0.05), (19, 0.09), (11, 0.17), (5.5, 0.42), (2.2, 0.95)):
            r = AK.NSInsetRect(b, width / 2, width / 2)
            path = AK.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(r, 12, 12)
            path.setLineWidth_(width)
            rgba(self._color, alpha).set()
            path.stroke()


class PillView(AK.NSView):
    """The dark capsule behind the status text (and the Approve / Reject buttons when parked)."""

    def initWithFrame_(self, frame):
        self = objc.super(PillView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._color = VIOLET
        return self

    def isOpaque(self):
        return False

    def acceptsFirstMouse_(self, event):
        return True

    def setColor_(self, c):
        self._color = tuple(c)
        self.setNeedsDisplay_(True)

    def drawRect_(self, rect):
        AK.NSColor.clearColor().set()
        AK.NSRectFillUsingOperation(rect, AK.NSCompositingOperationClear)
        b = AK.NSInsetRect(self.bounds(), 1, 1)
        radius = min(18.0, b.size.height / 2)
        path = AK.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(b, radius, radius)
        AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.075, 0.06, 0.13, 0.95).set()
        path.fill()
        rgba(self._color, 0.9).set()
        path.setLineWidth_(1.3)
        path.stroke()
        # status dot, vertically centred on the first row (rows are 36pt tall)
        h = self.bounds().size.height
        dot = AK.NSBezierPath.bezierPathWithOvalInRect_(AK.NSMakeRect(15, h - 18 - 4.5, 9, 9))
        rgba(self._color, 1.0).set()
        dot.fill()
        halo = AK.NSBezierPath.bezierPathWithOvalInRect_(AK.NSMakeRect(11.5, h - 18 - 8, 16, 16))
        rgba(self._color, 0.28).set()
        halo.fill()


class FirstMouseButton(AK.NSButton):
    """Clickable in a non-key, non-activating panel on the first click."""

    def acceptsFirstMouse_(self, event):
        return True


class ButtonTarget(AK.NSObject):
    """Forwards a button click to a Python callable: target.cb(target.name)."""

    @objc.IBAction
    def fire_(self, sender):
        try:
            self.cb(self.name)
        except Exception:  # noqa: BLE001 — never raise into AppKit
            pass
