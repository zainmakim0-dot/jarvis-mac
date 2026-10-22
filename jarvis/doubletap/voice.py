"""Learn how the user writes, from their own sent email and "Me:" message lines in the KB.

    my_texts(kind=None, recipient=None, limit=400) -> [dict]      the user's own messages (+ what they answered)
    build_voice_profile(use_llm=True) -> dict                      stats + style guide → home()/voice.json
    voice_profile() -> dict                                        cached load (stats-only build if missing/stale)
    set_notes(notes) -> dict                                       the user's own notes, kept across rebuilds
    examples(context, k=6) -> [Example]                            past replies most like this situation
"""
from __future__ import annotations

import json
import re
import statistics
import time
from collections import Counter

import numpy as np

from .. import config, models, store
from .textutil import (clean_email, dequote, display_name, email_of, first_name, greeting, parse_lines,
                       signoff, split_quote, strip_signature, strip_signoff, word_count)

PERSONAL_DOMAINS = {"gmail.com", "googlemail.com", "icloud.com", "me.com", "mac.com", "outlook.com", "hotmail.com",
                    "live.com", "yahoo.com", "proton.me", "protonmail.com", "fastmail.com", "aol.com", "hey.com"}
STALE_DAYS = 7
_E = "[\U0001F300-\U0001FAFF☀-➿⭐❤]"
EMOJI_RX = re.compile("(?:[\U0001F1E6-\U0001F1FF]{2}|" + _E + "️?[\U0001F3FB-\U0001F3FF]?(?:‍" + _E + "️?)*)")
LAUGH_RX = re.compile(r"\b(haha+|hah|lol|lmao|rofl|hehe+)\b", re.I)
CONTRACTED = re.compile(r"\b(i['’]m|i['’]ve|i['’]ll|i['’]d|don['’]t|can['’]t|won['’]t|isn['’]t|it['’]s|that['’]s|"
                        r"we['’]re|we['’]ll|you['’]re|they['’]re|didn['’]t|doesn['’]t|wasn['’]t|let['’]s|"
                        r"couldn['’]t|wouldn['’]t|shouldn['’]t|there['’]s|what['’]s|haven['’]t|aren['’]t|"
                        r"you['’]ll|we['’]ve|you['’]ve)\b", re.I)
EXPANDED = re.compile(r"\b(i am|i have|i will|i would|do not|cannot|can not|will not|is not|it is|that is|we are|"
                      r"we will|you are|they are|did not|does not|was not|let us|could not|would not|should not|"
                      r"there is|what is|have not|are not|you will|we have|you have)\b", re.I)
STOP = set("a an the and or but to of in on at for with is it this that i you we be are was do have so my me "
           "your our if as by from not just can will".split())


# ---------------------------------------------------------------- identity

def me() -> dict:
    """{name, first, email, domain}: from the profile, else from the user's sent mail."""
    prof = {}
    try:
        prof = store.profile()
    except Exception:
        pass
    name = prof.get("name") or prof.get("full_name") or ""
    email = (prof.get("email") or "").lower()
    if not name or not email:
        authors = Counter()
        for r in store.rows("SELECT author FROM items WHERE kind='email' AND json_extract(meta,'$.from_me') "
                            "IN (1, 'true') AND author IS NOT NULL ORDER BY ts DESC LIMIT 200"):
            authors[r["author"]] += 1
        if authors:
            top = authors.most_common(1)[0][0]
            name = name or display_name(top)
            email = email or email_of(top)
    if "@" in name:
        name = ""
    domain = email.split("@")[-1] if "@" in email else ""
    return {"name": name, "first": first_name(name) if name else "", "email": email, "domain": domain}


def recipient_type(addr: str, ident: dict | None = None) -> str:
    """colleague (same, non-personal domain as the user) | external | unknown."""
    ident = ident or me()
    e = email_of(addr)
    if not e:
        return "unknown"
    dom = ident.get("domain") or ""
    if dom and dom not in PERSONAL_DOMAINS and e.split("@")[-1] == dom:
        return "colleague"
    return "external"


def channel_of(kind: str | None) -> str:
    return "email" if kind == "email" else "message"


# ---------------------------------------------------------------- the user's own texts

def _norm_subject(s: str) -> str:
    return re.sub(r"^\s*((re|fwd?|aw|sv)\s*:\s*)+", "", s or "", flags=re.I).strip().lower()


def _first_to(meta: dict, participants: list, my_email: str) -> str:
    to = meta.get("to")
    if isinstance(to, list):
        to = to[0] if to else ""
    if isinstance(to, str) and to.strip():
        return to.split(",")[0].strip()
    for p in participants or []:
        if email_of(p) and email_of(p) != my_email:
            return p
    return ""


def _matches(rec: dict, recipient: str) -> bool:
    if not recipient:
        return True
    r = recipient.lower().strip()
    e = email_of(recipient)
    if e and e == (rec.get("recipient_email") or ""):
        return True
    name = display_name(recipient).lower()
    cand = [(rec.get("recipient_name") or "").lower(), (rec.get("recipient") or "").lower()] + \
           [str(h).lower() for h in rec.get("handles") or []]
    if name and any(name and (name == c or (len(name) > 3 and c.startswith(name))) for c in cand if c):
        return True
    return any(r == c for c in cand if c)


def my_texts(kind: str | None = None, recipient: str | None = None, limit: int = 400) -> list[dict]:
    """The user's own writing, newest first. Each: {text, prompt, kind, channel, recipient,
    recipient_name, recipient_email, recipient_type, handles, ts, item_id, title}.
    `prompt` is what the text answered (quoted original / the other person's preceding lines)."""
    ident = me()
    want = channel_of(kind) if kind else None
    out: list[dict] = []
    if want in (None, "email"):
        out.extend(_my_emails(ident, limit * 2 if recipient else limit))
    if want in (None, "message"):
        out.extend(_my_messages(ident, limit * 2 if recipient else limit))
    if recipient:
        out = [r for r in out if _matches(r, recipient)]
    out.sort(key=lambda r: r["ts"], reverse=True)
    return out[:limit]


def _my_emails(ident: dict, limit: int) -> list[dict]:
    rows = store.rows("SELECT id, title, body, author, participants, ts, meta FROM items WHERE kind='email' AND "
                      "(json_extract(meta,'$.from_me') IN (1, 'true') OR json_extract(meta,'$.mailbox') LIKE '%Sent%') "
                      "ORDER BY ts DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        meta = r.get("meta") if isinstance(r.get("meta"), dict) else {}
        text = clean_email(r["body"], ident.get("name"))
        if not text.strip():
            continue
        _, quoted = split_quote(r["body"])
        prompt = dequote(quoted) if quoted else _previous_in_thread(r, ident)
        prompt = strip_signature(prompt)[:1500]
        to = _first_to(meta, r.get("participants") or [], ident.get("email", ""))
        out.append({"text": text, "prompt": prompt or "", "kind": "email", "channel": "email", "recipient": to,
                    "recipient_name": display_name(to), "recipient_email": email_of(to),
                    "recipient_type": recipient_type(to, ident), "handles": [], "ts": r["ts"],
                    "item_id": r["id"], "title": r["title"]})
    return out


def _previous_in_thread(r: dict, ident: dict) -> str:
    subj = _norm_subject(r["title"])
    if not subj:
        return ""
    for p in store.rows("SELECT title, body, meta, author FROM items WHERE kind='email' AND ts < ? AND ts > ? "
                        "ORDER BY ts DESC LIMIT 200", (r["ts"], r["ts"] - 45 * 86400)):
        meta = p.get("meta") if isinstance(p.get("meta"), dict) else {}
        if meta.get("from_me") or _norm_subject(p["title"]) != subj:
            continue
        top, _ = split_quote(p["body"])
        return top.strip()[:1500]
    return ""


# Pasted terminal / code / AI-tool output is not how the user writes.
PASTED = re.compile(r"```|[❯⏺⎿│└├✻✓✅⚠]|^\s*(?:\$|>>>|def |class |import |from \S+ import )|[{};]\s*$|"
                    r"\b(?:Traceback|stderr|stdout|npm |pip |uv run|git (?:commit|push|pull))\b", re.M)
MAX_SAMPLE_CHARS = 500
MAX_SAMPLE_WORDS = 80


def _not_my_voice(text: str) -> bool:
    t = (text or "").strip()
    return (not t or len(t) > MAX_SAMPLE_CHARS or len(t.split()) > MAX_SAMPLE_WORDS or bool(PASTED.search(t)))


def _excluded_chats() -> set[str]:
    """Chats that don't show how you write to people: with yourself, or with a bot / assistant."""
    try:
        from ..intel import conversations as conv
        mine = conv.my_handles()
        return {key for key, t in conv.threads(days=3650).items()
                if conv.is_self_chat(t, mine) or conv.is_bot(t)}
    except Exception:  # noqa: BLE001 — never let this stop the voice build
        return set()


def _my_messages(ident: dict, limit: int) -> list[dict]:
    rows = store.rows("SELECT id, title, body, ts, meta FROM items WHERE kind='message' ORDER BY ts DESC LIMIT ?",
                      (max(limit, 50),))
    out = []
    skip = _excluded_chats()
    try:
        from ..intel.conversations import thread_key
    except Exception:  # noqa: BLE001
        thread_key = None
    for r in rows:
        meta = r.get("meta") if isinstance(r.get("meta"), dict) else {}
        if meta.get("from_me") == 0:
            continue
        if skip and thread_key is not None and thread_key(r) in skip:
            continue
        lines = parse_lines(r["body"])
        handles = [str(h) for h in meta.get("handles") or []]
        i, n = 0, len(lines)
        while i < n:
            if lines[i][0].lower() != "me":
                i += 1
                continue
            j = i
            group = []
            while j < n and lines[j][0].lower() == "me":
                group.append(lines[j][1])
                j += 1
            # the other person's lines right before = what this answered (keep the last up to 3)
            k = i - 1
            prev = []
            while k >= 0 and lines[k][0].lower() != "me" and len(prev) < 3:
                prev.insert(0, f"{lines[k][0]}: {lines[k][1]}")
                k -= 1
            text = "\n".join(g for g in group if g)
            if text.strip() and not _not_my_voice(text):
                out.append({"text": text, "prompt": "\n".join(prev), "kind": "message", "channel": "message",
                            "recipient": r["title"], "recipient_name": r["title"],
                            "recipient_email": next((email_of(h) for h in handles if email_of(h)), ""),
                            "recipient_type": "message", "handles": handles, "ts": r["ts"] + i * 0.001,
                            "item_id": r["id"], "title": r["title"], "lines": len(group)})
            i = j
    return out


# ---------------------------------------------------------------- stats

def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    return float(np.percentile(np.asarray(vals, dtype=float), p))


def _share(counter: Counter, total: int) -> list[dict]:
    return [{"form": k, "count": v, "share": round(v / total, 2)} for k, v in counter.most_common(6)] if total else []


def _ngrams(text: str, n: int) -> list[str]:
    toks = re.findall(r"[a-z0-9']+", text.lower().replace("’", "'"))
    return [" ".join(toks[i:i + n]) for i in range(len(toks) - n + 1)]


def _baseline_counts(limit: int = 1500) -> tuple[Counter, int]:
    """Document frequency of n-grams in other people's writing (received mail + their message lines)."""
    c: Counter = Counter()
    docs = 0
    for r in store.rows("SELECT kind, body, meta FROM items WHERE kind IN ('email','message') ORDER BY ts DESC LIMIT ?",
                        (limit,)):
        meta = r.get("meta") if isinstance(r.get("meta"), dict) else {}
        if r["kind"] == "email":
            if meta.get("from_me"):
                continue
            text, _ = split_quote(r["body"])
        else:
            text = "\n".join(t for w, t in parse_lines(r["body"]) if w.lower() != "me")
        grams = set()
        for n in (2, 3, 4):
            grams.update(_ngrams(text[:4000], n))
        c.update(grams)
        docs += 1
    return c, docs


def _proper_nouns(texts: list[str]) -> set[str]:
    """Words the user capitalises mid-sentence (names, days, products) — not style, so not phrases."""
    cap, low = Counter(), Counter()
    for t in texts:
        for sent in re.split(r"(?<=[.!?:—–-])\s+|\n+", t):
            toks = re.findall(r"[A-Za-z][\w']*", sent)
            for w in toks[1:]:
                (cap if w[0].isupper() else low)[w.lower()] += 1
    return {w for w, n in cap.items() if n >= low.get(w, 0) and w != "i"}


def body_only(text: str, first: str | None, full: str | None) -> str:
    """The message without its greeting line and sign-off."""
    lines = (text or "").strip().splitlines()
    if lines and greeting(text) != "none" and len(lines[0].split()) <= 5:
        lines = lines[1:]
    body, _ = strip_signoff("\n".join(lines), first, full, generic=True)
    return body.strip()


SLANG = {"u", "ur", "ya", "yea", "yeah", "ima", "imma", "gonna", "wanna", "lmk", "wyd", "wya", "hbu", "lol", "lmao",
         "haha", "ok", "okay", "k", "kk", "bro", "bruh", "dude", "tho", "rn", "idk", "ngl", "tbh", "omw", "pls",
         "plz", "thx", "ty", "np", "nvm", "btw", "gotta", "lemme", "yo", "aight", "bet", "fr", "nah", "yup", "yep"}


def _phrases(texts: list[str], base: Counter, base_docs: int, top: int = 12) -> list[dict]:
    proper = _proper_nouns(texts)
    mine: Counter = Counter()
    for t in texts:
        grams = set()
        for n in (2, 3, 4):
            grams.update(_ngrams(t, n))
        mine.update(grams)              # count once per message: habits, not repetition
    n_texts = max(len(texts), 1)
    min_count = 2 if len(texts) < 30 else 3
    scored = []
    for g, u in mine.items():
        if u < min_count:
            continue
        toks = g.split()
        if all(t in STOP for t in toks) or toks[0] in ("the", "a", "an", "and", "or", "of") or toks[-1] in STOP:
            continue
        if any(t in proper or any(ch.isdigit() for ch in t) for t in toks):
            continue
        if not any(t in STOP for t in toks) and u < 4:
            continue   # content words ("rollout plan") are topics, not voice
        if sum(t in STOP or t in SLANG for t in toks) * 3 < len(toks):
            continue   # mostly topic words ("tiny bit of snow"): would leak into unrelated replies
        ratio = (u / n_texts) / ((base.get(g, 0) + 0.1) / (base_docs + 1))
        if ratio < 3:
            continue
        scored.append((u * min(ratio, 30) * (1 + 0.4 * (len(toks) - 2)), g, u))
    scored.sort(reverse=True)
    out, kept = [], []
    for _, g, u in scored:
        if any(g in k or k in g for k in kept):
            continue
        kept.append(g)
        out.append({"phrase": g, "count": u})
        if len(out) >= top:
            break
    return out


def _channel_stats(recs: list[dict], ident: dict, base: Counter, base_total: int) -> dict:
    texts = [r["text"] for r in recs]
    n = len(texts)
    if not n:
        return {"n": 0}
    wc = [word_count(t) for t in texts]
    first, full = ident.get("first"), ident.get("name")
    bodies = [body_only(t, first, full) or t for t in texts]
    greet: dict[str, Counter] = {"all": Counter()}
    sign: dict[str, Counter] = {"all": Counter()}
    by_type = Counter()
    for r in recs:
        rt = r.get("recipient_type") or "unknown"
        by_type[rt] += 1
        g, s = greeting(r["text"]), signoff(r["text"], first, full)
        for key in ("all", rt):
            greet.setdefault(key, Counter())[g] += 1
            sign.setdefault(key, Counter())[s] += 1
    cap = [t.lstrip()[:1].isupper() for t in texts if t.strip()[:1].isalpha()]
    sentences = [s for t in texts for s in re.split(r"(?<=[.!?])\s+|\n+", t) if s.strip()[:1].isalpha()]
    lower_i = sum(len(re.findall(r"\bi\b", t)) for t in texts)
    upper_i = sum(len(re.findall(r"\bI\b", t)) for t in texts)
    has = lambda rx: round(sum(1 for t in texts if re.search(rx, t)) / n, 2)
    emojis = Counter(e for t in texts for e in EMOJI_RX.findall(t))
    laughs = Counter(m.lower() for t in texts for m in LAUGH_RX.findall(t))
    contr = sum(len(CONTRACTED.findall(t)) for t in texts)
    expd = sum(len(EXPANDED.findall(t)) for t in texts)
    words_total = max(sum(wc), 1)
    paragraphs = [len([p for p in re.split(r"\n\s*\n", t) if p.strip()]) for t in texts]
    stats = {
        "n": n,
        "by_recipient_type": dict(by_type),
        "length_words": {"median": int(statistics.median(wc)), "p25": int(_pct(wc, 25)), "p75": int(_pct(wc, 75)),
                         "p90": int(_pct(wc, 90)), "max": max(wc)},
        "length_chars_median": int(statistics.median(len(t) for t in texts)),
        "greetings": {k: _share(v, sum(v.values())) for k, v in greet.items()},
        "signoffs": {k: _share(v, sum(v.values())) for k, v in sign.items()},
        "capitalised_start": round(sum(cap) / len(cap), 2) if cap else None,
        "sentence_case": round(sum(1 for s in sentences if s.strip()[0].isupper()) / len(sentences), 2) if sentences else None,
        "lowercase_i": round(lower_i / (lower_i + upper_i), 2) if (lower_i + upper_i) else None,
        "punctuation": {
            "em_dash": has(r"—|\s--\s|\s–\s"),
            "exclamation": has(r"!"),
            "ellipsis": has(r"\.\.\.|…"),
            "question": has(r"\?"),
            "semicolon": has(r";"),
            "exclamations_per_100_words": round(100 * sum(t.count("!") for t in texts) / words_total, 2),
            "ends_without_period": round(sum(1 for t in bodies if t.rstrip()[-1:].isalnum()) / n, 2),
        },
        "emoji": {"rate": round(sum(1 for t in texts if EMOJI_RX.search(t)) / n, 2),
                  "top": [e for e, _ in emojis.most_common(8)]},
        "laughs": [{"form": k, "count": v} for k, v in laughs.most_common(4)],
        "contractions": round(contr / (contr + expd), 2) if (contr + expd) else None,
        "phrases": _phrases(bodies, base, base_total),
        "pattern": {
            "paragraphs_median": int(statistics.median(paragraphs)),
            "ends_with_question": round(sum(1 for t in texts if t.rstrip().endswith("?")) / n, 2),
            "uses_bullets": has(r"(?m)^\s*([-*•]|\d+[.)])\s+\S"),
            "single_line": round(sum(1 for t in texts if "\n" not in t.strip()) / n, 2),
        },
    }
    if recs and "lines" in recs[0]:
        stats["pattern"]["lines_per_burst"] = round(statistics.mean(r.get("lines", 1) for r in recs), 2)
        stats["pattern"]["multi_message_bursts"] = round(sum(1 for r in recs if r.get("lines", 1) > 1) / n, 2)
    return stats


def compute_stats(recs: list[dict] | None = None, ident: dict | None = None) -> dict:
    ident = ident or me()
    recs = my_texts(limit=2000) if recs is None else recs
    base, base_total = _baseline_counts()
    return {ch: _channel_stats([r for r in recs if r["channel"] == ch], ident, base, base_total)
            for ch in ("email", "message")}


# ---------------------------------------------------------------- style guide

def top_form(entries: list[dict] | None, min_share: float = 0.0) -> tuple[str | None, float]:
    if not entries:
        return None, 0.0
    e = entries[0]
    return (e["form"], e["share"]) if e["share"] >= min_share else (None, e["share"])


def stats_guide(stats: dict, ident: dict) -> str:
    """A deterministic style guide written from the stats alone (no model needed)."""
    who = ident.get("first") or "the user"
    out = []
    for ch, label in (("email", "Email"), ("message", "Texts/chat")):
        s = stats.get(ch) or {}
        if not s.get("n"):
            continue
        L = s["length_words"]
        bits = [f"usually {L['p25']}–{L['p75']} words (median {L['median']})"]
        types = [rt for rt in ("colleague", "external") if (s.get("greetings") or {}).get(rt)] if ch == "email" else []
        for rt in (types or ["all"]):
            g, gs = top_form((s.get("greetings") or {}).get(rt))
            so, ss = top_form((s.get("signoffs") or {}).get(rt))
            if g is None:
                continue
            label_rt = {"colleague": "to colleagues", "external": "to external people", "all": ""}[rt]
            gdesc = "no greeting" if g == "none" else f"opens with “{g}”"
            sdesc = "no sign-off" if so in (None, "none") else "signs off “" + so.replace("\n", " / ") + "”"
            bits.append(f"{label_rt + ': ' if label_rt else ''}{gdesc} ({int(gs * 100)}%), {sdesc} ({int(ss * 100)}%)")
        cap = s.get("capitalised_start")
        if cap is not None:
            bits.append("starts with a capital letter" if cap >= 0.7 else
                        "mostly lowercase" if cap < 0.35 else "casing varies")
        p = s.get("punctuation") or {}
        if p.get("em_dash", 0) >= 0.2:
            bits.append("uses em dashes (—) a lot")
        if p.get("exclamation", 0) >= 0.3:
            bits.append("uses exclamation marks freely")
        elif p.get("exclamation", 1) < 0.1:
            bits.append("rarely uses exclamation marks")
        if p.get("ends_without_period", 0) >= 0.5:
            bits.append("often leaves off the final full stop")
        if p.get("ellipsis", 0) >= 0.2:
            bits.append("uses ellipses…")
        em = s.get("emoji") or {}
        bits.append(f"emoji in {int(em.get('rate', 0) * 100)}% ({' '.join(em.get('top', [])[:4])})"
                    if em.get("rate", 0) >= 0.1 else "almost never uses emoji")
        if s.get("laughs"):
            bits.append("laughs with “" + s["laughs"][0]["form"] + "”")
        c = s.get("contractions")
        if c is not None:
            bits.append("uses contractions" if c >= 0.6 else "tends to write words out in full")
        ph = [x["phrase"] for x in (s.get("phrases") or [])[:6]]
        if ph:
            bits.append("characteristic phrases: " + ", ".join(f"“{x}”" for x in ph))
        pat = s.get("pattern") or {}
        if pat.get("uses_bullets", 0) >= 0.2:
            bits.append("uses short bullet lists")
        if ch == "message" and pat.get("multi_message_bursts", 0) >= 0.3:
            bits.append("often sends a thought as several short messages")
        out.append(f"- {label}: " + "; ".join(bits) + ".")
    if not out:
        return f"Not enough of {who}'s own writing yet to learn a style. Write plainly and briefly."
    return f"How {who} writes (from {sum((stats.get(c) or {}).get('n', 0) for c in stats)} of their own messages):\n" + \
        "\n".join(out)


def _sample(recs: list[dict], k: int) -> list[dict]:
    if len(recs) <= k:
        return recs
    step = len(recs) / k
    return [recs[int(i * step)] for i in range(k)]


_QUOTE = re.compile(r"[\"“”]([^\"“”]{1,80})[\"“”]")


def _style_quote(q: str) -> bool:
    """Short slang / filler / opener (≤3 words of glue words) — the only quotes a reusable guide may carry."""
    toks = [t.strip(".,!?'’").lower() for t in q.split()]
    toks = [t for t in toks if t]
    return 0 < len(toks) <= 3 and all(t in STOP or t in SLANG or len(t) <= 3 for t in toks) \
        and not any(ch.isdigit() for ch in q) and "http" not in q


def clean_guide(text: str) -> str:
    """Drop guide bullets that quote topics (games, places, plans, links...): the guide goes into every draft,
    so a topic in it ends up in unrelated replies."""
    keep = []
    for line in (text or "").splitlines():
        quotes = _QUOTE.findall(line)
        if "http" in line or any(not _style_quote(q) for q in quotes):
            continue
        keep.append(line)
    return "\n".join(keep).strip()


def llm_guide(recs: list[dict], stats: dict, ident: dict, role: str = "smart") -> str:
    name = ident.get("name") or "the user"
    emails = _sample([r for r in recs if r["channel"] == "email" and word_count(r["text"]) >= 4], 16)
    msgs = _sample([r for r in recs if r["channel"] == "message"], 28)
    lines = []
    for r in emails:
        lines.append(f"[email to {r['recipient_type']}]\n{r['text'][:700]}")
    for r in msgs:
        lines.append(f"[text message]\n{r['text'][:300]}")
    sample = "\n\n".join(lines)
    system = ("You are an expert at describing a person's writing voice precisely enough that someone else could "
              "imitate it convincingly. You are specific and concrete, never generic.")
    prompt = (f"Below are real messages written by {name}.\n\nSAMPLES\n{sample}\n\n"
              f"Lengths, greetings, sign-offs, casing, punctuation and emoji rates are already measured "
              f"separately, so do NOT describe those. Instead describe what numbers can't capture, so someone "
              f"could ghost-write as {name}:\n"
              "- tone and energy, separately for emails to colleagues, emails to outside people, and texts;\n"
              "- sentence shape and structure (how they open the body, how direct they are, how they handle "
              "several points, when they use lists);\n"
              "- how they say yes, how they say no or push back, and how they propose next steps;\n"
              "- their slang, fillers and abbreviations (like 'ya', 'ima', 'wyd', 'lmk') — quote them exactly;\n"
              "- what they never do.\n"
              "Rules: 6 to 9 bullet points, under 150 words, plain text, no headings. Quotes must be at most 3 "
              "words and only slang / fillers / abbreviations / sentence openers that appear in the samples. "
              "NEVER quote or mention topics, activities, games, food, places, people, links, dates or numbers "
              "(the guide is reused for every conversation, so any topic in it leaks into unrelated replies). "
              "If they never decline in the samples, say so instead of inventing a phrase.")
    out = models.chat([{"role": "user", "content": prompt}], role=role, system=system, temperature=0.3)
    out = clean_guide(out.strip().strip("`").strip())
    return (f"Tone and habits:\n{out}\n\nMeasured habits:\n" + stats_guide(stats, ident).split("\n", 1)[-1]) if out else ""


# ---------------------------------------------------------------- persistence

def path():
    return config.home() / "voice.json"


_cache: dict = {"mtime": None, "data": None, "path": None}


def _load_file() -> dict | None:
    p = path()
    if not p.exists():
        return None
    try:
        mt = p.stat().st_mtime
        if _cache["path"] == str(p) and _cache["mtime"] == mt:
            return _cache["data"]
        data = json.loads(p.read_text())
        _cache.update(path=str(p), mtime=mt, data=data)
        return data
    except Exception:
        return None


def _save(data: dict) -> None:
    p = path()
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tmp.replace(p)
    _cache.update(path=str(p), mtime=p.stat().st_mtime, data=data)


def build_voice_profile(use_llm: bool = True, progress=None, keep_guide: bool = False) -> dict:
    """Compute stats from the user's own texts and write a style guide (LLM, role "smart"; a
    deterministic stats-only guide when the model is unavailable). Saves home()/voice.json."""
    t0 = time.time()
    prev = _load_file() or {}
    ident = me()
    recs = my_texts(limit=2000)
    if progress:
        progress(f"voice: {len(recs)} of your own messages")
    stats = compute_stats(recs, ident)
    guide, source, model = stats_guide(stats, ident), "stats", None
    if keep_guide and prev.get("guide_source") == "llm" and prev.get("guide"):
        guide, source, model = prev["guide"], "llm", prev.get("model")
    elif use_llm and len(recs) >= 5:
        try:
            role = "smart"
            g = llm_guide(recs, stats, ident, role=role)
            if g and len(g) > 40:
                guide, source, model = g, "llm", models.model_id(role)
        except models.ModelUnavailable as e:
            if progress:
                progress(f"voice: model unavailable ({e}); using the stats-only guide")
        except Exception as e:  # a model hiccup should never break the overnight stage
            if progress:
                progress(f"voice: style guide failed ({type(e).__name__}); using the stats-only guide")
    data = {
        "built_at": config.now(),
        "user": ident,
        "counts": {"email": stats["email"].get("n", 0), "message": stats["message"].get("n", 0)},
        "stats": stats,
        "guide": guide,
        "guide_source": source,
        "stats_guide": stats_guide(stats, ident),
        "model": model,
        "notes": prev.get("notes", ""),
        "build_ms": int((time.time() - t0) * 1000),
    }
    _save(data)
    return data


def _stale(data: dict) -> bool:
    built = float(data.get("built_at") or 0)
    if config.now() - built > STALE_DAYS * 86400:
        return True
    try:
        r = store.one("SELECT MAX(ingested_at) m FROM items WHERE kind IN ('email','message')")
        return bool(r and r["m"] and r["m"] > built)
    except Exception:
        return False


def voice_profile() -> dict:
    """The saved profile; builds a stats-only one if missing, refreshes the stats if stale
    (keeping an existing LLM guide and the user's notes)."""
    data = _load_file()
    if data is None:
        return build_voice_profile(use_llm=False)
    if _stale(data):
        return build_voice_profile(use_llm=False, keep_guide=True)
    return data


def set_notes(notes: str) -> dict:
    data = _load_file() or build_voice_profile(use_llm=False)
    data = dict(data)
    data["notes"] = (notes or "").strip()
    _save(data)
    return data


def full_guide(profile: dict) -> str:
    g = profile.get("guide") or ""
    if profile.get("notes"):
        g += "\n\nThe user's own notes about how they write (these override everything above):\n" + profile["notes"]
    return g


# ---------------------------------------------------------------- few-shot examples

class Example(str):
    """One of the user's past messages (a str), with what it answered and who it was to."""
    prompt: str = ""
    recipient: str = ""
    kind: str = ""
    score: float = 0.0
    same_recipient: bool = False

    def __new__(cls, text, prompt="", recipient="", kind="", score=0.0, same_recipient=False):
        o = super().__new__(cls, text)
        o.prompt, o.recipient, o.kind, o.score, o.same_recipient = prompt, recipient, kind, score, same_recipient
        return o

    def as_dict(self) -> dict:
        return {"text": str(self), "prompt": self.prompt, "recipient": self.recipient, "kind": self.kind,
                "score": round(self.score, 3), "same_recipient": self.same_recipient}


_emb_cache: dict[str, np.ndarray] = {}


def _embed_cached(texts: list[str]) -> np.ndarray:
    key_model = models.embed_model_name()
    missing = [t for t in dict.fromkeys(texts) if (key_model, t) not in _emb_cache]
    if missing:
        vecs = models.embed(missing)
        for t, v in zip(missing, vecs):
            _emb_cache[(key_model, t)] = v
        if len(_emb_cache) > 5000:
            for k in list(_emb_cache)[:1000]:
                _emb_cache.pop(k, None)
    return np.stack([_emb_cache[(key_model, t)] for t in texts]) if texts else np.zeros((0, 1))


def _ctx_get(context, name, default=""):
    if isinstance(context, dict):
        return context.get(name, default) or default
    return getattr(context, name, default) or default


def examples(context, k: int = 6) -> list[Example]:
    """The user's own past messages most like this situation: same recipient first, then same
    channel, each tier ranked by embedding similarity of what they replied to vs this thread."""
    recipient = _ctx_get(context, "recipient") or _ctx_get(context, "recipient_email")
    channel = channel_of(_ctx_get(context, "kind", "other"))
    query = (_ctx_get(context, "thread_text") or _ctx_get(context, "selected_text") or
             _ctx_get(context, "subject") or _ctx_get(context, "before_cursor"))[-1500:]
    recs = my_texts(limit=800)
    if not recs:
        return []
    if channel == "email":
        recs = [r for r in recs if r["channel"] == "message" or word_count(r["text"]) >= 3]
    same_r = [r for r in recs if recipient and _matches(r, recipient)]
    ids = {id(r) for r in same_r}
    same_c = [r for r in recs if id(r) not in ids and r["channel"] == channel][:150]
    others = [r for r in recs if id(r) not in ids and r["channel"] != channel][:30]
    tiers = [same_r[:60], same_c, others]
    pool = [(t, r) for t, rs in enumerate(tiers) for r in rs]
    if not pool:
        return []
    if query.strip():
        try:
            keys = [(r["prompt"] or r["text"])[-1200:] for _, r in pool]
            vecs = _embed_cached([query] + keys)
            sims = vecs[1:] @ vecs[0]
        except Exception:
            sims = np.zeros(len(pool))
    else:
        sims = np.zeros(len(pool))
    # tier dominates; within a tier similarity, with a small bonus for having a prompt (a real pair)
    scored = [(t, -(float(s) + (0.05 if r["prompt"] else 0.0)), -r["ts"], i) for i, ((t, r), s) in enumerate(zip(pool, sims))]
    scored.sort()
    out, seen = [], set()
    for t, neg, _, i in scored:
        r = pool[i][1]
        key = r["text"].strip().lower()[:200]
        if key in seen:
            continue
        seen.add(key)
        out.append(Example(r["text"], r["prompt"], r["recipient"], r["channel"], -neg, t == 0))
        if len(out) >= k:
            break
    return out
