"""The morning briefing.

    build_briefing(progress=None, llm=True) -> markdown   (also saved: store.save_briefing(today, md))

Sections: schedule today / tomorrow, what Sidekick prepared overnight, renewals, travel,
commitments due, notable new mail. The smart model writes only a short intro paragraph from
those facts; without it a deterministic template does.
"""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Callable

from .. import config, models, store
from . import dates, prep

DAY = 86400
NOISE_RX = re.compile(r"unsubscribe|newsletter|no-?reply|noreply|notifications?@|digest|promo|marketing|"
                      r"mailer-daemon|view (this|it) in your browser|% off|sale ends", re.I)


def _greeting() -> str:
    h = dates.local_now().hour  # built overnight, read in the morning
    return "Good morning" if h < 12 else ("Good afternoon" if h < 18 else "Good evening")


def _first_name() -> str | None:
    p = store.profile()
    name = p.get("first_name") or p.get("name") or p.get("full_name")
    return name.split()[0] if name else None


def _events(day) -> list[dict]:
    a = dates.day_start(day)
    return store.items_between(a, a + DAY, ["event"])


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


def _notable_mail(since: float, exclude: set[int] = frozenset()) -> list[dict]:
    rows = store.rows("SELECT * FROM items WHERE kind='email' AND ts>=? AND ts<=? ORDER BY ts DESC LIMIT 200",
                      (since, config.now() + 3600))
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
    return {
        "today": today, "events_today": [e for e in _events(today) if e["ts"] >= now - 2 * 3600 or
                                         (e.get("meta") or {}).get("all_day")] or _events(today),
        "events_tomorrow": _events(today + timedelta(days=1)), "prepared_events": prepared_events,
        "cards": open_cards,
        "new_cards": [c for c in open_cards if c["updated_at"] >= since - 1],
        "tasks": store.rows("SELECT * FROM tasks WHERE created_at>=? ORDER BY created_at DESC", (since - 1,)),
        "mail": _notable_mail(mail_since, {i for c in open_cards for i in (c.get("sources") or [])
                                           if isinstance(i, int)}),
    }


def _sections(g: dict) -> list[str]:
    md: list[str] = []
    today = g["today"]
    md.append(f"## Today · {today.strftime('%A')}, {dates.month_day(today)}")
    md += [_event_line(e, g["prepared_events"]) for e in g["events_today"]] or ["- Nothing on your calendar."]
    if g["events_tomorrow"]:
        md += ["", "## Tomorrow"] + [_event_line(e, g["prepared_events"]) for e in g["events_tomorrow"]]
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
    if prepared:
        md += ["", "## Prepared overnight"] + [f"- {p}" for p in prepared]
    subs = [c for c in g["cards"] if c["kind"] == "subscription"]
    if subs:
        md += ["", "## Renewals"] + [f"- {c['title']}" + (f" — {c['summary'].split('. ', 1)[1].rstrip('.')}"
                                                         if '. ' in c["summary"] else "") for c in subs]
    travel = [c for c in g["cards"] if c["kind"] == "travel"]
    if travel:
        md += ["", "## Travel"] + [f"- **{c['title']}** — {c['summary']}" for c in travel]
    tasks = [c for c in g["cards"] if c["kind"] == "task"]
    if tasks:
        md += ["", "## Commitments due"]
        for c in tasks:
            due = c.get("due_ts")
            when = ""
            if due:
                dd = dates.to_date(due)
                when = f" — {'overdue since ' if dd < today else 'due '}{dates.fmt_day(dd)}"
            md.append(f"- {c['title']}{when}")
    digest = [c for c in g["cards"] if c["kind"] == "digest"]
    for c in digest[:1]:
        md += ["", "## Also worth a look"] + [ln for ln in c["body_md"].splitlines() if ln.startswith("- ")]
    if g["mail"]:
        md += ["", "## Notable new mail"]
        for it in g["mail"]:
            md.append(f"- **{it['title'][:90]}** — {prep.person_name(it.get('author'))}")
    return md


def _template_intro(g: dict) -> str:
    bits = []
    n = len(g["events_today"])
    if n:
        first = g["events_today"][0]
        bits.append(f"You have {n} thing{'s' * (n != 1)} on your calendar today, starting with "
                    f"{first['title']} at {dates.fmt_time(dates.to_dt(first['ts']))}.")
    else:
        bits.append("Your calendar is clear today.")
    if g["events_tomorrow"]:
        bits.append(f"Tomorrow has {len(g['events_tomorrow'])} more.")
    urgent = [c for c in g["cards"] if c["priority"] == 1]
    if urgent:
        bits.append("Most pressing: " + "; ".join(c["title"] for c in urgent[:3]) + ".")
    elif g["cards"]:
        bits.append(f"Sidekick has {len(g['cards'])} card{'s' * (len(g['cards']) != 1)} for you.")
    return " ".join(bits)


def _llm_intro(g: dict, sections_md: str) -> str | None:
    system = ("You write the opening paragraph of the user's morning briefing: two or three short, warm, factual "
              "sentences. Lead with the most important items listed first (deadlines in the next day or two, "
              "meetings with people outside the company, money at stake, travel gaps), not routine meetings. Use "
              "only facts given below — no new facts, no greeting, no lists, no headings. Speak to the user as "
              "\"you\".")
    top = [c["title"] + (f" — {c['summary']}" if c.get("summary") else "") for c in g["cards"] if c["priority"] == 1]
    prompt = ("Most important, in order:\n" + "\n".join(f"- {t[:240]}" for t in top[:6]) + "\n\n" if top else "") + \
        f"Today is {g['today'].strftime('%A')}.\n\nFull briefing:\n{sections_md}"
    try:
        text = models.chat([{"role": "user", "content": prompt}], role="smart", system=system).strip()
    except models.ModelUnavailable:
        return None
    text = re.sub(r"^(good (morning|afternoon|evening)[^.!]*[.!]\s*)", "", text, flags=re.I).strip()
    if not text or len(text) > 900 or text.startswith("#"):
        return None
    return text


def build_briefing(progress: Callable[[str], None] | None = None, llm: bool = True) -> str:
    g = gather()
    sections = _sections(g)
    sections_md = "\n".join(sections)
    intro = _llm_intro(g, sections_md) if llm else None
    if intro is None:
        intro = _template_intro(g)
    name = _first_name()
    md = f"# {_greeting()}{', ' + name if name else ''}\n\n{intro}\n\n{sections_md}\n"
    store.save_briefing(g["today"].isoformat(), md)
    if progress:
        progress(f"briefing saved for {g['today'].isoformat()}")
    return md
