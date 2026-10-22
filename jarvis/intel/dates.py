"""Date/time helpers shared by the intelligence layer.

All "calendar" reasoning happens in the Mac's local time zone: an epoch `ts` maps to a local
datetime with `datetime.fromtimestamp(ts)` and back with `.timestamp()` on a naive datetime.

`find_dates(text, ref)` understands the phrasings that show up in mail and messages:
ISO (2026-03-03), US numeric (03/03/2026, 3/3), month names ("March 3", "Tue, Mar 3, 2026",
"3 March 2026", "Oct. 23rd"), and relative words (today, tonight, tomorrow, Thursday,
next Friday, in 3 days, this weekend, end of week, EOD).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .. import config

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9,
    "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2, "weds": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}
NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                "eight": 8, "nine": 9, "ten": 10, "couple of": 2, "few": 3}

_MON = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_WDP = (r"(?:(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)"
        r"\.?,?\s+)?")
_WD = r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)\b\.?"

RE_ISO = re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2}):(\d{2}))?\b")
RE_MDY_NAME = re.compile(r"\b" + _WDP + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(20\d{2})\b)?", re.I)
RE_DMY_NAME = re.compile(r"\b" + _WDP + r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"(?:,?\s+(20\d{2})\b)?", re.I)
RE_NUMERIC = re.compile(r"(?<![\d/.$€£])(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?(?![\d/])")
RE_REL = re.compile(
    r"\b(?:(today|tonight|this evening|this morning|this afternoon|tomorrow|tmrw|tmr|yesterday|eod|end of (?:the )?day"
    r"|eow|end of (?:the )?week|this weekend|next weekend|over the weekend|next week|end of (?:the )?month)"
    r"|(next|this|coming|on)\s+" + _WD +
    r"|(monday|tuesday|wednesday|thursday|friday|saturday|sunday|thurs|tues|weds)\b"
    r"|in\s+(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|a couple of|a few)\s+(days?|weeks?))",
    re.I)
RE_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s?m\b\.?|\b([01]?\d|2[0-3]):([0-5]\d)\b(?!\s*[ap]\.?m)", re.I)


@dataclass
class DateMatch:
    date: date
    start: int
    end: int
    text: str
    relative: bool = False
    explicit_year: bool = False


# ---------------------------------------------------------------- basic conversions

def local_now() -> datetime:
    return datetime.fromtimestamp(config.now())


def today() -> date:
    return local_now().date()


def day_start(d: date) -> float:
    return datetime(d.year, d.month, d.day).timestamp()


def to_date(ts: float) -> date:
    return datetime.fromtimestamp(ts).date()


def to_dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts)


def iso(d: date | datetime | None) -> str | None:
    if d is None:
        return None
    if isinstance(d, datetime):
        return d.date().isoformat()
    return d.isoformat()


def parse_date(v) -> date | None:
    """Lenient: YYYY-MM-DD, ISO datetime, date, datetime, epoch, or any phrasing find_dates knows."""
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)):
        return to_date(float(v))
    s = str(v).strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    hits = find_dates(s, today())
    return hits[0].date if hits else None


def parse_datetime(v) -> datetime | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v
    if isinstance(v, (int, float)):
        return to_dt(float(v))
    s = str(v).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = datetime.fromtimestamp(dt.timestamp())
        return dt
    except ValueError:
        pass
    d = parse_date(s)
    if not d:
        return None
    t = find_times(s)
    h, mi = t[0][0] if t else (0, 0)
    return datetime(d.year, d.month, d.day, h, mi)


def date_ts(v) -> float | None:
    d = parse_date(v)
    return day_start(d) if d else None


# ---------------------------------------------------------------- human formatting

def fmt_time(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ") if dt.minute == 0 else dt.strftime("%I:%M %p").lstrip("0")


def fmt_day(d: date, ref: date | None = None, weekday_window: int = 6) -> str:
    """'today', 'tomorrow', 'Thursday' (within a week), else 'Thu Oct 29'."""
    ref = ref or today()
    delta = (d - ref).days
    if delta == 0:
        return "today"
    if delta == 1:
        return "tomorrow"
    if delta == -1:
        return "yesterday"
    if 1 < delta <= weekday_window:
        return d.strftime("%A")
    return short_date(d)


def short_date(d: date) -> str:
    return f"{d.strftime('%a %b')} {d.day}"


def month_day(d: date) -> str:
    return f"{d.strftime('%b')} {d.day}"


# ---------------------------------------------------------------- parsing

def _year_for(month: int, day: int, ref: date) -> date | None:
    """Pick the year that puts month/day nearest to ref, biased to the future."""
    best = None
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        delta = (d - ref).days
        if -120 <= delta <= 245:
            if best is None or abs(delta) < abs((best - ref).days):
                best = d
    return best


def _mk(y: int | None, m: int, d: int, ref: date) -> tuple[date | None, bool]:
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return None, False
    if y is not None:
        if y < 100:
            y += 2000
        try:
            return date(y, m, d), True
        except ValueError:
            return None, False
    return _year_for(m, d, ref), False


def _next_weekday(ref: date, wd: int, strictly_after: bool = False) -> date:
    delta = (wd - ref.weekday()) % 7
    if delta == 0 and strictly_after:
        delta = 7
    return ref + timedelta(days=delta)


def _relative(m: re.Match, ref: date) -> date | None:
    word, qual, wd1, wd2, n, unit = m.groups()
    if word:
        w = word.lower()
        if w in ("today", "tonight", "this evening", "this morning", "this afternoon", "eod") or w.startswith("end of") and "day" in w:
            return ref
        if w in ("tomorrow", "tmrw", "tmr"):
            return ref + timedelta(days=1)
        if w == "yesterday":
            return ref - timedelta(days=1)
        if w in ("eow",) or ("end of" in w and "week" in w):
            return _next_weekday(ref, 4)
        if w in ("this weekend", "over the weekend"):
            return _next_weekday(ref, 6)
        if w == "next weekend":
            return _next_weekday(ref, 6) + timedelta(days=7)
        if w == "next week":
            return _next_weekday(ref, 0, strictly_after=True)
        if "month" in w:
            nxt = date(ref.year + (ref.month == 12), ref.month % 12 + 1, 1)
            return nxt - timedelta(days=1)
    if wd1 or wd2:
        wd = WEEKDAYS.get((wd1 or wd2).lower().rstrip("."))
        if wd is None:
            return None
        q = (qual or "").lower()
        if q == "next":
            return _next_weekday(ref, wd, strictly_after=True)
        return _next_weekday(ref, wd, strictly_after=False)
    if n:
        k = int(n) if n.isdigit() else NUMBER_WORDS.get(n.lower().replace("a couple of", "couple of").replace("a few", "few"), 1)
        days = k * (7 if unit.lower().startswith("week") else 1)
        return ref + timedelta(days=days)
    return None


def find_dates(text: str, ref: date | datetime | float | None = None, relative: bool = True) -> list[DateMatch]:
    """All dates mentioned in `text`, in order of appearance. `ref` resolves relative words and missing years."""
    if ref is None:
        ref = today()
    elif isinstance(ref, (int, float)):
        ref = to_date(float(ref))
    elif isinstance(ref, datetime):
        ref = ref.date()
    out: list[DateMatch] = []
    taken: list[tuple[int, int]] = []

    def free(s: int, e: int) -> bool:
        return all(e <= a or s >= b for a, b in taken)

    for m in RE_ISO.finditer(text):
        d, ey = _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)), ref)
        if d:
            out.append(DateMatch(d, m.start(), m.end(), m.group(0), explicit_year=ey)); taken.append(m.span())
    for rx, order in ((RE_MDY_NAME, "md"), (RE_DMY_NAME, "dm")):
        for m in rx.finditer(text):
            if not free(*m.span()):
                continue
            if order == "md":
                mon, day, yr = m.group(1), m.group(2), m.group(3)
            else:
                day, mon, yr = m.group(1), m.group(2), m.group(3)
            mon_n = MONTHS.get(mon.lower().rstrip("."))
            if not mon_n:
                continue
            # "may" is also a verb: require a day number right after (already) and avoid "may 1 of"
            d, ey = _mk(int(yr) if yr else None, mon_n, int(day), ref)
            if d:
                out.append(DateMatch(d, m.start(), m.end(), m.group(0), explicit_year=ey)); taken.append(m.span())
    for m in RE_NUMERIC.finditer(text):
        if not free(*m.span()):
            continue
        a, b, yr = int(m.group(1)), int(m.group(2)), m.group(3)
        if yr is None and (a > 12 or b > 31):
            continue
        d, ey = _mk(int(yr) if yr else None, a, b, ref)
        if d is None and a <= 31 and b <= 12:  # 23/10/2026 (day first)
            d, ey = _mk(int(yr) if yr else None, b, a, ref)
        if d:
            out.append(DateMatch(d, m.start(), m.end(), m.group(0), explicit_year=ey)); taken.append(m.span())
    if relative:
        for m in RE_REL.finditer(text):
            if not free(*m.span()):
                continue
            d = _relative(m, ref)
            if d:
                out.append(DateMatch(d, m.start(), m.end(), m.group(0), relative=True)); taken.append(m.span())
    out.sort(key=lambda x: x.start)
    return out


def find_times(text: str) -> list[tuple[tuple[int, int], int, int]]:
    """[((hour, minute), start, end)] in 24h."""
    out = []
    for m in RE_TIME.finditer(text):
        if m.group(1):
            h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3).lower()
            if not (1 <= h <= 12 and mi < 60):
                continue
            h = h % 12 + (12 if ap == "p" else 0)
        else:
            h, mi = int(m.group(4)), int(m.group(5))
        out.append(((h, mi), m.start(), m.end()))
    return out


def date_near(text: str, keyword_rx: str, ref: date, window: int = 90, relative: bool = True,
              after_only: bool = True) -> DateMatch | None:
    """The first date within `window` chars after (or around) a keyword match."""
    dates = find_dates(text, ref, relative=relative)
    if not dates:
        return None
    for km in re.finditer(keyword_rx, text, re.I):
        best = None
        for dm in dates:
            if after_only:
                if km.end() - 2 <= dm.start <= km.end() + window:
                    return dm
            else:
                dist = min(abs(dm.start - km.end()), abs(km.start() - dm.end))
                if dist <= window and (best is None or dist < best[0]):
                    best = (dist, dm)
        if best:
            return best[1]
    return None
