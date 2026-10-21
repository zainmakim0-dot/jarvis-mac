"""The AppKit view that draws the desktop virtual cursor (a violet comet + step label).

Kept in its own module because defining an Objective-C class registers it process-wide; it is
imported only when an overlay is actually created (main thread / running NSApplication).
"""
from __future__ import annotations

import AppKit as AK
import objc


class CursorView(AK.NSView):
    def initWithFrame_(self, frame):
        self = objc.super(CursorView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._label = ""
        return self

    def isFlipped(self):
        return False

    def setLabel_(self, text):
        self._label = text or ""
        self.setNeedsDisplay_(True)

    def drawRect_(self, rect):
        AK.NSColor.clearColor().set()
        AK.NSRectFill(rect)
        # halo
        halo = AK.NSBezierPath.bezierPathWithOvalInRect_(AK.NSMakeRect(-14, 36, 44, 44))
        AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.65, 0.55, 0.98, 0.28).set()
        halo.fill()
        # pointer (tip at (8, 62))
        path = AK.NSBezierPath.bezierPath()
        path.moveToPoint_(AK.NSMakePoint(8, 62))
        path.lineToPoint_(AK.NSMakePoint(10.5, 36))
        path.lineToPoint_(AK.NSMakePoint(16.5, 43.5))
        path.lineToPoint_(AK.NSMakePoint(27, 42.5))
        path.closePath()
        path.setLineJoinStyle_(AK.NSLineJoinStyleRound)
        shadow = AK.NSShadow.alloc().init()
        shadow.setShadowColor_(AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.55, 0.36, 0.96, 0.95))
        shadow.setShadowBlurRadius_(8)
        shadow.setShadowOffset_(AK.NSMakeSize(0, 0))
        AK.NSGraphicsContext.saveGraphicsState()
        shadow.set()
        grad = AK.NSGradient.alloc().initWithStartingColor_endingColor_(
            AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.77, 0.71, 0.99, 1.0),
            AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.31, 0.27, 0.90, 1.0))
        grad.drawInBezierPath_angle_(path, -60)
        AK.NSGraphicsContext.restoreGraphicsState()
        AK.NSColor.whiteColor().set()
        path.setLineWidth_(1.5)
        path.stroke()
        # label pill
        if self._label:
            attrs = {AK.NSFontAttributeName: AK.NSFont.systemFontOfSize_weight_(12.5, AK.NSFontWeightMedium),
                     AK.NSForegroundColorAttributeName: AK.NSColor.colorWithCalibratedWhite_alpha_(0.98, 1.0)}
            text = AK.NSString.stringWithString_(self._label[:48])
            size = text.sizeWithAttributes_(attrs)
            box = AK.NSMakeRect(30, 8, min(size.width + 22, 305), 26)
            pill = AK.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(box, 13, 13)
            AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.30, 0.13, 0.58, 0.93).set()
            pill.fill()
            AK.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.77, 0.71, 0.99, 0.5).set()
            pill.setLineWidth_(1)
            pill.stroke()
            text.drawAtPoint_withAttributes_(AK.NSMakePoint(41, 13), attrs)
