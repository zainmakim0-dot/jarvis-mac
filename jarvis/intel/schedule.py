"""Your calendar as a schedule — works without attendee lists (one personal calendar, holidays, classes).

    events_on(day) -> [event item]                 that day's events, holiday duplicates merged, all-day first
    events_between(start_ts, end_ts) -> [event]    same, for a range
    conflicts(start_ts, end_ts) -> [(a, b)]        overlapping timed events
    early_start(day, before_h=8) -> event | None   first timed event of the day if it starts before 8:00
    tight(start_ts, end_ts, gap_min=15) -> [(a, b)]  back-to-back events at different places
    people_in_title(event) -> [entity]             people from your contacts the event title names
    fmt_event(ev, with_end=False) -> "6 PM–7:30 PM Gym · Location"
"""
from __future__ import annotations

import re
from datetime import date

from .. import store
from . import dates

DAY = 86400


def _meta(ev: dict) -> dict:
    return ev.get("meta") if isinstance(ev.get("meta"), dict) else {}


def _end(ev: dict) -> float:
    try:
        e = float(_meta(ev).get("end"))
        return e if e > ev["ts"] else ev["ts"] + 1800
    except (TypeError, ValueError):
        return ev["ts"] + 3600


def all_day(ev: dict) -> bool:
    return bool(_meta(ev).get("all_day"))


def _dedupe(evs: list[dict]) -> list[dict]:
    """Holiday calendars repeat each other ("Halloween" twice): one per title + start."""
    seen: dict = {}
    for ev in evs:
        k = (re.sub(r"\W+", " ", (ev.get("title") or "").lower()).strip(), dates.to_date(ev["ts"]) if all_day(ev)
             else int(ev["ts"] // 60))
        if k not in seen:
            seen[k] = ev
    out = list(seen.values())
    out.sort(key=lambda e: (not all_day(e), e["ts"], e["id"]))
    return out


def events_between(start: float, end: float) -> list[dict]:
    evs = [e for e in store.items_between(start, end, ["event"]) if (e.get("title") or "").strip()]
    return _dedupe(evs)


def events_on(day: date) -> list[dict]:
    a = dates.day_start(day)
    return events_between(a, a + DAY)


def timed(evs: list[dict]) -> list[dict]:
    return [e for e in evs if not all_day(e)]


def conflicts(start: float, end: float) -> list[tuple[dict, dict]]:
    evs = timed(events_between(start, end))
    out = []
    for i, a in enumerate(evs):
        for b in evs[i + 1:]:
            if b["ts"] >= _end(a):
                break
            if b["ts"] < _end(a) and a["ts"] < _end(b):
                out.append((a, b))
    return out


def early_start(day: date, before_h: int = 8) -> dict | None:
    evs = timed(events_on(day))
    if evs and dates.to_dt(evs[0]["ts"]).hour < before_h:
        return evs[0]
    return None


def _place(ev: dict) -> str:
    return re.sub(r"\s+", " ", str(_meta(ev).get("location") or "")).strip()


def tight(start: float, end: float, gap_min: int = 15) -> list[tuple[dict, dict]]:
    """Consecutive events at two different places with < gap_min minutes between them."""
    evs = timed(events_between(start, end))
    out = []
    for a, b in zip(evs, evs[1:]):
        pa, pb = _place(a), _place(b)
        if not pa or not pb or pa.lower() == pb.lower():
            continue
        if re.search(r"zoom|meet\.google|teams|webex|online|virtual|call|facetime|https?://", pa + " " + pb, re.I):
            continue
        gap = b["ts"] - _end(a)
        if 0 <= gap < gap_min * 60:
            out.append((a, b))
    return out


def fmt_event(ev: dict, with_end: bool = False) -> str:
    if all_day(ev):
        when = "All day"
    else:
        s = dates.to_dt(ev["ts"])
        when = dates.fmt_time(s)
        if with_end:
            when += f"–{dates.fmt_time(dates.to_dt(_end(ev)))}"
    line = f"{when} {ev.get('title') or ''}".strip()
    if _place(ev):
        line += f" · {_place(ev)}"
    return line


# ---------------------------------------------------------------- people named in event titles

_COMMON = {"gym", "soccer", "tutor", "class", "practice", "lunch", "dinner", "breakfast", "meeting", "call", "school",
           "work", "game", "party", "birthday", "the", "with", "and", "for", "day", "night", "home", "math", "music",
           "violin", "guitar", "piano", "doctor", "dentist", "appointment", "review", "team", "sync", "chat", "coffee",
           "date", "trip", "flight", "mom", "dad", "grandma", "grandpa", "brother", "sister"}


def people_in_title(ev: dict, min_count: int = 3) -> list[dict]:
    """Person entities (people you actually talk to) whose name appears in the event title:
    "Dinner with Aryan", "Call Nina re: lease". Full names first; a first name only when it is
    capitalised in the title, isn't a common word, and only one of your contacts has it."""
    title = ev.get("title") or ""
    if not title.strip():
        return []
    ents = store.rows("SELECT * FROM entities WHERE kind='person'")
    by_first: dict[str, list[dict]] = {}
    out: list[dict] = []
    for e in ents:
        meta = e.get("meta") if isinstance(e.get("meta"), dict) else {}
        if int(meta.get("count") or 0) < min_count:
            continue
        name = (e.get("name") or "").strip()
        if not name or "@" in name or re.search(r"\d", name):
            continue
        if " " in name and re.search(rf"\b{re.escape(name)}\b", title, re.I):
            out.append(e)
            continue
        first = name.split()[0]
        if len(first) >= 3 and first.lower() not in _COMMON:
            by_first.setdefault(first.lower(), []).append(e)
    if out:
        return out
    for w in re.findall(r"\b[A-Z][a-zà-ÿ'’-]{2,}\b", title):
        cands = by_first.get(w.lower()) or []
        if len(cands) == 1 and cands[0] not in out:
            out.append(cands[0])
    return out
