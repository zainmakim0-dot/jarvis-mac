"""Answer questions from the knowledge base, with citations.

    ask(question, k=8) -> {"answer": str, "citations": [{"n", "item_id", "title", "source", "kind", "ts"}]}

Retrieval = hybrid search (plus a time-filtered pass when the question names a time — "next
week", "tomorrow", "on Friday" — and, for schedule-type questions, the structured facts and
calendar events in that window). The smart model answers only from the numbered context and
cites [n]. If the model can't be reached, the top hits are returned as the answer with a note.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .. import models, store
from . import dates
from .search import search, terms

SCHEDULE_RX = re.compile(
    r"\b(when|what time|schedule|calendar|meeting|meetings|call|flight|flights|fly|flying|trip|travel|hotel|"
    r"check[- ]?in|renew\w*|due|deadline|appointment|busy|free|agenda|depart\w*|arriv\w*|book\w*|"
    r"subscriptions?|bills?|pay\w*|promis\w*|commit\w*|owe)\b", re.I)
KIND_HINTS = {
    "flight": ("flight",), "fly": ("flight",), "flying": ("flight",), "plane": ("flight",),
    "hotel": ("hotel",), "stay": ("hotel",), "trip": ("flight", "hotel", "car"), "travel": ("flight", "hotel", "car"),
    "car": ("car",), "rental": ("car",), "renew": ("subscription",), "subscription": ("subscription",),
    "subscriptions": ("subscription",), "receipt": ("receipt",), "expense": ("receipt",), "spent": ("receipt",),
    "promise": ("task",), "promised": ("task",), "commit": ("task",), "owe": ("task",), "todo": ("task",),
    "send": ("task",), "due": ("task", "subscription"),
}
SYSTEM = """You are Sentient, a private assistant running on the user's own Mac. You answer questions about the
user's life using ONLY the numbered context below (their emails, messages, notes, calendar, files and facts
extracted from them).

Rules:
- Use only facts stated in the context. Never guess dates, amounts, names or times.
- Cite the source of every fact with its number in square brackets, like [2] or [1][3].
- If the context does not contain the answer, say plainly that you couldn't find it in their data
  (you may mention what related things you did find).
- Be brief and direct: one to four sentences, or a short bullet list when listing several things.
- When the question asks for several things ("what did I promise", "which subscriptions", "what's on"),
  list EVERY matching item in the context, not just the first or most relevant one.
- Write dates in a friendly way relative to today (e.g. "next Tuesday, Oct 27").
- Address the user as "you"."""


# ---------------------------------------------------------------- time phrases

def time_window(question: str, ref: date | None = None) -> tuple[float | None, float | None, str | None]:
    """(since, until, label) for the first time phrase in the question, else (None, None, None)."""
    ref = ref or dates.today()
    q = question.lower()

    def rng(a: date, b: date, label: str):
        return dates.day_start(a), dates.day_start(b), label

    monday = ref - timedelta(days=ref.weekday())
    if re.search(r"\bnext week\b", q):
        a = monday + timedelta(days=7)
        return rng(a, a + timedelta(days=7), "next week")
    if re.search(r"\bthis week\b|\bthe rest of the week\b", q):
        return rng(ref, monday + timedelta(days=7), "this week")
    if re.search(r"\blast week\b", q):
        a = monday - timedelta(days=7)
        return rng(a, monday, "last week")
    if re.search(r"\b(next|coming) (few|couple of) days\b|\bsoon\b|\bupcoming\b|\bcoming up\b", q):
        return rng(ref, ref + timedelta(days=7), "the next few days")
    if re.search(r"\bnext month\b", q):
        a = date(ref.year + (ref.month == 12), ref.month % 12 + 1, 1)
        b = date(a.year + (a.month == 12), a.month % 12 + 1, 1)
        return rng(a, b, "next month")
    if re.search(r"\bthis month\b", q):
        b = date(ref.year + (ref.month == 12), ref.month % 12 + 1, 1)
        return rng(date(ref.year, ref.month, 1), b, "this month")
    if re.search(r"\blast month\b", q):
        b = date(ref.year, ref.month, 1)
        a = date(b.year - (b.month == 1), (b.month - 2) % 12 + 1, 1)
        return rng(a, b, "last month")
    if re.search(r"\b(this|next|over the) weekend\b", q):
        sat = ref + timedelta(days=(5 - ref.weekday()) % 7)
        if "next weekend" in q:
            sat += timedelta(days=7)
        return rng(sat, sat + timedelta(days=2), "the weekend")
    hits = dates.find_dates(question, ref)
    if hits:
        d = hits[0].date
        return rng(d, d + timedelta(days=1), dates.fmt_day(d, ref))
    return None, None, None


# ---------------------------------------------------------------- context

def _fmt_ts(ts: float, kind: str) -> str:
    dt = dates.to_dt(ts)
    if kind == "event":
        return f"{dates.short_date(dt.date())} {dates.fmt_time(dt)}"
    return dt.date().isoformat()


def _person(author: str | None) -> str:
    if not author:
        return ""
    m = re.match(r'\s*"?([^"<]+?)"?\s*<([^>]+)>', author)
    return f"{m.group(1).strip()} <{m.group(2)}>" if m else author


def _fact_line(x: dict) -> str:
    d = x.get("data") if isinstance(x.get("data"), dict) else {}
    kind = x["kind"]
    keep = {k: v for k, v in d.items() if v not in (None, "", [], {})}
    if kind == "task":
        # a commitment the user made; "from" is the person who asked, i.e. who it is owed to
        kind = "commitment the user made"
        if "from" in keep:
            keep["promised_to"] = keep.pop("from")
    return f"{kind}: " + "; ".join(f"{k}={v}" for k, v in keep.items())


def _excerpt(item: dict, snippet: str, chunk_text: str | None, limit: int = 1400) -> str:
    body = (item.get("body") or "").strip()
    if len(body) <= limit:
        return body
    if chunk_text:
        t = chunk_text.split("\n", 1)[1] if chunk_text.startswith("[") and "\n" in chunk_text else chunk_text
        return t[:limit]
    return snippet or body[:limit]


def _chunk(cid: int | None) -> str | None:
    if cid is None:
        return None
    r = store.one("SELECT text FROM chunks WHERE id=?", (cid,))
    return r["text"] if r else None


def gather(question: str, k: int = 8) -> list[dict]:
    """Context entries [{item, snippet, chunk_id, facts: [...]}] best first, deduped by item."""
    since, until, _label = time_window(question)
    entries: dict[int, dict] = {}
    order: list[int] = []

    def add(item: dict, snippet: str = "", chunk_id=None, fact: dict | None = None, front: bool = False):
        iid = item["id"]
        if iid not in entries:
            entries[iid] = {"item": item, "snippet": snippet, "chunk_id": chunk_id, "facts": []}
            if front:
                order.insert(0, iid)
            else:
                order.append(iid)
        if fact is not None and len(entries[iid]["facts"]) < 4:
            entries[iid]["facts"].append(fact)

    schedule = bool(SCHEDULE_RX.search(question))
    # 1. structured facts relevant to the question (flights, renewals, commitments...)
    words = set(terms(question)) | {w.lower() for w in re.findall(r"[a-zA-Z]+", question)}
    fact_kinds = sorted({kd for w in words for kd in KIND_HINTS.get(w, ())})
    if schedule or fact_kinds:
        fs, fu = since, until
        if fs is None:
            now = dates.day_start(dates.today())
            fs, fu = now - 2 * 86400, now + 45 * 86400
            if any(w in words for w in ("promise", "promised", "commit", "owe", "spent", "expense", "receipt")):
                fs = now - 60 * 86400
        for fk in fact_kinds:
            found = store.extractions(fk, fs, fu)
            if fk == "task":  # commitments without a due date have no ts
                found += store.rows("SELECT x.* FROM extractions x JOIN items i ON i.id=x.item_id WHERE x.kind='task'"
                                    " AND x.ts IS NULL AND i.ts>=? ORDER BY i.ts DESC LIMIT 8", (fs,))
            for x in found[:10]:
                it = store.get_item(x["item_id"])
                if it:
                    add(it, fact=x)
    # 2. time-filtered retrieval + calendar events in the window
    if since is not None:
        for h in search(question, k=max(4, k // 2), since=since, until=until):
            add(h["item"], h["snippet"], h["chunk_id"])
        if schedule:
            for ev in store.items_between(since, until, ["event"])[:8]:
                add(ev)
    # 3. plain hybrid retrieval
    for h in search(question, k=k):
        add(h["item"], h["snippet"], h["chunk_id"])
    # attach any facts extracted from the chosen items
    for iid in order:
        if not entries[iid]["facts"]:
            for x in store.rows("SELECT * FROM extractions WHERE item_id=? LIMIT 3", (iid,)):
                entries[iid]["facts"].append(x)
    return [entries[i] for i in order[: max(k, 10)]]


def build_context(entries: list[dict]) -> str:
    blocks = []
    for n, e in enumerate(entries, 1):
        it = e["item"]
        head = f"[{n}] {it['kind']} · {_fmt_ts(it['ts'], it['kind'])} · {it.get('title') or '(untitled)'}"
        meta = it.get("meta") if isinstance(it.get("meta"), dict) else {}
        if it["kind"] == "email":
            head += f"\nFrom: {'me' if meta.get('from_me') else _person(it.get('author'))}"
            if meta.get("to"):
                head += f"\nTo: {', '.join(map(str, meta['to']))[:200]}"
        elif it["kind"] == "event":
            if meta.get("end"):
                try:
                    head += f"\nEnds: {_fmt_ts(float(meta['end']), 'event')}"
                except (TypeError, ValueError):
                    pass
            if meta.get("location"):
                head += f"\nLocation: {meta['location']}"
            att = [a.get("name") or a.get("email") for a in meta.get("attendees") or [] if isinstance(a, dict)]
            if att:
                head += f"\nAttendees: {', '.join(att)[:200]}"
        facts = "".join(f"\nFact — {_fact_line(x)}" for x in e["facts"])
        text = _excerpt(it, e["snippet"], _chunk(e["chunk_id"]))
        blocks.append(f"{head}{facts}\n{text}".strip())
    return "\n\n".join(blocks)


def _citation(n: int, it: dict) -> dict:
    return {"n": n, "item_id": it["id"], "title": it.get("title") or "(untitled)", "source": it["source"],
            "kind": it["kind"], "ts": it["ts"]}


def _fallback(entries: list[dict], reason: str) -> dict:
    if not entries:
        return {"answer": f"I couldn't reach the language model ({reason}) and found nothing related in your data.",
                "citations": []}
    lines = [f"I couldn't reach the language model ({reason}), so here are the most relevant things I found:", ""]
    for n, e in enumerate(entries[:6], 1):
        it = e["item"]
        snip = e["snippet"] or (it.get("body") or "")[:200]
        fact = f" — {_fact_line(e['facts'][0])}" if e["facts"] else ""
        lines.append(f"{n}. **{it.get('title') or '(untitled)'}** ({it['kind']}, {_fmt_ts(it['ts'], it['kind'])})"
                     f"{fact}: {snip.strip()} [{n}]")
    return {"answer": "\n".join(lines), "citations": [_citation(n, e["item"]) for n, e in enumerate(entries[:6], 1)]}


def ask(question: str, k: int = 8) -> dict:
    question = (question or "").strip()
    if not question:
        return {"answer": "Ask me something about your mail, messages, notes, calendar or files.", "citations": []}
    entries = gather(question, k)
    if not entries:
        return {"answer": "I couldn't find anything about that in your data yet.", "citations": []}
    now = dates.local_now()
    _s, _u, label = time_window(question)
    system = SYSTEM + (f"\n\nToday is {now.strftime('%A, %B')} {now.day}, {now.year}; the time is "
                       f"{dates.fmt_time(now)}.")
    if label:
        _s, _u = dates.to_date(_s), dates.to_date(_u - 1)
        span = dates.short_date(_s) if _s == _u else f"{dates.short_date(_s)} through {dates.short_date(_u)}"
        system += (f" The question is about {label}: {span}. Anything dated outside that range is not part of"
                   f" the answer (you may mention it separately only if it helps).")
    prompt = f"Context:\n\n{build_context(entries)}\n\nQuestion: {question}"
    try:
        answer = models.chat([{"role": "user", "content": prompt}], role="smart", system=system).strip()
    except models.ModelUnavailable as e:
        return _fallback(entries, str(e))
    cited = sorted({int(n) for n in re.findall(r"\[(\d{1,2})\]", answer) if 1 <= int(n) <= len(entries)})
    # some models write [1, 3] or [1-2]
    for a, b in re.findall(r"\[(\d{1,2})\s*[-–,]\s*(\d{1,2})\]", answer):
        cited = sorted(set(cited) | {int(a), int(b)} & set(range(1, len(entries) + 1)))
    citations = [_citation(n, entries[n - 1]["item"]) for n in cited]
    return {"answer": answer, "citations": citations}
