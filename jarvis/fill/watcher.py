"""The form watcher: notices a fillable form in the browser you're using and offers the big button.

    FormWatcher(button=None, ax=None).start() / .stop()       (the engine attaches it, like Double Tap)
    scan_window(a, win) -> {"fields", "url"}                  one bounded AX walk (unit-tested on fake trees)
    current() -> dict | None                                  what is detected right now (for the API)
    last_for(app) -> dict | None                              the last form seen in that browser (≤ 10 min)

Every ~1.5 s, on a background thread, when the frontmost app is a browser (by bundle id) and
`fill.enabled` is on and no Take Over is running: read the focused window's accessibility tree —
bounded by node count, wall time and a short AX messaging timeout; Chromium browsers get
AXManualAccessibility so their web content is exposed — and classify its empty text fields
(fields.classify_field). Field VALUES are only ever reduced to "empty or not" and never stored;
nothing about the page is logged. Results go to the floating button (button.FillButton) on the
main thread; the button hides as soon as another app comes to the front, the form goes away, the
page changes or you dismiss it for that page (window title + host).
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from urllib.parse import urlparse

from .fields import classify_field, detect_form

log = logging.getLogger("jarvis.fill")

BROWSERS = {
    "com.apple.safari": "Safari", "com.apple.safaritechnologypreview": "Safari Technology Preview",
    "com.google.chrome": "Google Chrome", "com.google.chrome.beta": "Google Chrome Beta",
    "com.google.chrome.dev": "Google Chrome Dev", "com.google.chrome.canary": "Google Chrome Canary",
    "company.thebrowser.browser": "Arc", "com.brave.browser": "Brave Browser",
    "com.brave.browser.beta": "Brave Browser Beta", "com.brave.browser.nightly": "Brave Browser Nightly",
    "com.microsoft.edgemac": "Microsoft Edge", "com.microsoft.edgemac.beta": "Microsoft Edge Beta",
    "com.microsoft.edgemac.dev": "Microsoft Edge Dev", "com.microsoft.edgemac.canary": "Microsoft Edge Canary",
    "org.mozilla.firefox": "Firefox", "org.mozilla.firefoxdeveloperedition": "Firefox Developer Edition",
    "org.mozilla.nightly": "Firefox Nightly", "com.kagi.kagimacos": "Orion", "com.kagi.kagimacos.rc": "Orion RC",
    "com.vivaldi.vivaldi": "Vivaldi", "org.chromium.chromium": "Chromium",
}
CHROMIUM = ("com.google.chrome", "company.thebrowser.", "com.brave.browser", "com.microsoft.edgemac", "com.vivaldi.",
            "org.chromium.")
FIELD_ROLES = {"AXTextField", "AXComboBox", "AXSecureTextField"}
LEAF_ROLES = {"AXStaticText", "AXImage", "AXButton", "AXLink", "AXHeading", "AXCheckBox", "AXRadioButton",
              "AXPopUpButton", "AXMenuButton", "AXTextArea", "AXSlider", "AXProgressIndicator"}
SKIP_ROLES = {"AXToolbar", "AXMenuBar", "AXMenu", "AXTabGroup"}
INTERVAL_S = 1.5
FULL_RESCAN_S = 5.0
MAX_NODES = 1800
BUDGET_S = 0.7
AX_TIMEOUT_S = 0.3
LAST_TTL_S = 600


def is_browser(bundle_id: str | None) -> bool:
    return (bundle_id or "").lower() in BROWSERS


def browser_name(bundle_id: str | None, fallback: str | None = None) -> str:
    return fallback or BROWSERS.get((bundle_id or "").lower(), "the browser")


def is_browser_name(name: str | None) -> bool:
    n = " ".join(str(name or "").lower().split()).removesuffix(".app")
    names = {v.lower() for v in BROWSERS.values()} | {"chrome", "edge", "brave", "chromium"}
    return bool(n) and (n in names or n in BROWSERS)


def host_of(url) -> str:
    if url is None:
        return ""
    try:
        if hasattr(url, "absoluteString"):
            url = url.absoluteString()
        h = urlparse(str(url)).hostname or ""
        return h.lower().rstrip(".")
    except Exception:  # noqa: BLE001
        return ""


def _str(v, limit: int = 120) -> str:
    if v is None:
        return ""
    try:
        s = str(v) if not hasattr(v, "string") else str(v.string())
    except Exception:  # noqa: BLE001
        return ""
    return " ".join(s.split())[:limit]


def _frame(a, el):
    pos, size = a.attr(el, "AXPosition"), a.attr(el, "AXSize")
    try:
        if pos is not None and size is not None:
            return (float(pos[0]), float(pos[1]), float(size[0]), float(size[1]))
    except (TypeError, IndexError, ValueError):
        pass
    return None


def _overlaps(f, w) -> bool:
    if f is None:
        return True          # unknown position: trust the browser
    if f[2] < 3 or f[3] < 3:
        return False
    if w is None:
        return True
    return f[0] < w[0] + w[2] and f[0] + f[2] > w[0] and f[1] < w[1] + w[3] and f[1] + f[3] > w[1]


def describe_field(a, el, role: str, win_frame=None) -> dict | None:
    """One text field → {kind, label, empty, visible, frame, secure}. The value is only tested for emptiness."""
    subrole = _str(a.attr(el, "AXSubrole"), 40)
    if subrole == "AXSearchField":
        return None
    if a.attr(el, "AXEnabled") is False:
        return None
    secure = role == "AXSecureTextField" or subrole == "AXSecureTextField"
    label = _str(a.attr(el, "AXTitle")) or _str(a.attr(el, "AXDescription"))
    if not label:
        tui = a.attr(el, "AXTitleUIElement")
        if tui is not None:
            label = _str(a.attr(tui, "AXValue")) or _str(a.attr(tui, "AXTitle"))
    placeholder = _str(a.attr(el, "AXPlaceholderValue"))
    ident = _str(a.attr(el, "AXDOMIdentifier"), 60)
    v = a.attr(el, "AXValue")
    empty = not (isinstance(v, str) and v.strip()) and not (v is not None and not isinstance(v, str) and _str(v))
    del v                                                     # never kept
    frame = _frame(a, el)
    kind = classify_field(label, placeholder, "AXSecureTextField" if secure else role, None, ident)
    return {"kind": kind, "label": label or placeholder, "empty": empty, "visible": _overlaps(frame, win_frame),
            "frame": frame, "secure": secure}


def scan_window(a, win, max_nodes: int = MAX_NODES, budget_s: float = BUDGET_S) -> dict:
    """Breadth-first over the window, into its web area(s), collecting text fields (bounded)."""
    out = {"fields": [], "url": None, "web": False, "elements": [], "truncated": False}
    if win is None:
        return out
    win_frame = _frame(a, win)
    q = deque([(win, 0, False)])
    seen = 0
    deadline = time.monotonic() + budget_s
    while q:
        if seen >= max_nodes or time.monotonic() > deadline:
            out["truncated"] = True
            break
        el, depth, inweb = q.popleft()
        seen += 1
        role = _str(a.attr(el, "AXRole"), 40)
        if role == "AXWebArea":
            inweb = True
            out["web"] = True
            if out["url"] is None:
                out["url"] = a.attr(el, "AXURL")
        if inweb and role in FIELD_ROLES:
            f = describe_field(a, el, role, win_frame)
            if f is not None:
                out["fields"].append(f)
                out["elements"].append(el)
            continue
        if role in LEAF_ROLES or role in SKIP_ROLES or depth > 45:
            continue
        kids = a.attr(el, "AXChildren") or []
        try:
            kids = list(kids)[:400]
        except TypeError:
            kids = []
        q.extend((k, depth + 1, inweb) for k in kids)
    return out


BROWSER_CHROME = 128.0   # tabs + toolbar + bookmarks bar: the page starts about this far below the window top


def button_origin(win_frame, size, primary_height: float, margin: float = 22.0) -> tuple[float, float]:
    """Top-right of the page area (just under the browser's toolbar), in AX top-left coordinates → an AppKit
    (bottom-left) origin. Not the bottom-right: that is where Pay / Submit buttons and chat widgets live."""
    x, y, w, h = win_frame
    bw, bh = size
    left = x + max(margin, w - bw - margin)
    top_ax = y + min(BROWSER_CHROME + 12.0, max(margin, h - bh - margin))
    return left, primary_height - top_ax - bh


# ---------------------------------------------------------------- shared state (API reads it)

_lock = threading.Lock()
_current: dict | None = None
_last: dict[str, dict] = {}
_dismissed: set[str] = set()


def _public(st: dict | None) -> dict | None:
    return dict(st) if st else None


def current() -> dict | None:
    with _lock:
        return _public(_current)


def last_for(app: str | None) -> dict | None:
    """The last form seen in this browser (by name or bundle id), if it was in the last 10 minutes."""
    if not app:
        return None
    a = " ".join(str(app).lower().split())
    with _lock:
        for k, st in _last.items():
            if a in (k, (st.get("app") or "").lower()) and time.time() - st.get("ts", 0) < LAST_TTL_S:
                return dict(st)
    return None


def _set(st: dict | None) -> None:
    global _current
    with _lock:
        _current = st
        if st:
            _last[(st.get("bundle_id") or st.get("app") or "").lower()] = st


def page_key(st: dict) -> str:
    return f"{(st.get('bundle_id') or '').lower()}|{st.get('host') or ''}|{st.get('title') or ''}"


def dismiss(st: dict | None = None) -> None:
    st = st or current()
    if st:
        with _lock:
            _dismissed.add(page_key(st))
            _dismissed.add(f"{(st.get('bundle_id') or '').lower()}||{st.get('title') or ''}")


def is_dismissed(st: dict) -> bool:
    with _lock:
        return page_key(st) in _dismissed or f"{(st.get('bundle_id') or '').lower()}||{st.get('title') or ''}" in \
            _dismissed


def clear() -> None:
    """Tests / detach."""
    global _current
    with _lock:
        _current = None
        _last.clear()
        _dismissed.clear()


def status() -> dict:
    """/api/status → fill (counts and kinds only: no labels, titles or values)."""
    from .. import config
    s = config.load_settings().get("fill", {})
    st = current()
    out = {"enabled": bool(s.get("enabled", True)), "button": bool(s.get("button", True)),
           "form_detected": bool(st), "app": st.get("app") if st else None,
           "fields": {"count": st["count"], "kinds": dict(st["kinds"])} if st else {"count": 0, "kinds": {}}}
    if st:
        out["card"] = bool(st.get("has_card"))
        out["cvc"] = bool(st.get("has_cvc"))
        out["dismissed"] = is_dismissed(st)
    return out


# ---------------------------------------------------------------- the watcher

class FormWatcher:
    def __init__(self, button=None, ax=None, interval: float = INTERVAL_S, on_fill=None):
        self.button = button                  # FillButton (main-thread UI) or None (headless)
        self.ax = ax
        self.interval = interval
        self.on_fill = on_fill
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._enabled_pids: set[int] = set()
        self._key = None
        self._elements: list = []
        self._fields: list[dict] = []
        self._meta: dict = {}
        self._full_at = 0.0
        self._observer = None
        self.error: str | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> "FormWatcher":
        if self.ax is None:
            from ..doubletap.axutil import AX
            self.ax = AX(timeout=AX_TIMEOUT_S)
        try:
            import ApplicationServices as AS
            AS.AXUIElementSetMessagingTimeout(AS.AXUIElementCreateSystemWide(), 1.0)
        except Exception:  # noqa: BLE001
            pass
        self._watch_activation()
        self._thread = threading.Thread(target=self._run, name="jarvis-fill-watch", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._hide()
        if self._observer is not None:
            try:
                from AppKit import NSWorkspace
                NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(self._observer)
            except Exception:  # noqa: BLE001
                pass
            self._observer = None
        _set(None)

    detach = stop

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def _watch_activation(self) -> None:
        """Hide the button the moment another app comes to the front (main-thread notification)."""
        try:
            from AppKit import NSWorkspace, NSWorkspaceDidActivateApplicationNotification
            from Foundation import NSOperationQueue

            def on_activate(note):
                try:
                    app = note.userInfo().get("NSWorkspaceApplicationKey")
                    bid = str(app.bundleIdentifier() or "") if app is not None else ""
                    if not is_browser(bid):
                        if self.button is not None:
                            self.button.hide_now()
                        _set(None)
                        self._key = None
                except Exception:  # noqa: BLE001
                    pass
            self._observer = NSWorkspace.sharedWorkspace().notificationCenter() \
                .addObserverForName_object_queue_usingBlock_(NSWorkspaceDidActivateApplicationNotification, None,
                                                            NSOperationQueue.mainQueue(), on_activate)
        except Exception as e:  # noqa: BLE001
            log.info("fill: no activation notifications (%s)", e)

    # ------------------------------------------------------------ loop
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001  never die; never log page content
                log.info("fill watcher tick failed: %s", type(e).__name__)
            self._stop.wait(self.interval)

    def _settings(self) -> dict:
        try:
            from .. import config
            return config.load_settings().get("fill", {})
        except Exception:  # noqa: BLE001
            return {"enabled": True, "button": True}

    def _takeover_active(self) -> bool:
        try:
            from ..agent import runner
            return runner.active_takeover() is not None
        except Exception:  # noqa: BLE001
            return False

    def _idle(self) -> None:
        self._key = None
        self._elements, self._fields = [], []
        _set(None)
        self._hide()

    def tick(self) -> dict | None:
        """One look at the front browser window. Returns the detection (or None)."""
        s = self._settings()
        if not s.get("enabled", True) or self._takeover_active():
            self._idle()
            return None
        a = self.ax
        front = a.frontmost() or {}
        bid = (front.get("bundle_id") or "").lower()
        pid = front.get("pid")
        if not pid or not is_browser(bid):
            self._idle()
            return None
        app_el = a.app_element(pid)
        if app_el is None:
            self._idle()
            return None
        self._expose_web(pid, bid, app_el)
        win = a.attr(app_el, "AXFocusedWindow") or a.attr(app_el, "AXMainWindow")
        if win is None:
            self._idle()
            return None
        title = _str(a.attr(win, "AXTitle"), 160)
        key = (pid, title)
        now = time.monotonic()
        if key != self._key or now - self._full_at > FULL_RESCAN_S or not self._elements:
            scan = scan_window(a, win)
            self._key, self._full_at = key, now
            self._elements, self._fields = scan["elements"], scan["fields"]
            self._meta = {"host": host_of(scan["url"]), "win_frame": _frame(a, win)}
        else:
            self._refresh_values()
            self._meta["win_frame"] = _frame(a, win) or self._meta.get("win_frame")
        form = detect_form(self._fields)
        if not form:
            _set(None)
            self._hide()
            return None
        st = {"app": browser_name(bid, front.get("name")), "bundle_id": bid, "pid": pid, "title": title,
              "host": self._meta.get("host") or "", "win_frame": self._meta.get("win_frame"),
              "ts": time.time(), **form}
        _set(st)
        if s.get("button", True) and not is_dismissed(st) and self.button is not None:
            self.button.show(st)
        else:
            self._hide()
        return st

    def _refresh_values(self) -> None:
        """Cheap re-check between full scans: which known fields are still there and still empty."""
        a = self.ax
        keep_el, keep_f = [], []
        for el, f in zip(self._elements, self._fields):
            if a.attr(el, "AXRole") is None:      # gone
                continue
            v = a.attr(el, "AXValue")
            f = dict(f, empty=not (isinstance(v, str) and v.strip()))
            del v
            keep_el.append(el)
            keep_f.append(f)
        self._elements, self._fields = keep_el, keep_f

    def _expose_web(self, pid: int, bid: str, app_el) -> None:
        """Chromium only builds its web accessibility tree when asked (AXManualAccessibility)."""
        if pid in self._enabled_pids or not bid.startswith(CHROMIUM):
            return
        self._enabled_pids.add(pid)
        if not self.ax.set_attr(app_el, "AXManualAccessibility", True):
            self.ax.set_attr(app_el, "AXEnhancedUserInterface", True)

    def _hide(self) -> None:
        if self.button is not None:
            try:
                self.button.hide()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ the button's callbacks (main thread)
    def clicked_fill(self, st: dict) -> None:
        self._hide()
        cb = self.on_fill

        def run():
            try:
                if cb is not None:
                    cb(st)
                else:
                    from .flow import start_fill_from_state
                    start_fill_from_state(st)
            except Exception as e:  # noqa: BLE001
                log.info("fill: couldn't start (%s)", e)
                if self.button is not None:
                    self.button.flash_error(str(e)[:120])
            finally:
                try:
                    from .. import db
                    db.reset_thread_connection()
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=run, name="jarvis-fill-start", daemon=True).start()

    def clicked_dismiss(self, st: dict) -> None:
        dismiss(st)
        self._hide()
