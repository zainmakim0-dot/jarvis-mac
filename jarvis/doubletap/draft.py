"""Draft the reply the user would write, in their voice.

    draft_reply(context, instructions=None, stream=None) -> {"text", "recipient", "kind",
        "examples_used", "kb_hits", "model", "ms", ...}

`context` is a `context.Context` or a dict with the same fields (the server passes
{thread, recipient?, kind?, instructions?, field_text?}). The model is
settings.doubletap.model_role; if it can't be reached a `DraftError` (a ModelUnavailable) is
raised with a message the UI can show as-is.
"""
from __future__ import annotations

import json as _json
import re
import time
from datetime import datetime

import httpx

from .. import config, models, store
from . import voice
from .context import Context
from .guard import unsupported_specifics
from .textutil import display_name, email_of, first_name, split_quote, strip_signoff, word_count


class DraftError(models.ModelUnavailable):
    """Drafting failed in a way the user should be told about (model off, not pulled, cloud off)."""


# ---------------------------------------------------------------- constraints from the stats

def _recipient_type(ctx: Context, ident: dict) -> str:
    if ctx.kind != "email":
        return "message"
    rt = voice.recipient_type(ctx.recipient_email or ctx.recipient, ident)
    return rt if rt != "unknown" else "external"


def _habit(entries_by_type: dict, rt: str, min_n: int = 3):
    """Most common form for this recipient type (falls back to 'all')."""
    for key in (rt, "all"):
        e = (entries_by_type or {}).get(key) or []
        n = sum(x["count"] for x in e)
        if e and n >= min_n:
            return e[0]["form"], e[0]["share"], n
    return None, 0.0, 0


def constraints(ctx: Context, profile: dict) -> dict:
    """Hard constraints for this draft, derived from the user's measured habits."""
    ident = profile.get("user") or voice.me()
    channel = voice.channel_of(ctx.kind)
    st = (profile.get("stats") or {}).get(channel) or {}
    rt = _recipient_type(ctx, ident)
    L = st.get("length_words") or {}
    if L:
        target = max(int(L.get("median", 0)), 2)
        lo = max(1, int(L.get("p25", target // 2)))
        hi = max(int(L.get("p90", target * 2)), target + 4)
    else:
        target, lo, hi = (60, 25, 140) if channel == "email" else (12, 3, 35)
    g, gshare, _ = _habit(st.get("greetings"), rt)
    s, sshare, _ = _habit(st.get("signoffs"), rt)
    cap = st.get("capitalised_start")
    return {"channel": channel, "recipient_type": rt, "target_words": target, "min_words": lo, "max_words": hi,
            "greeting": g, "greeting_share": gshare, "signoff": s, "signoff_share": sshare,
            "lowercase": cap is not None and cap < 0.3, "user": ident,
            "emoji": (st.get("emoji") or {}), "punctuation": st.get("punctuation") or {},
            "phrases": [p["phrase"] for p in (st.get("phrases") or [])[:8]],
            "contractions": st.get("contractions")}


def _constraint_text(c: dict, ctx: Context) -> str:
    name = c["user"].get("first") or "the user"
    rfirst = first_name(ctx.recipient) or first_name(ctx.recipient_email)
    out = [f"- Length: about {c['target_words']} words (stay between {c['min_words']} and {c['max_words']} words; "
           f"shorter is better than longer)."]
    g = c.get("greeting")
    if g and c["greeting_share"] >= 0.4:
        if g == "none":
            out.append("- No greeting line: start straight in.")
        else:
            show = g.replace("{name}", rfirst or "[name]")
            out.append(f"- Open with exactly: {show}" + ("" if rfirst else " (use their first name)"))
    s = c.get("signoff")
    if s and c["signoff_share"] >= 0.4:
        out.append("- No sign-off and don't sign your name." if s == "none" else
                   "- End with exactly this sign-off on its own line(s):\n" + s)
    if c.get("lowercase"):
        out.append(f"- Write in lowercase like {name} does (they rarely capitalise).")
    p = c.get("punctuation") or {}
    if p.get("em_dash", 0) >= 0.2:
        out.append("- Use em dashes (—) the way they do.")
    if p.get("exclamation", 1) < 0.1:
        out.append("- No exclamation marks.")
    if p.get("ends_without_period", 0) >= 0.5 and c["channel"] == "message":
        out.append("- Leave off the final full stop.")
    em = c.get("emoji") or {}
    if em.get("rate", 0) >= 0.15 and em.get("top"):
        out.append(f"- An emoji is fine where natural ({' '.join(em['top'][:4])}).")
    elif em.get("rate", 1) < 0.05:
        out.append("- No emoji.")
    if c.get("contractions") is not None and c["contractions"] >= 0.6:
        out.append("- Use contractions (I'm, don't, can't).")
    if c.get("phrases"):
        out.append("- Phrases they often use (only where natural, never forced): " +
                   ", ".join(f"“{x}”" for x in c["phrases"]))
    return "\n".join(out)


# ---------------------------------------------------------------- knowledge base facts

def _search(query: str, k: int) -> list[dict]:
    try:
        from ..intel.search import search  # B's hybrid search, when present
        return search(query, k=k) or []
    except ImportError:
        pass
    except Exception:
        return []
    toks = [t for t in re.findall(r"[A-Za-z0-9]{3,}", query.lower()) if t not in voice.STOP][:24]
    if not toks:
        return []
    q = " OR ".join(f'"{t}"' for t in dict.fromkeys(toks))
    try:
        rs = store.rows("SELECT items.*, bm25(items_fts) AS rank, snippet(items_fts, 1, '', '', '…', 24) AS snip "
                        "FROM items_fts JOIN items ON items.id = items_fts.rowid WHERE items_fts MATCH ? "
                        "ORDER BY rank LIMIT ?", (q, k))
    except Exception:
        return []
    return [{"item": {k2: v for k2, v in r.items() if k2 not in ("rank", "snip")}, "score": -float(r["rank"]),
             "snippet": r["snip"]} for r in rs]


def _fmt_ts(ts: float | None) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%a %d %b %Y %H:%M").replace(" 00:00", "")


SCHEDULING = re.compile(r"\b(move|reschedul|push|postpone|earlier|later|another time|available|availability|free|"
                        r"meet|call|coffee|catch up|slot)\w*", re.I)


def free_slots(now: float, days: int = 6, start_h: int = 9, end_h: int = 18, min_minutes: int = 60,
               max_slots: int = 8) -> list[str]:
    """Free working-hour blocks over the next workdays, from calendar events in the KB."""
    from datetime import timedelta
    try:
        evs = store.rows("SELECT ts, meta FROM items WHERE kind='event' AND ts>=? AND ts<? ORDER BY ts",
                         (now - 86400, now + (days + 3) * 86400))
    except Exception:
        return []
    busy = []
    for e in evs:
        m = e.get("meta") or {}
        start = float(e["ts"])
        end = m.get("end") if isinstance(m.get("end"), (int, float)) else start + 3600
        if m.get("all_day"):
            continue   # all-day events (holidays, trips) don't block hours here
        busy.append((start, float(end)))
    out = []
    day = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    checked = 0
    while checked < days and len(out) < max_slots:
        day = day + timedelta(days=1) if checked or datetime.fromtimestamp(now).hour >= end_h - 1 else day
        checked += 1
        if day.weekday() >= 5:
            continue
        ws = max(day.replace(hour=start_h).timestamp(), now + 1800)
        we = day.replace(hour=end_h).timestamp()
        cur = ws
        for bs, be in sorted(busy):
            if be <= cur or bs >= we:
                continue
            if bs - cur >= min_minutes * 60:
                out.append((cur, bs))
            cur = max(cur, be)
        if we - cur >= min_minutes * 60:
            out.append((cur, we))
    def fmt(a, b):
        da, db = datetime.fromtimestamp(a), datetime.fromtimestamp(b)
        # round the start up to the next half hour
        if da.minute not in (0, 30):
            da = da.replace(minute=30 if da.minute < 30 else 0, second=0) + (timedelta(hours=1) if da.minute > 30 else timedelta())
        return f"{da.strftime('%a %d %b')} {da.strftime('%H:%M')}–{db.strftime('%H:%M')}"
    return [fmt(a, b) for a, b in out[:max_slots]]


def kb_facts(ctx: Context, k: int = 6) -> list[dict]:
    """Relevant facts: hits for the thread + recipient, upcoming events with them, open commitments."""
    now = config.now()
    out: list[dict] = []
    seen: set = set()
    rname = display_name(ctx.recipient) if ctx.recipient else ""
    remail = ctx.recipient_email or email_of(ctx.recipient)

    def add(item: dict, text: str, why: str):
        iid = item.get("id")
        if iid in seen:
            return
        if item.get("kind") == "event" and any(o["kind"] == "event" and o["title"] == item.get("title") for o in out):
            return
        seen.add(iid)
        out.append({"item_id": iid, "title": item.get("title", ""), "kind": item.get("kind", ""),
                    "ts": item.get("ts"), "why": why, "text": text})

    # upcoming events with this person
    if rname or remail:
        try:
            for ev in store.rows("SELECT * FROM items WHERE kind='event' AND ts>=? AND ts<? ORDER BY ts LIMIT 200",
                                 (now - 3600, now + 30 * 86400)):
                blob = (_json.dumps(ev.get("meta"), default=str) + " " + (ev.get("body") or "") + " " +
                        " ".join(ev.get("participants") or [])).lower()
                if (remail and remail in blob) or (rname and len(rname) > 3 and rname.lower() in blob):
                    if any(o.get("title") == ev["title"] for o in out):
                        continue   # recurring: the next one is enough
                    m = ev.get("meta") or {}
                    end = f"–{datetime.fromtimestamp(m['end']).strftime('%H:%M')}" if isinstance(m.get("end"), (int, float)) else ""
                    add(ev, f"Calendar: “{ev['title']}” {_fmt_ts(ev['ts'])}{end}"
                            + (f" at {m['location']}" if m.get("location") else ""), "upcoming event with them")
                    if len(out) >= 3:
                        break
        except Exception:
            pass
    # scheduling: give the model the user's real free time so it can propose slots
    if SCHEDULING.search(ctx.thread_text or "") or SCHEDULING.search(ctx.subject or ""):
        slots = free_slots(now)
        if slots:
            out.append({"item_id": None, "title": "free time", "kind": "event", "ts": now, "why": "your free time",
                        "text": "Your free time (from your calendar): " + "; ".join(slots)})
    # open commitments involving them
    try:
        for x in store.extractions("task", since=now - 14 * 86400):
            d = x.get("data") or {}
            src = store.get_item(x["item_id"]) or {}
            parts = " ".join([str(d.get("from") or ""), src.get("author") or "", " ".join(src.get("participants") or [])]).lower()
            if (remail and remail in parts) or (rname and rname.lower() in parts):
                add(src, f"Open commitment: {d.get('text', '')}" + (f" (due {d['due']})" if d.get("due") else ""),
                    "commitment")
    except Exception:
        pass
    # search on the thread + recipient
    q = " ".join(x for x in (ctx.subject, ctx.thread_text[-600:], rname) if x)
    if q.strip():
        for h in _search(q, k + 4):
            it = h.get("item") or {}
            if it.get("kind") in ("email", "message"):
                # skip the thread itself and the user's own texts
                if (it.get("meta") or {}).get("from_me") is True:
                    continue
            snip = (h.get("snippet") or it.get("body") or "")[:300].replace("\n", " ")
            add(it, f"{it.get('kind', '')} “{it.get('title', '')}” ({_fmt_ts(it.get('ts'))}): {snip}", "search")
            if len(out) >= k + 3:
                break
    return out[: k + 3]


# ---------------------------------------------------------------- prompt

RULES = """Rules:
- Output ONLY the reply text itself, exactly as it will be sent. No subject line, no "Here's a draft", no quotation marks around it, no notes or explanations, no markdown.
- Write as {name}, in first person, in their voice (see the style guide and examples). It must read as if {name} typed it.
- Never invent facts, dates, times, deadlines ("by EOD", "tomorrow"), numbers, prices, links, names or commitments that are not in the conversation or the facts given. If the reply needs a specific you don't have, write a short placeholder in square brackets instead, like [time], [day] or [link].
- Only propose a meeting time if the calendar facts show {name} is free then; otherwise use [time].
- Don't add reasons, excuses or dependencies ("once I finish X") that aren't in the conversation or facts. If {name} already promised something in the history with this person, stay consistent with it.
- Don't promise or agree to anything beyond what the conversation and facts support; when unsure what {name} wants, keep it short and non-committal.
- Reply in the same language as the conversation.
- Don't quote or repeat the message you're replying to."""


def system_prompt(profile: dict, ident: dict | None = None) -> str:
    """The part of every draft prompt that doesn't change between conversations (who, today, style guide,
    rules). Kept byte-identical so Ollama can reuse it from cache — the engine pre-reads it while you're at
    the Mac, so a double tap only has to read the conversation."""
    ident = ident or profile.get("user") or voice.me()
    name = ident.get("name") or ident.get("first") or "the user"
    first = ident.get("first") or name
    today = datetime.fromtimestamp(config.now()).strftime("%A %d %B %Y")
    return "\n\n".join([f"You ghost-write replies for {name}. Today is {today}.",
                         "STYLE GUIDE\n" + (voice.full_guide(profile) or "Write plainly and briefly."),
                         RULES.format(name=first)])


def build_prompt(ctx: Context, profile: dict, exs: list, facts: list[dict], instructions: str | None,
                 c: dict) -> tuple[str, str]:
    """(system, user) messages for the model. The system part is the stable, cacheable prefix; everything
    that depends on this conversation goes in the user message."""
    ident = c["user"]
    name = ident.get("name") or ident.get("first") or "the user"
    first = ident.get("first") or name
    system = system_prompt(profile, ident)
    sys_parts = ["HARD CONSTRAINTS (measured from their real messages for this kind of recipient)\n" +
                 _constraint_text(c, ctx)]
    p_max, t_max = (450, 700) if c["channel"] == "email" else (200, 240)
    same = [e for e in exs if getattr(e, "same_recipient", False)]
    other = [e for e in exs if not getattr(e, "same_recipient", False)]

    def block(i, e):
        p = getattr(e, "prompt", "") or ""
        who = getattr(e, "recipient", "") or "someone"
        b = f"[{i}] to {who}\n"
        b += (f"They wrote:\n{p.strip()[:p_max]}\n{first} replied:\n" if p else f"{first} wrote:\n")
        return b + str(e).strip()[:t_max]

    if same:
        sys_parts.append(f"HISTORY WITH THIS PERSON (real past messages; what {first} said here is true and can "
                         f"be relied on)\n\n" + "\n\n".join(block(i, e) for i, e in enumerate(same, 1)))
    if other:
        sys_parts.append("STYLE EXAMPLES (other conversations: match the voice, never use their facts)\n\n" +
                         "\n\n".join(block(i, e) for i, e in enumerate(other, len(same) + 1)))
    u = list(sys_parts)
    channel = {"email": "an email", "message": "a text message", "chat": "a chat message"}.get(ctx.kind, "a message")
    who = ctx.recipient or "the other person"
    u.append(f"Write {name}'s reply ({channel}) to {who}." + (f" Subject: {ctx.subject}" if ctx.subject else ""))
    if facts:
        u.append("FACTS FROM {0}'S RECORDS (use only if directly relevant)\n".format((ident.get('first') or name).upper()) +
                 "\n".join(f"- {f['text']}" for f in facts))
    thread = ctx.thread_text.strip()
    if thread:
        keep = 6000 if c["channel"] == "email" else 1200       # texts: the last few exchanges are what matter
        u.append("CONVERSATION (most recent last)\n<<<\n" + thread[-keep:] + "\n>>>")
    else:
        u.append("(The conversation isn't visible; write a short, sensible reply with [placeholders] for specifics.)")
    typed = (ctx.already_typed or "").strip()
    if typed:
        u.append(f"{ident.get('first') or name} HAS ALREADY STARTED THE REPLY:\n<<<\n{typed[-2000:]}\n>>>\n"
                 "Continue from exactly where it stops. Output only the continuation — don't repeat what's already "
                 "written, and don't add a greeting if there is one.")
    if instructions and instructions.strip():
        u.append(f"{ident.get('first') or name}'s instruction for this reply (follow it): {instructions.strip()}")
    u.append("Before answering, check that every date, time, deadline, number and promise in your reply appears "
             "above; replace any that don't with a [placeholder]. Reply text only:")
    return system, "\n\n".join(u)


# ---------------------------------------------------------------- post-processing

_PREAMBLE = [
    re.compile(r"^\s*(sure|okay|ok|certainly|of course|absolutely|great)[!,.]?\s*(here(?:'s| is)[^\n]*)?\n+", re.I),
    re.compile(r"^\s*(here(?:'s| is)|below is|this is)\b[^\n]{0,80}\b(draft|reply|response|message|email|text)\b[^\n]*\n+", re.I),
    re.compile(r"^\s*\**(draft|reply|response|message|email|text)\**\s*:\s*\n*", re.I),
    re.compile(r"^\s*subject\s*:[^\n]*\n+", re.I),
]
_TRAILER = re.compile(r"\n\s*\n\s*(\(?note:|\(?p\.?s\.? this|feel free to (adjust|modify|edit|tweak)|"
                      r"let me know if you(?:'d| would) like (me to|any|a different)|this (draft|reply|response)|"
                      r"i hope this (draft|helps))[\s\S]*$", re.I)


def postprocess(raw: str, ctx: Context, c: dict, source: str | None = None) -> str:
    t = (raw or "").replace("\r\n", "\n").strip()
    m = re.search(r"```(?:\w+)?\n?([\s\S]*?)```", t)
    if m and len(m.group(1).strip()) > 0.5 * len(re.sub(r"```(?:\w+)?", "", t).strip()):
        t = m.group(1).strip()
    t = t.replace("```", "").strip()
    for _ in range(2):
        for rx in _PREAMBLE:
            t = rx.sub("", t, count=1).strip()
        t = _TRAILER.sub("", t).strip()
        if len(t) > 2 and t[0] in "\"“'" and t[-1] in "\"”'" and t.count(t[0]) <= 2:
            t = t[1:-1].strip()
    # never include the quoted thread
    top, _ = split_quote(t)
    t = top.strip() or t
    if source is not None:
        t, _ = unsupported_specifics(t, source)
    ident = c["user"]
    me_first, me_full = ident.get("first") or "", ident.get("name") or ""
    rfirst = first_name(ctx.recipient) or first_name(ctx.recipient_email)
    if me_first:
        t = re.sub(r"\[(your name|name|my name|sender(?:'s)? name)\]", me_first, t, flags=re.I)
    if rfirst:
        t = re.sub(r"\[(recipient(?:'s)? name|their name|recipient)\]", rfirst, t, flags=re.I)

    typed = (ctx.already_typed or "").rstrip()
    if typed:
        t = _strip_overlap(t, typed)
        # the field already opened the message: no second greeting
        if c.get("greeting") and c["greeting"] != "none":
            t = re.sub(r"^\s*(hi|hey|hello|dear)\b[^\n]{0,30}[,!—–-]\s*\n", "", t, flags=re.I)

    # sign-off: enforce the user's habit for this recipient type
    so, share = c.get("signoff"), c.get("signoff_share", 0)
    if not typed or c["channel"] == "email":
        body, removed = strip_signoff(t, me_first, me_full, generic=True)
        if so and so != "none" and share >= 0.5:
            t = body.rstrip() + "\n\n" + so if c["channel"] == "email" else body.rstrip() + " " + so
        elif so == "none" and share >= 0.6:
            t = body
        elif removed and re.search(r"\[[^\]]*\]", removed):
            t = body  # a generic '[Your Name]' sign-off: drop rather than ship a placeholder signature
    # length band: trim at a sentence boundary, keeping the sign-off
    t = _trim(t, c, me_first, me_full)
    if c.get("lowercase") and t[:1].isupper() and not re.match(r"^(I\b|[A-Z]{2,})", t):
        t = t[0].lower() + t[1:]
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    if typed and t:
        raw_typed = ctx.already_typed or ""
        lines = [ln for ln in raw_typed.strip().splitlines() if ln.strip()]
        if len(lines) == 1 and re.match(r"^(hi|hey|hello|dear|good)\b.{0,30}[,!—–-]?$", lines[0].strip(), re.I) \
                and c["channel"] == "email":
            t = ("" if raw_typed.endswith("\n\n") else "\n" if raw_typed.endswith("\n") else "\n\n") + t
        elif not raw_typed[-1:].isspace():
            t = " " + t   # continuing mid-line
    return t


def _strip_overlap(t: str, typed: str) -> str:
    """If the model repeated what's already in the field, keep only the new part."""
    tl, ty = t.strip(), typed.strip()
    if not ty:
        return t
    if tl.lower().startswith(ty.lower()):
        return tl[len(ty):].lstrip(" ")
    # the model restarted from the field's last line
    last = ty.splitlines()[-1].strip()
    if last and len(last) > 3 and tl.lower().startswith(last.lower()):
        return tl[len(last):].lstrip(" ")
    # longest suffix of typed that's a prefix of t
    for n in range(min(len(ty), 200), 8, -1):
        if tl.lower().startswith(ty[-n:].lower()):
            return tl[n:].lstrip(" ")
    return t


def _trim(t: str, c: dict, me_first: str, me_full: str) -> str:
    limit = int(c["max_words"] * 1.3) + 5
    if word_count(t) <= limit:
        return t
    body, removed = strip_signoff(t, me_first, me_full, generic=False)
    sentences = re.split(r"(?<=[.!?])\s+", body)
    out = []
    for s in sentences:
        if out and word_count(" ".join(out + [s])) > limit:
            break
        out.append(s)
    body = " ".join(out).strip() if out else body
    return body + (("\n\n" if c["channel"] == "email" else " ") + removed if removed else "")


# ---------------------------------------------------------------- model call

_last_timing: dict = {}


def _chat(system: str, user: str, role: str, stream=None) -> str:
    _last_timing.clear()
    msgs = [{"role": "user", "content": user}]
    if stream is None or "chat" in models._overrides:
        out = models.chat(msgs, role=role, system=system, temperature=0.35, timeout=180)
        if stream is not None:
            try:
                stream(out)
            except Exception:
                pass
        return out
    provider, name = models._split(models.model_id(role))
    if provider != "ollama":
        out = models.chat(msgs, role=role, system=system, temperature=0.35, timeout=180)
        try:
            stream(out)
        except Exception:
            pass
        return out
    body = {"model": name, "messages": [{"role": "system", "content": system}] + msgs, "stream": True,
            "options": {"temperature": 0.35, "num_ctx": 16384}, "keep_alive": "30m"}
    parts = []
    try:
        with httpx.stream("POST", f"{models.OLLAMA_URL}/api/chat", json=body, timeout=180) as r:
            if r.status_code == 404:
                raise models.ModelUnavailable(f"ollama model {name!r} not pulled (run: ollama pull {name})")
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                d = _json.loads(line)
                chunk = (d.get("message") or {}).get("content") or ""
                if chunk:
                    parts.append(chunk)
                    try:
                        stream(chunk)
                    except Exception:
                        pass
                if d.get("done"):
                    _last_timing.clear()
                    _last_timing.update({k: round(d.get(k, 0) / 1e6) for k in
                                         ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration")})
                    _last_timing.update(prompt_tokens=d.get("prompt_eval_count"), output_tokens=d.get("eval_count"))
                    break
    except httpx.ConnectError as e:
        raise models.ModelUnavailable(f"can't reach ollama: {e}") from e
    except httpx.TimeoutException as e:
        raise models.ModelUnavailable("ollama timed out") from e
    except httpx.HTTPStatusError as e:
        raise models.ModelUnavailable(f"ollama error {e.response.status_code}") from e
    return "".join(parts)


def effective_kind(ctx: Context) -> str:
    """For apps we can't classify ("other"), decide email vs message style from the situation."""
    if ctx.kind != "other":
        return ctx.kind
    typed = (ctx.already_typed or "").strip()
    if re.match(r"^(hi|hello|dear)\b|^[A-Z][a-z]+ [—–-]\s*$|^[A-Z][a-z]+,\s*$", typed):
        return "email"
    if re.search(r"^(From|Subject):", ctx.thread_text or "", re.M):
        return "email"
    who = ctx.recipient_email or ctx.recipient
    if who:
        try:
            mine = voice.my_texts(recipient=who, limit=60)
            n_email = sum(1 for r in mine if r["channel"] == "email")
            if n_email > len(mine) - n_email:
                return "email"
            if mine:
                return "message"
        except Exception:
            pass
    return "email" if word_count(ctx.thread_text or "") > 60 else "message"


def _ctx(context) -> Context:
    if isinstance(context, Context):
        return context
    if isinstance(context, dict):
        return Context.from_dict(context)
    return Context(thread_text=str(context or ""))


def draft_reply(context, instructions: str | None = None, stream=None, role: str | None = None) -> dict:
    t0 = time.monotonic()
    ctx = _ctx(context)
    if isinstance(context, dict) and not instructions:
        instructions = context.get("instructions")
    s = config.load_settings()
    role = role or s.get("doubletap", {}).get("model_role", "smart")
    profile = voice.voice_profile()
    if ctx.kind == "other":
        ctx.kind = effective_kind(ctx)
    c = constraints(ctx, profile)
    exs = []
    try:
        exs = voice.examples(ctx, k=6 if c["channel"] == "email" else 3)
    except Exception:
        exs = []
    facts = kb_facts(ctx, k=6 if c["channel"] == "email" else 3)
    system, user = build_prompt(ctx, profile, exs, facts, instructions, c)
    try:
        raw = _chat(system, user, role, stream=stream)
    except models.ModelUnavailable as e:
        raise DraftError(f"Couldn't draft a reply: {e}. Check that Ollama is running, or pick another model "
                         f"for Double Tap in Settings.") from e
    source = "\n".join([ctx.subject or "", ctx.thread_text or "", ctx.already_typed or "", instructions or ""] +
                       [f["text"] for f in facts] + [str(e) for e in exs if getattr(e, "same_recipient", False)])
    text = postprocess(raw, ctx, c, source=source)
    try:
        mid = models.model_id(role)
    except Exception:
        mid = role
    return {"text": text, "recipient": ctx.recipient, "kind": ctx.kind, "examples_used": len(exs),
            "kb_hits": [{"item_id": f["item_id"], "title": f["title"], "kind": f["kind"], "ts": f["ts"],
                         "why": f["why"]} for f in facts],
            "model": mid, "ms": int((time.monotonic() - t0) * 1000), "channel": c["channel"],
            "recipient_type": c["recipient_type"], "continuation": bool((ctx.already_typed or "").strip()),
            "insert_after_selection": ctx.insert_after_selection,
            "timing_ms": dict(_last_timing) or None}
