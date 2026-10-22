"""The morning briefing.

    build_briefing(progress=None, llm=True) -> markdown   (also saved: store.save_briefing(today, md))

Sections (each omitted when empty — no empty headings): Today, Tomorrow, This week (the next days,
compact, grouped by day), People waiting on you (Sidekick `reply` cards), Your commitments, Prepared
overnight, Renewals, Travel, Also worth a look (digest: schedule clashes, bills, deliveries,
signatures), Notable new mail. Works for a messages-first person with no email at all: the calendar
is treated as your schedule even without attendees.

The smart model writes only a short intro from a numbered list of facts (and the result is checked
against them — numbers and names must come from the facts); otherwise a deterministic template does.
"""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Callable

from .. import config, models, store
from . import dates, prep, schedule

DAY = 86400
WEEK_DAYS = 7          # "This week": the days after tomorrow, up to a week out
WEEK_PER_DAY = 4
NOISE_RX = re.compile(r"unsubscribe|newsletter|no-?reply|noreply|notifications?@|digest|promo|marketing|"
                      r"mailer-daemon|view (this|it) in your browser|% off|sale ends", re.I)


def _greeting() -> str:
    h = dates.local_now().hour  # built overnight, read in the morning
    return "Good morning" if h < 12 else ("Good afternoon" if h < 18 else "Good evening")


def _first_name() -> str | None:
    p = store.profile()
    name = p.get("first_name") or p.get("nickname") or p.get("name") or p.get("full_name")
    return name.split()[0] if name else None


def _events(day) -> list[dict]:
    return schedule.events_on(day)


def _event_line(ev: dict, prepared: set[int]) -> str:
    meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
    when = "All day" if meta.get("all_day") else dates.fmt_time(dates.to_dt(ev["ts"]))
    mine = prep.my_addresses()
    people = [p["name"] for p in prep.attendees(ev) if not (p.get("email") and p["email"] in mine)][:3]
    line = f"- **{when}** {ev['title']}"
    if people:
        line += f" — with {', '.join(people)}"
    if meta.get("location"):
        line += f" · {meta['location']}"
    if ev["id"] in prepared:
        line += " · *brief ready*"
    return line


def _week_lines(today) -> list[str]:
    out = []
    for i in range(2, WEEK_DAYS + 1):
        d = today + timedelta(days=i)
        evs = _events(d)
        if not evs:
            continue
        bits = []
        for ev in evs[:WEEK_PER_DAY]:
            meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
            bits.append(ev["title"] if meta.get("all_day") else f"{dates.fmt_time(dates.to_dt(ev['ts']))} {ev['title']}")
        more = len(evs) - WEEK_PER_DAY
        out.append(f"- **{d.strftime('%a')} {dates.month_day(d)}** — " + " · ".join(bits)
                   + (f" · +{more} more" if more > 0 else ""))
    return out


def _notable_mail(since: float, exclude: set[int] = frozenset()) -> list[dict]:
    rows = store.rows("SELECT * FROM items WHERE kind='email' AND ts>=? AND ts<=? ORDER BY ts DESC LIMIT 200",
                      (since, config.now() + 3600))
    if not rows:
        return []
    known = {r["key"]: r for r in store.rows("SELECT key, name FROM entities WHERE kind='person'")}
    covered = {x["item_id"] for x in store.rows("SELECT item_id FROM extractions")}
    out = []
    for it in rows:
        meta = it.get("meta") if isinstance(it.get("meta"), dict) else {}
        if meta.get("from_me") or it["id"] in covered or it["id"] in exclude:
            continue
        text = f"{it.get('author') or ''} {it['title']} {(it.get('body') or '')[-1500:]}"
        if NOISE_RX.search(text):
            continue
        score = 1.0 + (1.0 if prep.address_of(it.get("author")) in known else 0.0) + \
            (0.5 if "?" in (it.get("body") or "")[:1500] else 0.0)
        out.append((score, it))
    out.sort(key=lambda s: (-s[0], -s[1]["ts"]))
    return [it for _s, it in out[:5]]


def gather() -> dict:
    now = config.now()
    today = dates.today()
    run = store.last_run("overnight")
    since = (run or {}).get("started") or now - DAY
    open_cards = store.cards()
    prepared_events = {int(m.group(1)) for c in open_cards if c["kind"] == "meeting_prep"
                       for m in [re.match(r"meeting:(\d+)", c["dedupe_key"])] if m}
    prev = store.one("SELECT created_at FROM briefings WHERE day<? ORDER BY day DESC LIMIT 1", (today.isoformat(),))
    mail_since = max(now - 2 * DAY, (prev or {}).get("created_at") or now - DAY)
    todays = _events(today)
    has_cal = bool(store.one("SELECT 1 x FROM items WHERE kind='event' LIMIT 1"))
    return {
        "has_calendar": has_cal, "today": today, "events_today": [e for e in todays if e["ts"] >= now - 2 * 3600 or
                                         (e.get("meta") or {}).get("all_day")] or todays,
        "events_tomorrow": _events(today + timedelta(days=1)), "prepared_events": prepared_events,
        "week": _week_lines(today),
        "cards": open_cards,
        "new_cards": [c for c in open_cards if c["updated_at"] >= since - 1],
        "tasks": store.rows("SELECT * FROM tasks WHERE created_at>=? ORDER BY created_at DESC", (since - 1,)),
        "mail": _notable_mail(mail_since, {i for c in open_cards for i in (c.get("sources") or [])
                                           if isinstance(i, int)}),
    }


def _reply_line(c: dict) -> str:
    from .sidekick import extract_draft
    who = re.sub(r"\s+(?:is waiting on a reply|asked you in .*)$", "", c["title"])
    s = c.get("summary") or ""
    line = f"- **{who}** — {s.rstrip('.')}"
    if extract_draft(c.get("body_md") or ""):
        line += " · *reply drafted*"
    return line


def _sections(g: dict) -> list[str]:
    md: list[str] = []
    today = g["today"]

    def section(title: str, lines: list[str]) -> None:
        if lines:
            if md:
                md.append("")
            md.append(f"## {title}")
            md.extend(lines)

    section(f"Today · {today.strftime('%A')}, {dates.month_day(today)}",
            [_event_line(e, g["prepared_events"]) for e in g["events_today"]])
    tm = today + timedelta(days=1)
    section(f"Tomorrow · {tm.strftime('%A')}", [_event_line(e, g["prepared_events"]) for e in g["events_tomorrow"]])
    section("This week", g["week"])
    replies = sorted((c for c in g["cards"] if c["kind"] == "reply"), key=lambda c: (c["priority"], -c["updated_at"]))
    section("People waiting on you", [_reply_line(c) for c in replies[:5]])
    tasks = [c for c in g["cards"] if c["kind"] == "task"]
    tasks.sort(key=lambda c: (c.get("due_ts") is None, c.get("due_ts") or 0))
    lines = []
    for c in tasks[:6]:
        due = c.get("due_ts")
        when = ""
        if due:
            dd = dates.to_date(due)
            when = f" — {'overdue since ' if dd < today else 'due '}{dates.fmt_day(dd)}"
        else:
            m = re.search(r"— to ([^.]+)\.", c.get("summary") or "")
            when = f" — to {m.group(1)}" if m else ""
        lines.append(f"- {c['title']}{when}")
    section("Your commitments", lines)
    prepared = []
    for c in g["new_cards"]:
        if c["kind"] == "meeting_prep":
            prepared.append(f"Meeting brief — {c['title'].removeprefix('Prep: ')}")
        elif c["kind"] == "travel" and any(a.get("type") == "open" for a in c.get("actions") or []):
            prepared.append(f"Itinerary — {c['title']}")
    for t in g["tasks"]:
        if t["kind"] == "expense_report":
            prepared.append(f"Expense report waiting for your approval — {t['title'].removeprefix('Expense report ')}")
        elif t["status"] in ("awaiting_approval", "draft"):
            prepared.append(f"{t['title']} (waiting for you)")
    section("Prepared overnight", [f"- {p}" for p in prepared])
    subs = [c for c in g["cards"] if c["kind"] == "subscription"]
    section("Renewals", [f"- {c['title']}" + (f" — {c['summary'].split('. ', 1)[1].rstrip('.')}"
                                              if '. ' in c["summary"] else "") for c in subs])
    travel = [c for c in g["cards"] if c["kind"] == "travel"]
    section("Travel", [f"- **{c['title']}** — {c['summary']}" for c in travel])
    digest = [c for c in g["cards"] if c["kind"] == "digest"]
    for c in digest[:1]:
        section("Also worth a look", [ln for ln in c["body_md"].splitlines() if ln.startswith("- ")])
    section("Notable new mail", [f"- **{it['title'][:90]}** — {prep.person_name(it.get('author'))}"
                                 for it in g["mail"]])
    return md


def _replies(g: dict) -> list[dict]:
    return [c for c in g["cards"] if c["kind"] == "reply"]


def _template_intro(g: dict) -> str:
    bits = []
    n = len(g["events_today"])
    if n:
        first = g["events_today"][0]
        at = "" if (first.get("meta") or {}).get("all_day") else f" at {dates.fmt_time(dates.to_dt(first['ts']))}"
        bits.append(f"You have {n} thing{'s' * (n != 1)} on your calendar today, starting with "
                    f"{first['title']}{at}.")
    elif g.get("has_calendar", True):
        bits.append("Your calendar is clear today.")
    if g["events_tomorrow"]:
        bits.append(f"Tomorrow has {len(g['events_tomorrow'])} more.")
    reps = _replies(g)
    if reps:
        names = [re.sub(r"\s+(?:is waiting on a reply|asked you in .*)$", "", c["title"]) for c in reps[:3]]
        bits.append(f"{len(reps)} {'people are' if len(reps) != 1 else 'person is'} waiting on a reply "
                    f"({', '.join(names)}).")
    urgent = [c for c in g["cards"] if c["priority"] == 1 and c["kind"] != "reply"]
    if urgent:
        bits.append("Most pressing: " + "; ".join(c["title"] for c in urgent[:3]) + ".")
    elif g["cards"] and not reps:
        bits.append(f"Sidekick has {len(g['cards'])} card{'s' * (len(g['cards']) != 1)} for you.")
    tasks = [c for c in g["cards"] if c["kind"] == "task"]
    if tasks and not urgent:
        bits.append(f"You have {len(tasks)} open promise{'s' * (len(tasks) != 1)} — first up: {tasks[0]['title']}.")
    if not bits:
        bits.append("Nothing needs you this morning: no one is waiting on a reply and there's nothing due.")
    return " ".join(bits)


def _facts(g: dict) -> list[str]:
    f = []
    for e in g["events_today"]:
        f.append(f"Today: {schedule.fmt_event(e, True)}")
    for e in g["events_tomorrow"][:4]:
        f.append(f"Tomorrow: {schedule.fmt_event(e, True)}")
    for c in _replies(g)[:3]:
        f.append(f"Waiting on your reply: {c['title']} — {c.get('summary') or ''}")
    for c in g["cards"]:
        if c["kind"] == "task":
            f.append(f"Your commitment: {c['title']}")
        elif c["kind"] not in ("reply",) and c["priority"] == 1:
            f.append(f"Important: {c['title']}" + (f" — {c['summary']}" if c.get("summary") else ""))
    for c in g["cards"]:
        if c["kind"] == "digest":
            f += [ln[2:] for ln in c["body_md"].splitlines() if ln.startswith("- ")][:4]
    return [x[:240] for x in f[:16]]


_ALLOWED_CAPS = {"today", "tomorrow", "tonight", "you", "your", "you're", "you've", "i", "it", "it's", "there", "also",
                 "and", "but", "then", "after", "before", "first", "next", "this", "that", "the", "a", "an", "no",
                 "nothing", "don't", "remember", "plus", "finally", "meanwhile", "later", "morning", "evening",
                 "afternoon", "busy", "quiet", "light", "monday", "tuesday", "wednesday", "thursday", "friday",
                 "saturday", "sunday", "am", "pm", "with", "on", "at", "in", "for", "to", "of", "be", "is", "are",
                 "if", "so", "make", "keep", "give", "start", "end"}


ADVICE_RX = re.compile(r"\b(?:be sure to|make sure|don'?t forget|remember to|consider|you might want|you may want|"
                       r"try to|plan to|plan ahead|be prepared|wrap up|get ready|prepare for|it'?s a good idea|"
                       r"leaving your|giving you time|so you can)\b", re.I)


NO_CAL_RX = re.compile(r"\b(?:calendar|schedule|day (?:is|looks) (?:open|free|clear|light|quiet)|rest of (?:your|the) day"
                       r"|free (?:today|day)|nothing (?:else )?(?:on|planned))\b", re.I)


def grounded(text: str, facts_text: str) -> bool:
    """Numbers and capitalised names in the intro must appear in the facts."""
    hay = facts_text.lower()
    for n in re.findall(r"\d+", text):
        if n not in hay:
            return False
    for w in re.findall(r"\b[A-Z][\w'’&.-]*", text):
        lw = w.lower().strip(".'’")
        if lw in _ALLOWED_CAPS or lw in hay or lw.rstrip("s") in hay:
            continue
        return False
    return True


def _llm_intro(g: dict, sections_md: str) -> str | None:
    system = ("You write the opening of the user's morning briefing: two or three short, warm, factual sentences. "
              "Lead with what matters most (someone waiting on a reply, a promise due soon, a clash or early start, "
              "money or travel), then the shape of the day. Use ONLY the numbered facts — refer to events by their "
              "exact titles and don't guess what they are; no new names, numbers or times; no advice or suggestions; "
              "no greeting, lists or headings. Speak to the user as \"you\".")
    facts = _facts(g)
    top = [c["title"] + (f" — {c['summary']}" if c.get("summary") else "") for c in g["cards"] if c["priority"] == 1]
    if not facts and not top:
        return None
    lines = facts + [f"Important: {t[:200]}" for t in top[:4] if not any(t[:40] in f for f in facts)]
    prompt = f"Today is {g['today'].strftime('%A')}.\n\nFacts:\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(lines, 1))
    if not g.get("has_calendar", True):
        prompt += "\n\nNo calendar is connected: say nothing about the user's schedule or how free the day is."
    try:
        text = models.chat([{"role": "user", "content": prompt}], role="smart", system=system).strip()
    except models.ModelUnavailable:
        return None
    text = re.sub(r"^(good (morning|afternoon|evening)[^.!]*[.!]\s*)", "", text, flags=re.I).strip()
    if not text or len(text) > 700 or text.startswith("#") or "\n- " in text:
        return None
    if not grounded(text, "\n".join(lines) + "\n" + sections_md + f"\n{g['today'].strftime('%A')}"):
        return None
    if ADVICE_RX.search(text):
        return None      # the intro reports; it doesn't coach
    if not g.get("has_calendar", True) and NO_CAL_RX.search(text):
        return None      # no calendar connected: we know nothing about how busy the day is
    return text


def build_briefing(progress: Callable[[str], None] | None = None, llm: bool = True) -> str:
    g = gather()
    sections = _sections(g)
    sections_md = "\n".join(sections)
    intro = _llm_intro(g, sections_md) if llm else None
    if intro is None:
        intro = _template_intro(g)
    name = _first_name()
    md = f"# {_greeting()}{', ' + name if name else ''}\n\n{intro}\n" + (f"\n{sections_md}\n" if sections_md else "")
    store.save_briefing(g["today"].isoformat(), md)
    if progress:
        progress(f"briefing saved for {g['today'].isoformat()}")
    return md

