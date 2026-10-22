"""Things Sidekick prepares ahead of time.

    prepare_meeting(event_item_id, llm=True) -> markdown brief
    build_itinerary(trip_key) -> {"md": str, "path": html artifact}
    build_expense_report(start, end) -> task id (kind expense_report, status awaiting_approval)
    trips(since=None, until=None) -> [trip dict]      # flights/hotels/cars grouped into trips
    upgrade_briefs(progress=None, should_stop=None) -> int   # overnight "prep" stage

Everything here works without a language model; the smart model only adds the short "where
things stand" summary and suggested agenda of a meeting brief.
"""
from __future__ import annotations

import csv
import html
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from .. import config, models, store
from . import dates

LAST_STATS: dict = {}
EMAIL_RX = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
PUBLIC_DOMAINS = {"gmail.com", "googlemail.com", "icloud.com", "me.com", "mac.com", "outlook.com", "hotmail.com",
                  "live.com", "yahoo.com", "aol.com", "proton.me", "protonmail.com", "fastmail.com", "hey.com"}
AIRPORTS = {
    "SFO": "San Francisco", "OAK": "Oakland", "SJC": "San Jose", "LAX": "Los Angeles", "SEA": "Seattle",
    "PDX": "Portland", "SAN": "San Diego", "LAS": "Las Vegas", "PHX": "Phoenix", "DEN": "Denver", "DFW": "Dallas",
    "AUS": "Austin", "IAH": "Houston", "ORD": "Chicago", "MSP": "Minneapolis", "DTW": "Detroit", "ATL": "Atlanta",
    "MIA": "Miami", "MCO": "Orlando", "BOS": "Boston", "JFK": "New York", "LGA": "New York", "EWR": "Newark",
    "IAD": "Washington", "DCA": "Washington", "PHL": "Philadelphia", "CLT": "Charlotte", "YYZ": "Toronto",
    "YVR": "Vancouver", "LHR": "London", "LGW": "London", "CDG": "Paris", "AMS": "Amsterdam", "FRA": "Frankfurt",
    "MUC": "Munich", "BER": "Berlin", "MAD": "Madrid", "BCN": "Barcelona", "FCO": "Rome", "DUB": "Dublin",
    "ZRH": "Zurich", "LIS": "Lisbon", "NRT": "Tokyo", "HND": "Tokyo", "SIN": "Singapore", "HKG": "Hong Kong",
    "SYD": "Sydney", "DXB": "Dubai", "MEX": "Mexico City", "HNL": "Honolulu",
}
CURRENCY_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "CAD": "CA$", "AUD": "A$", "INR": "₹"}


# ---------------------------------------------------------------- small helpers

def money(amount, currency: str | None = "USD") -> str:
    try:
        a = float(amount)
    except (TypeError, ValueError):
        return str(amount or "")
    cur = (currency or "USD").upper()
    sym = CURRENCY_SYMBOLS.get(cur)
    s = f"{a:,.2f}"
    return f"{sym}{s}" if sym else f"{s} {cur}"


def date_span(a: date, b: date, year: bool = False) -> str:
    """Oct 6, Oct 6–8, Oct 30 – Nov 2 (optionally with the year)."""
    if a == b:
        s = dates.month_day(a)
    elif (a.year, a.month) == (b.year, b.month):
        s = f"{dates.month_day(a)}–{b.day}"
    else:
        s = f"{dates.month_day(a)} – {dates.month_day(b)}"
    return f"{s}, {b.year}" if year else s


def slug(text: str, n: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:n].strip("-") or "item"


def person_name(author: str | None) -> str:
    if not author:
        return ""
    m = re.match(r'\s*"?([^"<]+?)"?\s*<([^>]+)>', author)
    if m:
        return m.group(1).strip()
    return author.split("@")[0] if "@" in author else author.strip()


def address_of(author: str | None) -> str | None:
    m = EMAIL_RX.search(author or "")
    return m.group(0).lower() if m else None


def my_addresses() -> set[str]:
    """The user's own email addresses: profile + authors of mail they sent."""
    out: set[str] = set()
    for k, v in store.profile().items():
        if "email" in k.lower():
            out |= {a.lower() for a in EMAIL_RX.findall(v or "")}
    for r in store.rows("SELECT DISTINCT author FROM items WHERE kind='email' AND json_extract(meta, '$.from_me')"
                        " IN (1, 'true') LIMIT 50"):
        a = address_of(r.get("author"))
        if a:
            out.add(a)
    for r in store.rows("SELECT DISTINCT json_extract(meta, '$.account') a FROM items WHERE kind='email' LIMIT 20"):
        if r.get("a") and EMAIL_RX.fullmatch(str(r["a"]).strip()):
            out.add(str(r["a"]).strip().lower())
    return out


def my_domains(addrs: set[str] | None = None) -> set[str]:
    addrs = my_addresses() if addrs is None else addrs
    return {a.split("@", 1)[1] for a in addrs if "@" in a and a.split("@", 1)[1] not in PUBLIC_DOMAINS}


def is_external(email: str | None, mine: set[str], domains: set[str]) -> bool:
    if not email:
        return False
    e = email.lower()
    if e in mine:
        return False
    return e.split("@", 1)[-1] not in domains


def _iso(v) -> str | None:
    d = dates.parse_date(v)
    return d.isoformat() if d else None


def md_inline(text: str) -> str:
    t = html.escape(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<em>\1</em>", t)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\[([^\]]+)\]\(((?:https?|file|message)://[^)\s]+)\)", r'<a href="\2">\1</a>', t)
    return t


def md_to_html(md: str) -> str:
    """Just enough Markdown for our own briefs: headings, bullets, numbered lists, bold, links."""
    out: list[str] = []
    lst: str | None = None
    para: list[str] = []

    def flush_para():
        if para:
            out.append("<p>" + " ".join(md_inline(p) for p in para) + "</p>")
            para.clear()

    def close_list():
        nonlocal lst
        if lst:
            out.append(f"</{lst}>")
            lst = None

    for line in (md or "").splitlines():
        s = line.rstrip()
        m_h = re.match(r"^(#{1,4})\s+(.*)", s)
        m_ul = re.match(r"^\s*[-*•]\s+(.*)", s)
        m_ol = re.match(r"^\s*\d+[.)]\s+(.*)", s)
        if not s.strip():
            flush_para(); close_list()
        elif m_h:
            flush_para(); close_list()
            lvl = len(m_h.group(1))
            out.append(f"<h{lvl}>{md_inline(m_h.group(2))}</h{lvl}>")
        elif m_ul or m_ol:
            flush_para()
            want = "ul" if m_ul else "ol"
            if lst != want:
                close_list()
                out.append(f"<{want}>")
                lst = want
            out.append(f"<li>{md_inline((m_ul or m_ol).group(1))}</li>")
        else:
            close_list()
            para.append(s.strip())
    flush_para(); close_list()
    return "\n".join(out)


PAGE_CSS = """
:root{--bg:#fbfbfd;--fg:#1d1d1f;--muted:#6e6e73;--card:#fff;--line:#e5e5ea;--accent:#0066cc;--warn:#b25000;--warnbg:#fff4e5}
@media (prefers-color-scheme:dark){:root{--bg:#111113;--fg:#f5f5f7;--muted:#a1a1a6;--card:#1c1c1f;--line:#2c2c30;--accent:#4da3ff;--warn:#ffb35c;--warnbg:#3a2a12}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 -apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",sans-serif}
main{max-width:760px;margin:0 auto;padding:40px 20px 64px}h1{font-size:30px;line-height:1.2;margin:0 0 4px;letter-spacing:-.02em}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:32px 0 10px}h3{font-size:17px;margin:20px 0 6px}
.sub{color:var(--muted);margin:0 0 24px}.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin:10px 0}
.row{display:flex;gap:14px;align-items:baseline}.time{min-width:84px;color:var(--muted);font-variant-numeric:tabular-nums}
.what{flex:1}.what b{font-weight:600}.meta{color:var(--muted);font-size:13px}.warn{background:var(--warnbg);color:var(--warn);border-radius:10px;padding:10px 14px;margin:8px 0}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line)}
th{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);font-weight:600}td.num,th.num{text-align:right}
tfoot td{font-weight:600;border-bottom:none}a{color:var(--accent)}footer{margin-top:40px;color:var(--muted);font-size:12px}
@media print{body{background:#fff;color:#000}.card{border-color:#ccc}}
"""


def html_page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" "
            f"content=\"width=device-width,initial-scale=1\"><title>{html.escape(title)}</title><style>{PAGE_CSS}"
            f"</style></head><body><main>{body}<footer>Prepared on your Mac by Jarvis · "
            f"{html.escape(dates.local_now().strftime('%b %d, %Y %H:%M'))}</footer></main></body></html>")


def _write(rel: str, text: str) -> Path:
    p = config.artifacts_dir() / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


# ---------------------------------------------------------------- trips

def _trip_key(dest: str, d: date) -> str:
    try:
        from .extract import trip_key  # B1's canonical helper, when present
        return trip_key(dest, d.isoformat())
    except Exception:  # noqa: BLE001
        return f"trip:{slug(dest, 30)}:{d.isoformat()}"


def place_code(v) -> str:
    s = str(v or "").strip()
    m = re.search(r"\b([A-Z]{3})\b", s)
    return m.group(1) if m else s.lower()


def place_label(v) -> str:
    s = str(v or "").strip()
    if not s:
        return "?"
    m = re.fullmatch(r"([A-Z]{3})", s)
    if m and s in AIRPORTS:
        return AIRPORTS[s]
    m = re.match(r"^([^(]+?)\s*\(([A-Z]{3})\)", s)
    return m.group(1).strip() if m else s


def _segment(x: dict) -> dict | None:
    d = x.get("data") if isinstance(x.get("data"), dict) else {}
    kind = x["kind"]
    ts = x.get("ts")
    if kind == "flight":
        start = dates.parse_datetime(d.get("depart")) or (dates.to_dt(ts) if ts else None)
        if not start:
            return None
        end = dates.parse_datetime(d.get("arrive")) or start + timedelta(hours=3)
        fn = re.sub(r"\s+", "", str(d.get("flight_number") or "")).upper()
        key = ("flight", fn or str(d.get("from")) + str(d.get("to")), start.date())
    elif kind == "hotel":
        ci = dates.parse_date(d.get("check_in")) or (dates.to_date(ts) if ts else None)
        if not ci:
            return None
        co = dates.parse_date(d.get("check_out")) or ci + timedelta(days=1)
        start, end = datetime(ci.year, ci.month, ci.day, 15), datetime(co.year, co.month, co.day, 11)
        key = ("hotel", str(d.get("name") or "").lower()[:20], ci)
    elif kind == "car":
        start = dates.parse_datetime(d.get("pickup")) or (dates.to_dt(ts) if ts else None)
        if not start:
            return None
        end = dates.parse_datetime(d.get("dropoff")) or start + timedelta(hours=2)
        key = ("car", str(d.get("company") or "").lower()[:20], start.date())
    else:
        return None
    return {"kind": kind, "data": dict(d), "start": start, "end": max(end, start), "key": key,
            "items": [x["item_id"]], "confidence": x.get("confidence") or 0.5}


def _dedupe(segs: list[dict]) -> list[dict]:
    by: dict = {}
    for s in segs:
        k = s["key"]
        if k not in by:
            by[k] = s
            continue
        cur = by[k]
        cur["items"] = sorted(set(cur["items"]) | set(s["items"]))
        for f, v in s["data"].items():   # fill in fields the first notice lacked
            if v not in (None, "") and cur["data"].get(f) in (None, ""):
                cur["data"][f] = v
    return sorted(by.values(), key=lambda s: s["start"])


def trips(since: float | None = None, until: float | None = None) -> list[dict]:
    """Group flight/hotel/car extractions into trips, with missing pieces flagged."""
    now = config.now()
    since = now - 14 * 86400 if since is None else since
    until = now + 90 * 86400 if until is None else until
    segs = []
    for kind in ("flight", "hotel", "car"):
        for x in store.extractions(kind, since - 86400, until):
            s = _segment(x)
            if s:
                segs.append(s)
    segs = _dedupe(segs)
    clusters: list[list[dict]] = []
    for s in segs:
        if clusters:
            c = clusters[-1]
            c_end = max(x["end"] for x in c)
            flights = [x for x in c if x["kind"] == "flight"]
            home = place_code(flights[0]["data"].get("from")) if flights else None
            open_trip = bool(flights) and not any(place_code(f["data"].get("to")) == home for f in flights[1:])
            if s["start"] <= c_end + timedelta(hours=30) or (open_trip and s["start"] <= c[0]["start"] + timedelta(days=21)):
                c.append(s)
                continue
        clusters.append([s])
    return [t for t in (_describe(c) for c in clusters) if t]


def _ranges(days: list[date]) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    for d in sorted(days):
        if out and (d - out[-1][1]).days == 1:
            out[-1] = (out[-1][0], d)
        else:
            out.append((d, d))
    return out


def _describe(c: list[dict]) -> dict | None:
    flights = [s for s in c if s["kind"] == "flight"]
    hotels = [s for s in c if s["kind"] == "hotel"]
    cars = [s for s in c if s["kind"] == "car"]
    home = place_code(flights[0]["data"].get("from")) if flights else None
    if flights:
        dest_raw = flights[0]["data"].get("to") or ""
        # a one-way flight home (trip already under way) — the destination is where we came from
        if len(flights) == 1 and hotels and hotels[0]["start"] < flights[0]["start"]:
            dest_raw = flights[0]["data"].get("from") or dest_raw
    elif hotels:
        dest_raw = _city_from_address(hotels[0]["data"].get("address")) or hotels[0]["data"].get("name") or "trip"
    else:
        dest_raw = cars[0]["data"].get("location") or "trip"
    start = min(s["start"] for s in c)
    end = max(s["end"] for s in c)
    dest_label = place_label(dest_raw)
    if hotels and re.fullmatch(r"[a-z]{3}", place_code(dest_raw) or "") is None and dest_label == str(dest_raw):
        dest_label = _city_from_address(hotels[0]["data"].get("address")) or dest_label
    gaps: list[str] = []
    missing_nights: list[tuple[date, date]] = []
    returns = [f for f in flights[1:] if home and place_code(f["data"].get("to")) == home]
    arrive_day = flights[0]["end"].date() if flights else start.date()
    if returns:
        leave_day = returns[-1]["start"].date()
    elif hotels:
        leave_day = max(h["end"] for h in hotels).date()
    else:
        leave_day = None
    if flights and not returns and len(flights) >= 1 and place_code(flights[-1]["data"].get("to")) != home:
        gaps.append("No return flight found")
    if leave_day and leave_day > arrive_day:
        nights = [arrive_day + timedelta(days=i) for i in range((leave_day - arrive_day).days)]
        covered = set()
        for h in hotels:
            d = h["start"].date()
            while d < h["end"].date():
                covered.add(d)
                d += timedelta(days=1)
        for f in flights:  # an overnight flight covers the night it departs
            if f["end"].date() > f["start"].date():
                covered.add(f["start"].date())
        missing = [n for n in nights if n not in covered]
        missing_nights = _ranges(missing)
        for a, b in missing_nights:
            if a == b:
                gaps.append(f"No hotel for the night of {dates.short_date(a)}")
            else:
                gaps.append(f"No hotel for the nights of {dates.short_date(a)} – {dates.short_date(b)}")
    elif flights and not hotels and not returns:
        gaps.append("No hotel booked")
    for f in flights:
        if home and place_code(f["data"].get("to")) == home:
            continue
        arr = f["end"]
        ride = any(abs((car["start"] - arr).total_seconds()) <= 12 * 3600 for car in cars)
        if not ride:
            where = f["data"].get("to") or "the airport"
            gaps.append(f"No ride booked from {where} after you land ({dates.short_date(arr.date())}, "
                        f"{dates.fmt_time(arr)})")
    key = _trip_key(str(dest_raw), start.date())
    items = sorted({i for s in c for i in s["items"]})
    return {"key": key, "destination": str(dest_raw), "dest_label": dest_label, "start": start, "end": end,
            "home": home, "flights": flights, "hotels": hotels, "cars": cars, "segments": c, "gaps": gaps,
            "missing_nights": missing_nights, "item_ids": items}


def _city_from_address(addr) -> str | None:
    if not addr:
        return None
    parts = [p.strip() for p in str(addr).split(",") if p.strip()]
    if len(parts) >= 3:
        return re.sub(r"\d+", "", parts[-2]).strip() or None
    if len(parts) == 2:
        return re.sub(r"\b[A-Z]{2}\b|\d+", "", parts[-1]).strip() or parts[-1]
    return None


def find_trip(trip_key: str) -> dict | None:
    for t in trips(since=0, until=config.now() + 400 * 86400):
        if t["key"] == trip_key:
            return t
    # tolerate a key from a slightly different grouping: same destination + nearby start
    m = re.match(r"trip:([^:]+):(\d{4}-\d{2}-\d{2})$", trip_key or "")
    if m:
        want = date.fromisoformat(m.group(2))
        for t in trips(since=0, until=config.now() + 400 * 86400):
            if t["key"].split(":")[1:2] == [m.group(1)] and abs((t["start"].date() - want).days) <= 3:
                return t
    return None


def trip_events(t: dict) -> list[dict]:
    """Calendar events during the trip."""
    return store.items_between(t["start"].timestamp() - 3600, t["end"].timestamp() + 3600, ["event"])


def _seg_lines(s: dict) -> tuple[datetime, str, str]:
    d = s["data"]
    if s["kind"] == "flight":
        what = f"Flight {d.get('airline') or ''} {d.get('flight_number') or ''}".replace("  ", " ").strip()
        what += f" · {d.get('from') or '?'} → {d.get('to') or '?'}"
        meta = f"Arrives {dates.fmt_time(s['end'])}" + (f" ({dates.short_date(s['end'].date())})"
                                                         if s["end"].date() != s["start"].date() else "")
        if d.get("confirmation"):
            meta += f" · Confirmation {d['confirmation']}"
        return s["start"], what, meta
    if s["kind"] == "hotel":
        nights = max(1, (s["end"].date() - s["start"].date()).days)
        what = f"Check in: {d.get('name') or 'Hotel'}"
        meta = f"{nights} night{'s' * (nights != 1)}, check out {dates.short_date(s['end'].date())}"
        if d.get("address"):
            meta += f" · {d['address']}"
        if d.get("confirmation"):
            meta += f" · Confirmation {d['confirmation']}"
        return s["start"], what, meta
    what = f"Pick up car: {d.get('company') or 'Rental'}" + (f" at {d['location']}" if d.get("location") else "")
    meta = f"Drop off {dates.short_date(s['end'].date())} {dates.fmt_time(s['end'])}"
    if d.get("confirmation"):
        meta += f" · Confirmation {d['confirmation']}"
    return s["start"], what, meta


def _time_label(when: datetime, kind: str) -> str:
    """Hotel times are the usual check-in/out times, not data — say so."""
    if kind == "hotel":
        return f"from {dates.fmt_time(when)}"
    if kind == "hotel-out":
        return f"by {dates.fmt_time(when)}"
    return dates.fmt_time(when)


def _trip_timeline(t: dict) -> list[tuple[datetime, str, str, str]]:
    rows = [(*_seg_lines(s), s["kind"]) for s in t["segments"]]  # (when, what, meta, kind)
    for h in t["hotels"]:
        rows.append((h["end"], f"Check out: {h['data'].get('name') or 'Hotel'}", "", "hotel-out"))
    for ev in trip_events(t):
        meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
        rows.append((dates.to_dt(ev["ts"]), ev["title"], str(meta.get("location") or ""), "event"))
    return sorted(rows, key=lambda r: r[0])


def trip_title(t: dict) -> str:
    return f"Trip to {t['dest_label']}, {date_span(t['start'].date(), t['end'].date())}"


def build_itinerary(trip_key: str) -> dict:
    t = find_trip(trip_key)
    if not t:
        raise ValueError(f"no trip {trip_key!r}")
    title = trip_title(t)
    timeline = _trip_timeline(t)
    md = [f"# {title}", ""]
    if t["gaps"]:
        md += ["**Still to sort out:**"] + [f"- {g}" for g in t["gaps"]] + [""]
    body = [f"<h1>{html.escape(title)}</h1>",
            f"<p class=\"sub\">{len(t['flights'])} flight(s) · {len(t['hotels'])} hotel(s) · {len(t['cars'])} car(s)</p>"]
    for g in t["gaps"]:
        body.append(f"<div class=\"warn\">⚠︎ {html.escape(g)}</div>")
    by_day: dict[date, list] = defaultdict(list)
    for r in timeline:
        by_day[r[0].date()].append(r)
    for d in sorted(by_day):
        md.append(f"## {d.strftime('%A')}, {dates.month_day(d)}")
        body.append(f"<h2>{html.escape(d.strftime('%A'))}, {html.escape(dates.month_day(d))}</h2><div class=\"card\">")
        for when, what, meta, kind in by_day[d]:
            tl = _time_label(when, kind)
            md.append(f"- **{tl}** {what}" + (f" — {meta}" if meta else ""))
            body.append(f"<div class=\"row\"><div class=\"time\">{html.escape(tl)}</div>"
                        f"<div class=\"what\"><b>{html.escape(what)}</b>"
                        + (f"<div class=\"meta\">{html.escape(meta)}</div>" if meta else "") + "</div></div>")
        body.append("</div>")
        md.append("")
    path = _write(f"itineraries/{slug(t['key'].removeprefix('trip:'), 60)}.html", html_page(title, "\n".join(body)))
    return {"md": "\n".join(md).strip() + "\n", "path": str(path), "trip": t["key"], "title": title}


# ---------------------------------------------------------------- meeting briefs

TRIVIAL = re.compile(r"^(lunch|dinner|breakfast|gym|workout|run|yoga|focus( time)?|deep work|commute|break|hold|busy|"
                     r"block(ed)?|ooo|out of office|dentist|doctor|haircut|pick ?up kids|school run|errands?|"
                     r"personal|tentative|travel time|no meetings?)\b", re.I)
GENERIC_WORDS = {"meeting", "call", "sync", "chat", "catch", "catchup", "up", "weekly", "daily", "review", "with",
                 "and", "the", "for", "re", "zoom", "meet", "google", "teams", "team", "invite", "invitation", "updated",
                 "standup", "stand", "1", "1:1", "one", "on", "check", "in", "checkin", "huddle", "office", "hours",
                 "quick", "touch", "base", "bi", "monthly", "biweekly", "recurring", "a", "of", "to"}


SOCIAL_WORDS = {"coffee", "lunch", "dinner", "breakfast", "drinks", "intro", "introduction"}


def attendees(event: dict) -> list[dict]:
    meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
    out = []
    for a in meta.get("attendees") or []:
        if isinstance(a, dict):
            out.append({"name": a.get("name") or (a.get("email") or "").split("@")[0], "email": (a.get("email") or "").lower() or None})
        elif isinstance(a, str):
            em = address_of(a)
            out.append({"name": person_name(a), "email": em})
    return out


def is_trivial_topic(title: str, names: list[str] | None = None) -> bool:
    """Lunch, gym, focus blocks, and generic "Team sync" / "Maya / Jordan 1:1" titles carry no topic.
    `names` (attendees, the user) don't count as topic words."""
    t = (title or "").strip()
    if not t or TRIVIAL.match(t):
        return True
    skip = set(GENERIC_WORDS)
    for n in names or []:
        skip |= {w for w in re.findall(r"\w+", (n or "").lower())}
    words = [w for w in re.findall(r"[\w:]+", t.lower()) if w not in skip]
    return not words


def _threads_with(person: dict, exclude: set[int], limit: int = 4) -> list[dict]:
    clauses, args = [], []
    if person.get("email"):
        clauses += ["lower(author) LIKE ?", "lower(participants) LIKE ?"]
        args += [f"%{person['email']}%"] * 2
    if person.get("name") and len(person["name"]) > 2:
        clauses.append("(kind='message' AND title LIKE ?)")
        args.append(f"%{person['name']}%")
    if not clauses:
        return []
    rows = store.rows(f"SELECT * FROM items WHERE kind IN ('email','message') AND ts<=? AND ({' OR '.join(clauses)})"
                      " ORDER BY ts DESC LIMIT ?", [config.now() + 3600, *args, limit + len(exclude)])
    return [r for r in rows if r["id"] not in exclude][:limit]


def _entity(person: dict) -> dict | None:
    if person.get("email"):
        e = store.one("SELECT * FROM entities WHERE key=?", (person["email"],))
        if e:
            return e
    if person.get("name"):
        return store.one("SELECT * FROM entities WHERE lower(name)=? ORDER BY last_seen DESC LIMIT 1",
                         (person["name"].lower(),))
    return None


def _first_line(text: str, n: int = 160) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= n else t[: n - 1].rsplit(" ", 1)[0] + "…"


def _commitments_for(people: list[dict], thread_ids: set[int]) -> list[dict]:
    since = config.now() - 45 * 86400
    out = []
    for x in store.rows("SELECT x.*, i.participants ip, i.author ia, i.title it FROM extractions x JOIN items i ON"
                        " i.id=x.item_id WHERE x.kind='task' AND i.ts>=? ORDER BY i.ts DESC", (since,)):
        d = x["data"] if isinstance(x["data"], dict) else {}
        if d.get("done"):
            continue
        hay = " ".join(str(v) for v in (x.get("ip"), x.get("ia"), x.get("it"), d.get("from"), d.get("to"),
                                         d.get("text"))).lower()
        if x["item_id"] in thread_ids or any(
                (p.get("email") and p["email"] in hay) or (p.get("name") and p["name"].split()[0].lower() in hay)
                for p in people):
            out.append(x)
    return out[:6]


def _related_docs(event: dict, exclude: set[int]) -> list[dict]:
    from .search import search
    meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
    first_names = {(a.get("name") or "").split()[0].lower() for a in attendees(event) if a.get("name")}
    key_terms = [w for w in re.findall(r"[A-Za-z][\w-]{2,}", event.get("title") or "")
                 if w.lower() not in GENERIC_WORDS and w.lower() not in first_names and w.lower() not in SOCIAL_WORDS]
    if not key_terms:
        return []
    q = " ".join(key_terms) + " " + _first_line(str(meta.get("notes") or ""), 120)
    out = []
    rx = re.compile(r"\b(" + "|".join(re.escape(t) for t in key_terms) + r")s?\b", re.I)
    for h in search(q, k=10, kinds=["note", "file", "email", "screenshot"]):
        it = h["item"]
        if it["id"] in exclude or it["id"] == event["id"]:
            continue
        if not rx.search((it.get("title") or "") + " " + (it.get("body") or "")[:5000]):
            continue
        out.append(h)
        if len(out) >= 4:
            break
    return out


def meeting_context(event_item_id: int) -> dict:
    ev = store.get_item(event_item_id)
    if not ev or ev["kind"] != "event":
        raise ValueError(f"item {event_item_id} is not a calendar event")
    mine = my_addresses()
    doms = my_domains(mine)
    people = [p for p in attendees(ev) if not (p.get("email") and p["email"] in mine)]
    if not people:   # a personal calendar without invitees: people the title names ("Dinner with Aryan")
        from .schedule import people_in_title
        people = [{"name": e["name"], "email": None} for e in people_in_title(ev)]
    seen: set[int] = {ev["id"]}
    who = []
    for p in people:
        ent = _entity(p)
        emeta = ent.get("meta") if ent and isinstance(ent.get("meta"), dict) else {}
        n_mentions = (store.one("SELECT COUNT(*) n FROM mentions WHERE entity_id=?", (ent["id"],)) or {}).get("n", 0) if ent else 0
        threads = _threads_with(p, seen)
        seen |= {t["id"] for t in threads}
        who.append({**p, "external": is_external(p.get("email"), mine, doms), "entity": ent, "org": emeta.get("org")
                    or emeta.get("company") or (p["email"].split("@")[1].split(".")[0].title() if p.get("email") and
                                                p["email"].split("@")[1] not in PUBLIC_DOMAINS else None),
                    "title": emeta.get("title") or emeta.get("role"), "mentions": n_mentions, "threads": threads})
    commitments = _commitments_for(people, seen)
    docs = _related_docs(ev, seen)
    return {"event": ev, "people": who, "commitments": commitments, "docs": docs}


def _when(ev: dict) -> str:
    meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
    start = dates.to_dt(ev["ts"])
    s = f"{dates.fmt_day(start.date()).capitalize()} ({dates.short_date(start.date())})"
    if not meta.get("all_day"):
        s += f", {dates.fmt_time(start)}"
        try:
            s += f"–{dates.fmt_time(dates.to_dt(float(meta['end'])))}" if meta.get("end") else ""
        except (TypeError, ValueError):
            pass
    return s


def _default_agenda(ctx: dict) -> list[str]:
    ev = ctx["event"]
    meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
    agenda = []
    for line in re.split(r"[\n;•]+|\s-\s", str(meta.get("notes") or "")):
        line = line.strip(" -*\t")
        if 6 <= len(line) <= 140 and not re.match(r"^(https?://|join|meeting id|passcode|dial)", line, re.I):
            agenda.append(line[0].upper() + line[1:])
    for c in ctx["commitments"][:2]:
        agenda.append(f"Follow up: {c['data'].get('text')}")
    for p in ctx["people"]:
        if p["threads"]:
            agenda.append(f"Pick up where you left off: “{p['threads'][0]['title'][:80]}”")
            break
    if not agenda:
        agenda = [f"Goals for “{ev['title']}”", "Decisions needed", "Next steps and owners"]
    return agenda[:6]


def prepare_meeting(event_item_id: int, llm: bool = True) -> str:
    """A markdown brief: when/where, who they are, recent threads, open commitments, related
    docs, suggested agenda. With `llm`, the smart model adds a short summary and agenda."""
    ctx = meeting_context(event_item_id)
    ev = ctx["event"]
    meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
    summary, agenda = None, None
    if llm:
        summary, agenda = _llm_brief(ctx)
    md = [f"# {ev['title']}", "", f"**When:** {_when(ev)}"]
    if meta.get("location"):
        md.append(f"**Where:** {meta['location']}")
    if meta.get("url") and str(meta["url"]) not in str(meta.get("location") or ""):
        md.append(f"**Link:** {meta['url']}")
    md.append("")
    if summary:
        md += ["## Where things stand", summary, ""]
    md.append("## Who's coming")
    if not ctx["people"]:
        md.append("- Just you (no other attendees listed).")
    for p in ctx["people"]:
        bits = [f"**{p['name']}**"]
        role = " · ".join(x for x in (p.get("title"), p.get("org")) if x and not (
            x == p.get("org") and p.get("title") and x.lower() in p["title"].lower()))
        if role:
            bits.append(role)
        if p.get("email"):
            bits.append(p["email"])
        line = "- " + " — ".join(bits)
        if p["threads"]:
            last = p["threads"][0]
            what = "in Messages" if last["kind"] == "message" else f"“{last['title'][:90]}”"
            line += f". Last in touch {dates.fmt_day(dates.to_date(last['ts']))}: {what}"
        elif p.get("external"):
            line += ". No earlier threads with them in your data."
        md.append(line)
    threads = [(p, t) for p in ctx["people"] for t in p["threads"]]
    if threads:
        md += ["", "## Recent threads"]
        done: set[int] = set()
        for p, t in threads[:6]:
            if t["id"] in done:
                continue
            done.add(t["id"])
            label = f"Messages with {t['title'][:60]}" if t["kind"] == "message" else t["title"][:90]
            md.append(f"- {dates.short_date(dates.to_date(t['ts']))} · **{label}** — "
                      f"{_first_line(t.get('body') or '', 180)}")
    if ctx["commitments"]:
        md += ["", "## Open commitments"]
        for c in ctx["commitments"]:
            d = c["data"]
            due = f" (due {dates.fmt_day(dates.parse_date(d['due']))})" if dates.parse_date(d.get("due")) else ""
            md.append(f"- {d.get('text')}{due}")
    if ctx["docs"]:
        md += ["", "## Related notes & docs"]
        for h in ctx["docs"]:
            it = h["item"]
            md.append(f"- **{it['title'][:90]}** ({it['kind']}, {dates.short_date(dates.to_date(it['ts']))}) — "
                      f"{_first_line(h['snippet'], 160)}")
    md += ["", "## Suggested agenda"]
    md += [f"{i}. {a}" for i, a in enumerate(agenda or _default_agenda(ctx), 1)]
    return "\n".join(md).strip() + "\n"


def _llm_brief(ctx: dict) -> tuple[str | None, list[str] | None]:
    ev = ctx["event"]
    meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
    lines = [f"Meeting: {ev['title']} — {_when(ev)}", f"Location: {meta.get('location') or '-'}",
             f"Notes on the invite: {_first_line(str(meta.get('notes') or ''), 600) or '-'}", "", "Attendees:"]
    for p in ctx["people"]:
        lines.append(f"- {p['name']} {p.get('email') or ''} {p.get('org') or ''}")
        for t in p["threads"][:3]:
            lines.append(f"  · {dates.to_date(t['ts']).isoformat()} “{t['title'][:100]}”: {_first_line(t.get('body') or '', 500)}")
    if ctx["commitments"]:
        lines += ["", "User's open commitments:"] + [f"- {c['data'].get('text')} (due {c['data'].get('due') or '-'})"
                                                    for c in ctx["commitments"]]
    if ctx["docs"]:
        lines += ["", "Related notes/docs:"] + [f"- {h['item']['title']}: {_first_line(h['snippet'], 300)}" for h in ctx["docs"]]
    system = ("You prepare concise meeting briefs for the user from their own data. Use only the facts given; never "
              "invent names, numbers or dates. Reply with JSON: {\"summary\": \"2-4 sentences on where things stand "
              "with these people and what this meeting is likely about\", \"agenda\": [\"3-5 short agenda items\"]}")
    try:
        out = models.chat_json([{"role": "user", "content": "\n".join(lines)}], role="smart", system=system)
    except (models.ModelUnavailable, ValueError, json.JSONDecodeError):
        return None, None
    if not isinstance(out, dict):
        return None, None
    summary = out.get("summary") if isinstance(out.get("summary"), str) and out["summary"].strip() else None
    agenda = [str(a).strip() for a in out.get("agenda") or [] if str(a).strip()] if isinstance(out.get("agenda"), list) else None
    return (summary.strip() if summary else None), (agenda[:6] or None) if agenda else None


def write_brief(event: dict, md: str) -> Path:
    d = dates.to_date(event["ts"]).isoformat()
    return _write(f"briefs/{d}-{slug(event['title'], 40)}-{event['id']}.html",
                  html_page(event["title"], md_to_html(md)))


def upgrade_briefs(progress: Callable[[str], None] | None = None,
                   should_stop: Callable[[], bool] | None = None) -> int:
    """Overnight "prep" stage: rewrite open meeting_prep cards' briefs with the smart model, and draft
    suggested replies (in your voice) for the people waiting on you."""
    n = 0
    try:
        from .sidekick import draft_replies
        LAST_STATS["reply_drafts"] = draft_replies(should_stop=should_stop, progress=progress)
    except Exception as e:  # noqa: BLE001
        LAST_STATS["reply_drafts_error"] = f"{type(e).__name__}: {e}"
    ok, _detail = models.available("smart")
    if not ok:
        if progress:
            progress("smart model unavailable — keeping the deterministic briefs")
        return 0
    for c in store.cards():
        if c["kind"] != "meeting_prep":
            continue
        if should_stop and should_stop():
            break
        m = re.match(r"meeting:(\d+)", c["dedupe_key"])
        if not m:
            continue
        ev = store.get_item(int(m.group(1)))
        if not ev or ev["ts"] < config.now():
            continue
        md = prepare_meeting(ev["id"], llm=True)
        path = write_brief(ev, md)
        actions = [dict(a, url=str(path)) if a.get("type") == "open" else a for a in (c.get("actions") or [])]
        store.upsert_card(c["kind"], c["dedupe_key"], c["title"], c["summary"], md, actions, c.get("sources") or [],
                          c.get("due_ts"), c["priority"])
        n += 1
        if progress:
            progress(f"brief ready: {ev['title']}")
    return n


# ---------------------------------------------------------------- expense reports

def reported_receipt_ids() -> set[int]:
    """Receipt extraction ids already covered by an expense_report task (any status)."""
    out: set[int] = set()
    for t in store.rows("SELECT params FROM tasks WHERE kind='expense_report'"):
        p = t["params"] if isinstance(t["params"], dict) else {}
        out |= {int(i) for i in p.get("receipt_ids") or [] if str(i).isdigit()}
    return out


def reported_receipt_keys() -> set[tuple]:
    out: set[tuple] = set()
    for t in store.rows("SELECT params FROM tasks WHERE kind='expense_report'"):
        p = t["params"] if isinstance(t["params"], dict) else {}
        out |= {tuple(k) for k in p.get("receipt_keys") or []}
    return out


def receipt_key(x: dict) -> tuple:
    """Stable identity for a receipt across re-extraction (extraction ids are not stable)."""
    d = x["data"] if isinstance(x["data"], dict) else {}
    return (int(x["item_id"]), str(d.get("merchant") or "").lower()[:40], _iso(d.get("date")) or "",
            f"{float(d.get('amount') or 0):.2f}")


def is_business(d: dict) -> bool:
    b = d.get("business")
    return b is True or (isinstance(b, str) and b.lower() in ("true", "yes", "1"))


def unreported_receipts(start: date | None = None, end: date | None = None) -> list[dict]:
    done_ids, done_keys = reported_receipt_ids(), reported_receipt_keys()
    out, seen = [], set()
    for x in store.extractions("receipt"):
        d = x["data"] if isinstance(x["data"], dict) else {}
        if not is_business(d):
            continue
        rd = dates.parse_date(d.get("date")) or (dates.to_date(x["ts"]) if x.get("ts") else None)
        if rd is None or (start and rd < start) or (end and rd > end):
            continue
        k = receipt_key(x)
        if x["id"] in done_ids or k in done_keys or k in seen:
            continue
        seen.add(k)
        out.append({**x, "rdate": rd})
    return sorted(out, key=lambda r: r["rdate"])


def _submit_url() -> str | None:
    s = config.load_settings()
    for v in (s.get("expenses", {}).get("submit_url") if isinstance(s.get("expenses"), dict) else None,
              s.get("expense_submit_url"), store.profile().get("expense_submit_url"),
              store.profile().get("expense_report_url")):
        if v:
            return str(v)
    return None


def build_expense_report(start, end) -> int:
    """Compile business receipts dated start..end (inclusive) that aren't in a report yet into
    CSV + HTML artifacts and an expense_report task waiting for the user's approval."""
    a, b = dates.parse_date(start), dates.parse_date(end)
    if not a or not b:
        raise ValueError("start and end must be dates")
    if b < a:
        a, b = b, a
    rec = unreported_receipts(a, b)
    if not rec:
        raise ValueError(f"no unreported business receipts between {a} and {b}")
    cur_counts = Counter((r["data"].get("currency") or "USD").upper() for r in rec)
    currency = cur_counts.most_common(1)[0][0]
    totals: dict[str, float] = defaultdict(float)
    lines = []
    for r in rec:
        d = r["data"]
        it = store.get_item(r["item_id"]) or {}
        try:
            amt = float(d.get("amount") or 0)
        except (TypeError, ValueError):
            amt = 0.0
        cur = (d.get("currency") or "USD").upper()
        totals[cur] += amt
        lines.append({"date": r["rdate"].isoformat(), "merchant": d.get("merchant") or "?",
                      "category": (d.get("category") or "other").title(), "amount": f"{amt:.2f}", "currency": cur,
                      "trip": d.get("trip_key") or "", "source": it.get("title") or "", "item_id": r["item_id"]})
    total = round(totals[currency], 2)
    span = date_span(a, b, year=True)
    name = f"expense-report-{a.isoformat()}-to-{b.isoformat()}"
    csv_path = config.artifacts_dir() / "expenses" / f"{name}.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["date", "merchant", "category", "amount", "currency", "trip", "source"])
        w.writeheader()
        for ln in lines:
            w.writerow({k: ln[k] for k in w.fieldnames})
    by_cat: dict[str, float] = defaultdict(float)
    for ln in lines:
        if ln["currency"] == currency:
            by_cat[ln["category"]] += float(ln["amount"])
    prof = store.profile()
    who = prof.get("name") or prof.get("full_name") or ""
    rows_html = "".join(
        f"<tr><td>{html.escape(ln['date'])}</td><td>{html.escape(ln['merchant'])}</td><td>{html.escape(ln['category'])}"
        f"</td><td class=\"num\">{html.escape(money(ln['amount'], ln['currency']))}</td></tr>" for ln in lines)
    foot = "".join(f"<tr><td colspan=\"3\">Total {html.escape(c)}</td><td class=\"num\">{html.escape(money(v, c))}</td></tr>"
                   for c, v in sorted(totals.items(), key=lambda kv: kv[0] != currency))
    cats = " · ".join(f"{html.escape(c)} {html.escape(money(v, currency))}" for c, v in sorted(by_cat.items(), key=lambda kv: -kv[1]))
    body = (f"<h1>Expense report</h1><p class=\"sub\">{html.escape(span)}{' · ' + html.escape(who) if who else ''} · "
            f"{len(lines)} receipt{'s' * (len(lines) != 1)}</p><div class=\"card\"><table><thead><tr><th>Date</th>"
            f"<th>Merchant</th><th>Category</th><th class=\"num\">Amount</th></tr></thead><tbody>{rows_html}</tbody>"
            f"<tfoot>{foot}</tfoot></table></div><p class=\"meta\">By category: {cats}</p>")
    html_path = _write(f"expenses/{name}.html", html_page(f"Expense report {span}", body))
    submit = _submit_url()
    params = {"report_path": str(csv_path), "report_html": str(html_path), "start": a.isoformat(), "end": b.isoformat(),
              "total": total, "currency": currency, "receipt_ids": [r["id"] for r in rec],
              "receipt_keys": [list(receipt_key(r)) for r in rec]}
    if submit:
        params["submit_url"] = submit
    title = f"Expense report {span} — {money(total, currency)} ({len(lines)} receipt{'s' * (len(lines) != 1)})"
    tid = store.create_task("expense_report", title, params, status="awaiting_approval")
    summary = (f"Compiled {len(lines)} business receipt{'s' * (len(lines) != 1)} from {span}: "
               f"{money(total, currency)} total"
               + (f" (+ {', '.join(money(v, c) for c, v in totals.items() if c != currency)})" if len(totals) > 1 else "")
               + ". " + "; ".join(f"{ln['merchant']} {money(ln['amount'], ln['currency'])}" for ln in lines[:8])
               + ("…" if len(lines) > 8 else "") + "."
               + (f" Approve to submit it at {submit}." if submit else " No submit URL is set, so approving marks it done."))
    store.update_task(tid, artifacts=[{"label": "Expense report", "path": str(html_path)},
                                      {"label": "Expense report (CSV)", "path": str(csv_path)}],
                      result=summary,
                      pending={"type": "review", "reason": "Review the compiled expense report before it is submitted",
                               "report": str(html_path)})
    store.log_activity("sidekick", f"Compiled an expense report: {title}", {"task_id": tid})
    return tid
