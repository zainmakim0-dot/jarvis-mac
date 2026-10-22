"""A small adapter over the macOS Accessibility API.

Everything in Double Tap that touches AX goes through an `AX` object, so tests can swap in a
fake (`set_adapter(FakeAX(...))`). Values come back as plain Python: str, int, bool, lists of
elements, (location, length) tuples for ranges and (x, y, w, h) tuples for rects (screen
coordinates, top-left origin, as AX reports them). Every call is bounded by a messaging timeout
and never raises: failures return None / False.
"""
from __future__ import annotations

import time

AX_TIMEOUT_S = 0.35          # per AX message; some apps hang on AX calls


class AX:
    """Real implementation (pyobjc ApplicationServices + AppKit)."""

    def __init__(self, timeout: float = AX_TIMEOUT_S):
        self.timeout = timeout

    # ------------------------------------------------------------ process / app
    def trusted(self, prompt: bool = False) -> bool:
        try:
            from ApplicationServices import AXIsProcessTrusted, AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
            if prompt:
                return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}))
            return bool(AXIsProcessTrusted())
        except Exception:
            return False

    def frontmost(self) -> dict:
        """{pid, name, bundle_id} of the frontmost application (no AX needed)."""
        try:
            from AppKit import NSWorkspace
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            if app is None:
                return {}
            return {"pid": int(app.processIdentifier()), "name": str(app.localizedName() or ""),
                    "bundle_id": str(app.bundleIdentifier() or "")}
        except Exception:
            return {}

    def app_info(self, pid: int) -> dict:
        """{pid, name, bundle_id} for a running app by pid."""
        try:
            from AppKit import NSRunningApplication
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is None:
                return {}
            return {"pid": int(pid), "name": str(app.localizedName() or ""), "bundle_id": str(app.bundleIdentifier() or "")}
        except Exception:
            return {}

    def app_element(self, pid: int):
        try:
            from ApplicationServices import AXUIElementCreateApplication, AXUIElementSetMessagingTimeout
            el = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(el, self.timeout)
            return el
        except Exception:
            return None

    # ------------------------------------------------------------ attributes
    def attr(self, el, name: str):
        if el is None:
            return None
        try:
            from ApplicationServices import AXUIElementCopyAttributeValue
            err, v = AXUIElementCopyAttributeValue(el, name, None)
            if err != 0:
                return None
            return self._py(v)
        except Exception:
            return None

    def attr_names(self, el) -> list[str]:
        if el is None:
            return []
        try:
            from ApplicationServices import AXUIElementCopyAttributeNames
            err, names = AXUIElementCopyAttributeNames(el, None)
            return [str(n) for n in (names or [])] if err == 0 else []
        except Exception:
            return []

    def param_attr(self, el, name: str, param):
        """Parameterized attribute. `param` is a (loc, len) tuple for range-based attributes."""
        if el is None:
            return None
        try:
            from ApplicationServices import (AXUIElementCopyParameterizedAttributeValue, AXValueCreate,
                                             kAXValueCFRangeType)
            p = AXValueCreate(kAXValueCFRangeType, tuple(param)) if isinstance(param, tuple) else param
            err, v = AXUIElementCopyParameterizedAttributeValue(el, name, p, None)
            if err != 0:
                return None
            return self._py(v)
        except Exception:
            return None

    def settable(self, el, name: str) -> bool:
        try:
            from ApplicationServices import AXUIElementIsAttributeSettable
            err, ok = AXUIElementIsAttributeSettable(el, name, None)
            return err == 0 and bool(ok)
        except Exception:
            return False

    def set_attr(self, el, name: str, value) -> bool:
        if el is None:
            return False
        try:
            from ApplicationServices import AXUIElementSetAttributeValue, AXValueCreate, kAXValueCFRangeType
            v = AXValueCreate(kAXValueCFRangeType, value) if isinstance(value, tuple) else value
            return AXUIElementSetAttributeValue(el, name, v) == 0
        except Exception:
            return False

    def pid_of(self, el) -> int | None:
        try:
            from ApplicationServices import AXUIElementGetPid
            err, pid = AXUIElementGetPid(el, None)
            return int(pid) if err == 0 else None
        except Exception:
            return None

    # ------------------------------------------------------------ conversion
    def _py(self, v):
        if v is None:
            return None
        try:
            from ApplicationServices import (AXValueGetType, AXValueGetValue, AXValueGetTypeID, kAXValueCFRangeType,
                                             kAXValueCGPointType, kAXValueCGRectType, kAXValueCGSizeType)
            from CoreFoundation import CFGetTypeID
            if CFGetTypeID(v) == AXValueGetTypeID():
                t = AXValueGetType(v)
                ok, val = AXValueGetValue(v, t, None)
                if not ok:
                    return None
                if t == kAXValueCFRangeType:
                    return (int(val[0]), int(val[1]))
                if t == kAXValueCGRectType:
                    return (float(val.origin.x), float(val.origin.y), float(val.size.width), float(val.size.height))
                if t == kAXValueCGPointType:
                    return (float(val.x), float(val.y))
                if t == kAXValueCGSizeType:
                    return (float(val.width), float(val.height))
                return val
        except Exception:
            pass
        if isinstance(v, (str, bool, int, float)):
            return v
        try:
            from Foundation import NSAttributedString, NSArray, NSString, NSNumber
            if isinstance(v, NSAttributedString):
                return str(v.string())
            if isinstance(v, NSString):
                return str(v)
            if isinstance(v, NSNumber):
                return v.intValue() if v.objCType() in (b"i", b"q", b"l", b"s", b"c") else float(v)
            if isinstance(v, NSArray) or isinstance(v, (list, tuple)):
                return list(v)
        except Exception:
            pass
        return v


_adapter: AX | None = None


def ax() -> AX:
    global _adapter
    if _adapter is None:
        _adapter = AX()
    return _adapter


def set_adapter(a) -> None:
    """Tests: install a fake adapter (None restores the real one)."""
    global _adapter
    _adapter = a


# ---------------------------------------------------------------- tree helpers (adapter-agnostic)

def walk(a, root, max_nodes: int = 400, max_depth: int = 14, budget_s: float = 1.0):
    """Breadth-first over AXChildren, bounded by node count, depth and wall time."""
    if root is None:
        return
    deadline = time.monotonic() + budget_s
    queue = [(root, 0)]
    seen = 0
    while queue and seen < max_nodes and time.monotonic() < deadline:
        el, d = queue.pop(0)
        seen += 1
        yield el, d
        if d >= max_depth:
            continue
        kids = a.attr(el, "AXChildren") or []
        queue.extend((k, d + 1) for k in kids[:200])


def text_of(a, el, max_chars: int = 20000) -> str:
    """Best-effort full text of an element: AXValue, else AXStringForRange over the char count."""
    v = a.attr(el, "AXValue")
    if isinstance(v, str) and v:
        return v[-max_chars:]
    n = a.attr(el, "AXNumberOfCharacters")
    if isinstance(n, int) and n > 0:
        s = a.param_attr(el, "AXStringForRange", (0, min(n, max_chars)))
        if isinstance(s, str) and s:
            return s
    return ""


def static_text(a, root, max_chars: int = 6000, max_nodes: int = 600) -> str:
    """Concatenate visible static texts under `root` (used for web areas and transcripts)."""
    parts: list[str] = []
    total = 0
    for el, _ in walk(a, root, max_nodes=max_nodes, max_depth=30, budget_s=1.2):
        role = a.attr(el, "AXRole")
        if role in ("AXStaticText", "AXTextArea", "AXTextField"):
            v = a.attr(el, "AXValue")
            if isinstance(v, str) and v.strip():
                parts.append(v.strip())
                total += len(v)
                if total > max_chars * 2:
                    break
    return "\n".join(parts)[-max_chars:]
