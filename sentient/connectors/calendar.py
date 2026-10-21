"""Calendar events via EventKit (pyobjc), falling back to JXA on Calendar.app.

Reads events from now-lookback to now+60 days. Needs Calendars permission (EventKit) or
Automation → Calendar (fallback). Each occurrence of a repeating event is its own Item.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Callable, Iterator

from .. import config, store
from . import Connector
from ._util import ScriptError, host_app, run_jxa, tidy

AHEAD_DAYS = 60
RESCAN_DAYS = 14          # later runs re-read from (last run - 14d) so recent edits are caught
JXA_TIMEOUT = 120
MAX_EVENTS = 5000
SOURCE: Callable[[float, float], list[dict]] | None = None   # tests swap in a fake event source

# EKAuthorizationStatus
NOT_DETERMINED, RESTRICTED, DENIED, AUTHORIZED, WRITE_ONLY = 0, 1, 2, 3, 4
STATUS_TEXT = {NOT_DETERMINED: "not asked yet", RESTRICTED: "restricted by policy", DENIED: "denied",
               AUTHORIZED: "granted", WRITE_ONLY: "add-only (needs full access)"}


def _strip_mailto(s: str | None) -> str:
    s = (s or "").strip()
    return s[7:] if s.lower().startswith("mailto:") else s


def eventkit_status() -> int | None:
    try:
        import EventKit
        return int(EventKit.EKEventStore.authorizationStatusForEntityType_(EventKit.EKEntityTypeEvent))
    except Exception:  # noqa: BLE001
        return None


def _request_eventkit_access(store_, timeout: float = 60.0) -> bool:
    """Ask for full calendar access (shows the system prompt once). Spins the run loop so
    the completion handler can fire on the main thread."""
    done = threading.Event()
    result = {"ok": False}

    def handler(granted, error):
        result["ok"] = bool(granted)
        done.set()
    try:
        if hasattr(store_, "requestFullAccessToEventsWithCompletion_"):
            store_.requestFullAccessToEventsWithCompletion_(handler)
        else:
            import EventKit
            store_.requestAccessToEntityType_completion_(EventKit.EKEntityTypeEvent, handler)
    except Exception:  # noqa: BLE001
        return False
    try:
        from Foundation import NSDate, NSRunLoop
        end = time.time() + timeout
        while not done.is_set() and time.time() < end:
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
    except Exception:  # noqa: BLE001
        done.wait(timeout)
    return result["ok"]


JXA_SCRIPT = r"""
function run(argv) {
  const start = new Date(Number(argv[0]) * 1000), end = new Date(Number(argv[1]) * 1000);
  const limit = Number(argv[2]);
  const Cal = Application('Calendar');
  const out = [];
  for (const cal of Cal.calendars()) {
    let calName = ''; try { calName = cal.name(); } catch (e) {}
    let evs;
    try { evs = cal.events.whose({_and: [{startDate: {_greaterThan: start}}, {startDate: {_lessThan: end}}]})(); }
    catch (e) { continue; }
    for (const ev of evs) {
      if (out.length >= limit) break;
      try {
        const atts = [];
        try { for (const a of ev.attendees()) { atts.push({name: a.displayName(), email: a.email()}); } } catch (e) {}
        let url = null; try { url = ev.url(); } catch (e) {}
        out.push({uid: ev.uid(), title: ev.summary(), start: ev.startDate().getTime() / 1000,
                  end: ev.endDate() ? ev.endDate().getTime() / 1000 : null, location: ev.location(),
                  notes: ev.description(), all_day: ev.alldayEvent(), calendar: calName, url: url,
                  attendees: atts});
      } catch (e) {}
    }
  }
  return JSON.stringify(out);
}
"""


class CalendarConnector(Connector):
    name = "calendar"

    def __init__(self, source: Callable[[float, float], list[dict]] | None = None,
                 use_eventkit: bool = True, use_jxa: bool = True, request_access: bool = True) -> None:
        """`source(start, end) -> [event dict]` replaces EventKit/JXA (tests)."""
        super().__init__()
        self.source = source or SOURCE
        self.use_eventkit = use_eventkit
        self.use_jxa = use_jxa
        self.request_access = request_access
        self._mode: str | None = None
        self._ek_store = None

    # ------------------------------------------------------------ access
    def _eventkit_ready(self) -> tuple[bool, str]:
        if not self.use_eventkit:
            return False, "EventKit disabled"
        try:
            import EventKit
        except Exception as e:  # noqa: BLE001
            return False, f"EventKit unavailable ({e})"
        status = eventkit_status()
        if status == NOT_DETERMINED and self.request_access:
            self._ek_store = EventKit.EKEventStore.alloc().init()
            _request_eventkit_access(self._ek_store)
            status = eventkit_status()
        if status == AUTHORIZED:
            if self._ek_store is None:
                self._ek_store = EventKit.EKEventStore.alloc().init()
            return True, "ok"
        return False, (f"Calendar access is {STATUS_TEXT.get(status, status)} — allow {host_app()} in "
                       "System Settings › Privacy & Security › Calendars (Full Access)")

    def check(self) -> tuple[bool, str]:
        if self.source is not None:
            self._mode = "source"
            return True, "ok"
        ok, ek_reason = self._eventkit_ready()
        if ok:
            self._mode = "eventkit"
            return True, "ok"
        if self.use_jxa:
            try:
                run_jxa("Application('Calendar').calendars.length", 30, "Calendar")
                self._mode = "jxa"
                return True, "ok (via Calendar.app; grant Calendars access for faster, fuller reads)"
            except ScriptError as e:
                return False, f"{ek_reason}; fallback via Calendar.app also failed: {e.reason}"
        return False, ek_reason

    # ------------------------------------------------------------ fetch
    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        now = config.now()
        start = since
        if cursor:
            try:
                start = max(since, float(cursor) - RESCAN_DAYS * 86400)
            except ValueError:
                pass
        end = now + AHEAD_DAYS * 86400
        if self._mode is None:
            ok, reason = self.check()
            if not ok:
                raise RuntimeError(reason)
        if self._mode == "source":
            events = self.source(start, end)
        elif self._mode == "eventkit":
            events = self._eventkit_events(start, end)
        else:
            events = self._jxa_events(start, end)
        for ev in events:
            try:
                item = self._item(ev)
            except Exception:  # noqa: BLE001
                continue
            if item is not None:
                yield item
        self.new_cursor = repr(now)

    def _eventkit_events(self, start: float, end: float) -> Iterator[dict]:
        import objc
        from Foundation import NSDate
        st = self._ek_store
        # EventKit only searches ~4 years per predicate; we chunk by 180 days to be safe
        t = start
        n = 0
        while t < end and n < MAX_EVENTS:
            t2 = min(end, t + 180 * 86400)
            with objc.autorelease_pool():
                pred = st.predicateForEventsWithStartDate_endDate_calendars_(
                    NSDate.dateWithTimeIntervalSince1970_(t), NSDate.dateWithTimeIntervalSince1970_(t2), None)
                evs = st.eventsMatchingPredicate_(pred) or []
                batch = []
                for e in evs:
                    try:
                        batch.append(_ek_to_dict(e))
                    except Exception:  # noqa: BLE001
                        continue
            for d in batch:
                # an event spanning the chunk boundary shows up twice; keep it in the chunk it starts in
                if t <= d["start"] < t2 or (d["start"] < t and t == start):
                    n += 1
                    yield d
            t = t2

    def _jxa_events(self, start: float, end: float) -> list[dict]:
        out = run_jxa(JXA_SCRIPT, JXA_TIMEOUT, "Calendar", [repr(start), repr(end), str(MAX_EVENTS)])
        return json.loads(out.strip() or "[]")

    def _item(self, ev: dict) -> store.Item | None:
        start = float(ev["start"])
        title = (ev.get("title") or "").strip() or "(no title)"
        attendees = []
        for a in ev.get("attendees") or []:
            email = _strip_mailto(a.get("email"))
            name = (a.get("name") or "").strip()
            if name and name.lower().startswith("mailto:"):
                name = _strip_mailto(name)
            if email or name:
                attendees.append({"name": name or email, "email": email})
        location = (ev.get("location") or "").strip()
        notes = tidy(ev.get("notes") or "")
        parts = [notes] if notes else []
        if location:
            parts.append(f"Location: {location}")
        if attendees:
            parts.append("Attendees: " + ", ".join(
                f"{a['name']} <{a['email']}>" if a["email"] and a["name"] != a["email"] else (a["email"] or a["name"])
                for a in attendees))
        organizer = ev.get("organizer") or {}
        org_email = _strip_mailto(organizer.get("email")) if organizer else ""
        author = None
        if organizer and (organizer.get("name") or org_email):
            author = f"{organizer.get('name')} <{org_email}>" if organizer.get("name") and org_email \
                else (org_email or organizer.get("name"))
        uid = ev.get("uid") or ev.get("id") or f"{title}:{start}"
        meta = {"end": ev.get("end"), "location": location, "calendar": ev.get("calendar") or "",
                "attendees": attendees, "notes": notes, "all_day": bool(ev.get("all_day")), "url": ev.get("url")}
        if organizer:
            meta["organizer"] = {"name": organizer.get("name") or "", "email": org_email}
        return store.Item(source=self.name, ext_id=f"{uid}:{int(start)}", kind="event", title=title,
                          body="\n".join(parts), ts=start, author=author,
                          participants=[a["email"].lower() for a in attendees if a["email"]],
                          url=ev.get("url"), meta=meta)


def _ek_to_dict(e) -> dict:
    def s(x):
        return str(x) if x is not None else None
    atts = []
    for p in (e.attendees() or []):
        try:
            url = p.URL()
            atts.append({"name": s(p.name()) or "", "email": s(url.resourceSpecifier() if url else None) or ""})
        except Exception:  # noqa: BLE001
            continue
    org = None
    try:
        o = e.organizer()
        if o is not None:
            u = o.URL()
            org = {"name": s(o.name()) or "", "email": s(u.resourceSpecifier() if u else None) or ""}
    except Exception:  # noqa: BLE001
        org = None
    url = e.URL()
    cal = e.calendar()
    return {"uid": s(e.calendarItemExternalIdentifier()) or s(e.eventIdentifier()),
            "title": s(e.title()), "start": float(e.startDate().timeIntervalSince1970()),
            "end": float(e.endDate().timeIntervalSince1970()) if e.endDate() else None,
            "location": s(e.location()), "notes": s(e.notes()), "all_day": bool(e.isAllDay()),
            "calendar": s(cal.title()) if cal else "", "url": s(url.absoluteString()) if url else None,
            "attendees": atts, "organizer": org}
