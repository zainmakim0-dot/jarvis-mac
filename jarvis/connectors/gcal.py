"""Google Calendar, read from each calendar's private iCal address.

In Google Calendar on the web: Settings › (your calendar) › Integrate calendar › "Secret address in
iCal format". Paste it in Jarvis (Settings › Knowledge › Google Calendar) — it is stored only in
settings.json on this Mac, and Jarvis fetches it directly from Google over HTTPS. Nothing else is
sent anywhere, and no Google sign-in or cloud project is needed. Anyone with that address can read
the calendar, so treat it like a password.

Every run reads the whole feed (events from 30 days ago to 120 days ahead, recurring events
expanded), upserts them as kind "event" items in the same shape as the Apple Calendar connector,
and removes events in that window that were deleted or cancelled in Google.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Iterator
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from dateutil.rrule import rrule, rruleset, rrulestr

from .. import config, db, store
from . import Connector

PAST_DAYS = 30
AHEAD_DAYS = 120
MAX_INSTANCES = 2000          # per recurring event
MAX_TOTAL = 20000             # per feed
MAX_STEPS = 50_000            # occurrences walked per recurring event (from its DTSTART), kept or not
FEED_BUDGET_S = 10.0          # wall-clock per feed
GOOGLE_HOST = "calendar.google.com"


def _local() -> timezone | ZoneInfo:
    return datetime.now().astimezone().tzinfo  # type: ignore[return-value]


def unfold(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and out:
            out[-1] += raw[1:]
        elif raw:
            out.append(raw)
    return out


def parse_line(line: str) -> tuple[str, dict, str]:
    """'DTSTART;TZID=Europe/London:20261022T090000' → ('DTSTART', {'TZID': 'Europe/London'}, '2026…')."""
    head, _, value = _split_unquoted(line, ":")
    parts = _split_all_unquoted(head, ";")
    name = parts[0].upper()
    params = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        params[k.upper()] = v.strip('"')
    return name, params, value


def _split_unquoted(s: str, sep: str) -> tuple[str, str, str]:
    q = False
    for i, ch in enumerate(s):
        if ch == '"':
            q = not q
        elif ch == sep and not q:
            return s[:i], sep, s[i + 1:]
    return s, "", ""


def _split_all_unquoted(s: str, sep: str) -> list[str]:
    out, cur, q = [], "", False
    for ch in s:
        if ch == '"':
            q = not q
        if ch == sep and not q:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def unescape(v: str) -> str:
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def parse_dt(value: str, params: dict) -> tuple[datetime, bool]:
    """(aware datetime, all_day). All-day dates become local midnight."""
    v = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", v):
        d = datetime.strptime(v[:8], "%Y%m%d")
        return d.replace(tzinfo=_local()), True
    if v.endswith("Z"):
        return datetime.strptime(v[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc), False
    dt = datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
    tz = params.get("TZID")
    try:
        return dt.replace(tzinfo=ZoneInfo(tz) if tz else _local()), False
    except Exception:  # noqa: BLE001 — unknown TZID: treat as local time
        return dt.replace(tzinfo=_local()), False


def components(lines: list[str], kind: str = "VEVENT") -> tuple[list[list[tuple[str, dict, str]]], str]:
    """The VEVENT property lists, plus the calendar's display name."""
    events, cur, depth_other, calname = [], None, 0, ""
    for line in lines:
        name, params, value = parse_line(line)
        if name == "BEGIN":
            if value.upper() == kind and cur is None:
                cur = []
            elif cur is not None:
                depth_other += 1      # VALARM etc. inside an event: skip its properties
            continue
        if name == "END":
            if cur is not None and depth_other:
                depth_other -= 1
            elif cur is not None and value.upper() == kind:
                events.append(cur)
                cur = None
            continue
        if cur is not None and not depth_other:
            cur.append((name, params, value))
        elif cur is None and name == "X-WR-CALNAME":
            calname = unescape(value)
    return events, calname


def _attendee(params: dict, value: str) -> dict:
    email = re.sub(r"^mailto:", "", value.strip(), flags=re.I)
    return {"name": unescape(params.get("CN", "")) or email, "email": email if "@" in email else ""}


def expand(events: list[list[tuple[str, dict, str]]], start: datetime, end: datetime,
           info: dict | None = None) -> list[dict]:
    """Concrete event instances in [start, end): recurring events expanded, overrides and cancellations applied.
    Bounded work: each rule is clamped to the window, MAX_STEPS per event, FEED_BUDGET_S per feed. What was
    cut short is reported so the caller doesn't treat missing events as deleted: info["truncated_uids"]
    (those events only) and info["truncated"] (the whole feed: budget exhausted)."""
    import time as _time
    info = info if info is not None else {}
    deadline = _time.monotonic() + FEED_BUDGET_S
    masters: dict[str, dict] = {}
    overrides: dict[tuple[str, float], dict] = {}
    for props in events:
        ev: dict = {"attendees": [], "exdates": [], "rrule": None, "rdates": []}
        for name, params, value in props:
            if name == "UID":
                ev["uid"] = value.strip()
            elif name == "SUMMARY":
                ev["title"] = unescape(value).strip()
            elif name == "DESCRIPTION":
                ev["notes"] = unescape(value).strip()
            elif name == "LOCATION":
                ev["location"] = unescape(value).strip()
            elif name == "STATUS":
                ev["status"] = value.strip().upper()
            elif name == "DTSTART":
                ev["start"], ev["all_day"] = parse_dt(value, params)
            elif name == "DTEND":
                ev["end"], _ = parse_dt(value, params)
            elif name == "DURATION":
                ev["duration"] = _duration(value)
            elif name == "RRULE":
                ev["rrule"] = value.strip()
            elif name == "RDATE":
                ev["rdates"] += [parse_dt(v, params)[0] for v in value.split(",") if v]
            elif name == "EXDATE":
                ev["exdates"] += [parse_dt(v, params)[0] for v in value.split(",") if v]
            elif name == "RECURRENCE-ID":
                ev["recurrence_id"], _ = parse_dt(value, params)
            elif name == "ATTENDEE":
                ev["attendees"].append(_attendee(params, value))
            elif name == "ORGANIZER":
                ev["organizer"] = _attendee(params, value)
            elif name == "URL":
                ev["url"] = value.strip()
        if "start" not in ev or "uid" not in ev:
            continue
        if "end" not in ev:
            ev["end"] = ev["start"] + (ev.get("duration") or (timedelta(days=1) if ev["all_day"] else timedelta(0)))
        if ev.get("recurrence_id") is not None:
            overrides[(ev["uid"], ev["recurrence_id"].timestamp())] = ev
        else:
            masters[ev["uid"]] = ev

    out: list[dict] = []
    cut = info.setdefault("truncated_uids", set())
    for uid, ev in masters.items():
        if _time.monotonic() > deadline:
            info["truncated"] = True
            break
        length = ev["end"] - ev["start"]
        if ev["rrule"]:
            info["recurring"] = info.get("recurring", 0) + 1
            if info["recurring"] > MAX_RECURRING:
                cut.add(uid)
                continue
            if re.search(r"FREQ=(SECONDLY|MINUTELY)", ev["rrule"], re.I) or impossible_rule(ev["rrule"]):
                continue                      # never produced by Google Calendar / can never match: dropped
            try:
                r = rrulestr(ev["rrule"], dtstart=ev["start"])
                if isinstance(r, rrule) and r._count is None:
                    # never search past the window (an impossible rule would otherwise scan to year 9999)
                    r = r.replace(until=min(r._until, end) if r._until else end)
                rs = rruleset()
                rs.rrule(r)
            except (ValueError, TypeError, AttributeError):
                cut.add(uid)
                continue
            for d in ev["rdates"]:
                rs.rdate(d)
            for d in ev["exdates"]:
                rs.exdate(d)
            # walk the occurrences from DTSTART with hard stops on work, kept instances and time
            starts = []
            lo = start - length
            for steps, s in enumerate(rs):
                if s >= end:
                    break
                if steps >= MAX_STEPS or len(starts) >= MAX_INSTANCES:
                    cut.add(uid)
                    break
                if _time.monotonic() > deadline:
                    info["truncated"] = True
                    break
                if s >= lo:
                    starts.append(s)
        else:
            starts = [ev["start"]] if ev["start"] < end and ev["start"] + length >= start else []
        for s in starts:
            if len(out) >= MAX_TOTAL:
                info["truncated"] = True
                break
            inst = overrides.pop((uid, s.timestamp()), None)
            e = dict(inst or ev, start=(inst or {}).get("start", s))
            if inst is None:
                e["end"] = s + length
            if e.get("status") == "CANCELLED":
                continue
            out.append(e)
    # overrides moved into the window from outside it (or whose master is missing)
    for (uid, _), inst in overrides.items():
        if inst.get("status") != "CANCELLED" and start <= inst["start"] < end:
            out.append(inst)
    return out


_MONTH_DAYS = {1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}


# The RRULE parts Google Calendar writes; anything else (BYYEARDAY, BYWEEKNO, BYHOUR...) is refused.
ALLOWED_RULE_PARTS = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTHDAY", "BYMONTH", "BYSETPOS", "WKST"}
MAX_RECURRING = 2000          # recurring events per feed


def impossible_rule(rule: str) -> bool:
    """Rules we won't expand: parts Google Calendar never writes, and BYMONTHDAY values no BYMONTH month has
    (dateutil only checks UNTIL when something matches, so such rules would scan to the year 9999)."""
    parts = dict(p.split("=", 1) for p in rule.upper().split(";") if "=" in p)
    if set(parts) - ALLOWED_RULE_PARTS:
        return True
    if "BYMONTHDAY" in parts:
        try:
            days = [int(d) for d in parts["BYMONTHDAY"].split(",") if d]
            months = [int(m) for m in parts.get("BYMONTH", "").split(",") if m] or list(range(1, 13))
        except ValueError:
            return True
        return not any(abs(d) <= _MONTH_DAYS.get(m, 0) and d != 0 for d in days for m in months)
    return False


def _duration(v: str) -> timedelta | None:
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", v.strip())
    if not m:
        return None
    sign, w, d, h, mi, s = m.groups()
    td = timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0), minutes=int(mi or 0), seconds=int(s or 0))
    return -td if sign == "-" else td


def valid_url(url: str) -> bool:
    """Only Google Calendar's own iCal feeds (https://calendar.google.com/calendar/ical/…/….ics)."""
    try:
        p = urlsplit((url or "").strip())
        port = p.port
    except ValueError:
        return False
    host = (p.hostname or "").lower().rstrip(".")
    return (p.scheme == "https" and host == GOOGLE_HOST and port in (None, 443) and not p.username
            and not p.password and p.path.startswith("/calendar/ical/") and p.path.endswith(".ics"))


class GoogleCalendarConnector(Connector):
    name = "google_calendar"

    def __init__(self, urls: list[str] | None = None, fetch=None) -> None:
        super().__init__()
        self._urls = urls
        self._fetch = fetch or self._http

    def urls(self) -> list[str]:
        if self._urls is not None:
            return self._urls
        cfg = config.load_settings().get("google_calendar") or {}
        return [u.strip() for u in cfg.get("ics_urls") or [] if u and u.strip()]

    def check(self) -> tuple[bool, str]:
        urls = self.urls()
        if not urls:
            return False, ("Add your Google Calendar's secret iCal address in Settings › Knowledge "
                           "(Google Calendar › Settings › Integrate calendar)")
        bad = [u for u in urls if not valid_url(u)]
        if bad:
            return False, ("That doesn't look like a Google Calendar iCal address (it should start with "
                           "https://calendar.google.com/calendar/ical/ and end in .ics)")
        return True, "ok"

    @staticmethod
    def _http(url: str) -> str:
        # Error messages never include the address: it is a secret, and errors end up in the status / activity log.
        if not valid_url(url):
            raise RuntimeError("That isn't a Google Calendar iCal address")
        try:
            r = httpx.get(url, timeout=30, follow_redirects=False, headers={"User-Agent": "Jarvis (local calendar sync)"})
        except httpx.TimeoutException:
            raise RuntimeError("Google Calendar didn't answer in time") from None
        except httpx.HTTPError as e:
            raise RuntimeError(f"Couldn't reach Google Calendar ({type(e).__name__})") from None
        if r.status_code in (401, 403, 404):
            raise RuntimeError("Google refused the calendar address (it may have been reset — copy the secret "
                               "address again)")
        if r.status_code != 200:
            raise RuntimeError(f"Google Calendar answered with HTTP {r.status_code}")
        return r.text

    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        now = datetime.now().astimezone()
        lo = (now - timedelta(days=PAST_DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
        hi = now + timedelta(days=AHEAD_DAYS)
        seen: set[str] = set()
        info: dict = {}
        for url in self.urls():
            text = self._fetch(url)
            if "BEGIN:VCALENDAR" not in text[:2000]:
                raise RuntimeError("The calendar address didn't return a calendar (check you copied the iCal address)")
            evs, calname = components(unfold(text))
            for ev in expand(evs, lo, hi, info):
                item = self._item(ev, calname or "Google Calendar")
                seen.add(item.ext_id)
                yield item
        if info.get("truncated"):
            # the feed wasn't read to the end, so "missing" doesn't mean "deleted": keep what we have
            store.log_activity("ingest", "Google Calendar: the calendar took too long to read in full; "
                               "nothing was removed this time")
            self.new_cursor = now.isoformat(timespec="seconds")
            return
        keep = info.get("truncated_uids") or set()
        if keep:
            store.log_activity("ingest", f"Google Calendar: {len(keep)} repeating event(s) were too large to read "
                               "in full; their existing entries were kept")
        # events in the window that disappeared from Google (deleted / cancelled / moved out)
        conn = db.get()
        stale = [r["ext_id"] for r in conn.execute(
            "SELECT ext_id FROM items WHERE source=? AND ts>=? AND ts<?", (self.name, lo.timestamp(), hi.timestamp()))
            if r["ext_id"] not in seen and r["ext_id"].rsplit(":", 1)[0] not in keep]
        for ext in stale:
            conn.execute("DELETE FROM items WHERE source=? AND ext_id=?", (self.name, ext))
        conn.commit()
        self.new_cursor = now.isoformat(timespec="seconds")

    def _item(self, ev: dict, calname: str) -> store.Item:
        start: datetime = ev["start"]
        end: datetime = ev["end"]
        title = ev.get("title") or "(no title)"
        location = ev.get("location") or ""
        notes = ev.get("notes") or ""
        attendees = [a for a in ev.get("attendees") or [] if a.get("email") or a.get("name")]
        parts = [notes] if notes else []
        if location:
            parts.append(f"Location: {location}")
        if attendees:
            parts.append("Attendees: " + ", ".join(
                f"{a['name']} <{a['email']}>" if a["email"] and a["name"] != a["email"] else (a["email"] or a["name"])
                for a in attendees))
        org = ev.get("organizer")
        author = None
        if org:
            author = f"{org['name']} <{org['email']}>" if org.get("email") and org.get("name") != org.get("email") \
                else (org.get("email") or org.get("name"))
        meta = {"end": end.timestamp(), "location": location, "calendar": calname, "attendees": attendees,
                "notes": notes, "all_day": bool(ev.get("all_day")), "url": ev.get("url")}
        if org:
            meta["organizer"] = org
        return store.Item(source=self.name, ext_id=f"{ev['uid']}:{int(start.timestamp())}", kind="event",
                          title=title, body="\n".join(parts), ts=start.timestamp(), author=author,
                          participants=[a["email"].lower() for a in attendees if a.get("email")],
                          url=ev.get("url"), meta=meta)
