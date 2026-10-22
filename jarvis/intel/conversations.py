"""Conversations in Messages: who you talk to, what's chatter, and what's waiting on you.

Messages items are one per chat per day (connectors/messages.py): body lines "Name: text", the
user's own lines "Me: text", meta {chat, chat_guid, handles, group, from_me}. Lines carry no
timestamps of their own; the item's `ts` is the time of the day's last message.

    parse(body) -> [Line]                       one per message, in order
    is_noise(text) -> bool                      reactions, tapbacks, games, links, OTP codes, emoji-only…
    automated_handle(handle) -> bool            short codes, alphanumeric sender ids, no-reply addresses
    threads(days=90) -> {key: Thread}           every conversation, newest item last
    my_handles() -> set[str]                    the user's own phone numbers / addresses (profile + self-chat)
    waiting_on_me(now=None) -> [dict]           unanswered messages, most important first (Sidekick `reply`)
    importance(thread, now) -> int              days of two-way contact in the last 90 days

Everything here is deterministic; no model calls.
"""
from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field

from .. import config, store

DAY = 86400
REPLY_MIN_AGE_H = 2
REPLY_MAX_AGE_D = 5
IMPORTANCE_DAYS = 90


@dataclass
class Line:
    speaker: str
    text: str
    me: bool
    idx: int


def parse(body: str | None) -> list[Line]:
    out: list[Line] = []
    for i, ln in enumerate((body or "").split("\n")):   # "\n" only: the connector's line boundary
        if ": " in ln:
            who, text = ln.split(": ", 1)
        elif ln.endswith(":"):
            who, text = ln[:-1], ""
        else:  # a continuation line (shouldn't happen; the connector joins them)
            if out:
                out[-1].text += " " + ln.strip()
            continue
        who = who.strip()
        out.append(Line(who, text.strip(), who == "Me", i))
    return out


# ---------------------------------------------------------------- noise

GAMES = re.compile(
    r"^(?:let'?s play\s+)?(?:8 ?ball|9 ?ball|cup pong|darts|word hunt|knockout|sea battle|anagrams|mini ?golf|basketball"
    r"|archery|tanks|four in a row|4 in a row|filler|checkers|chess|gomoku|dots ?(?:&|and) ?boxes|paintball|word bites"
    r"|crazy ?8|shuffleboard|20 questions|wordgame|word game|cup pong|skee ?ball|bowling|golf|pool|connect ?4|"
    r"mancala|reversi|wordle|wordscapes|quiz|fill ?in|jigsaw|trivia|uno|truth or dare)\s*[!.]*$", re.I)
TAPBACK = re.compile(r"^(?:loved|liked|disliked|laughed at|emphasi[sz]ed|questioned|reacted .{1,8} to|removed a .{1,20})"
                     r"\s+[“\"'‘]", re.I)
REACTION = re.compile(
    r"^(?:l+o+l+|lmf?a+o+|haha+|hah|ha|hehe+|ok(?:ay)?|k+|kk|ya+|yea+h?|yes+|yep|yup|no+|nah|nope|bet|word|true|fr|facts"
    r"|ty|thx|thanks|thank you|np|nice|cool|damn|bruh|bro|wow|omg|same|sure|alright|alr|aight|got it|gotcha|nvm|oh"
    r"|ohh+|ah+|mhm|hmm+|idk|ikr|lit|dope|sick|valid|w|l|rip|gg|good|great|perfect|sounds good|okie|oki|yessir|ight"
    r"|ok cool|ok thanks|ok ty|kk ty|ty!|💀+|😂+|😭+)[\s.!?]*$", re.I)
URL_ONLY = re.compile(r"^\s*(?:https?://\S+\s*)+$", re.I)
OTP = re.compile(r"(?:\b(?:code|passcode|verification|verify|one[- ]time|otp|2fa|security code|pin)\b.{0,40}\b\d{4,8}\b"
                 r"|\b\d{4,8}\b.{0,40}\b(?:is your|verification|code)\b)", re.I)
MARKETING = re.compile(r"\b(?:reply stop|text stop|txt stop|stop to (?:end|opt|unsubscribe|quit|cancel)|msg ?& ?data|"
                       r"msg and data|unsubscribe|promo code|% off|order #|your order|tracking|has shipped|delivered|"
                       r"appointment reminder|reply (?:y|yes|c) to confirm)\b", re.I)
_LETTERS = re.compile(r"[A-Za-zÀ-ÿЀ-ӿ؀-ۿऀ-ॿ一-鿿]")


def is_noise(text: str | None) -> bool:
    """Lines that never need an answer and never carry a commitment."""
    t = (text or "").strip()
    if not t or t in ("[attachment]", "�") or not _LETTERS.search(t):
        return True   # empty, attachment-only, emoji/sticker-only
    t2 = t.replace("[attachment]", "").replace("�", "").strip()
    if not t2 or not _LETTERS.search(t2):
        return True
    if " " not in t2 and len(t2) >= 6 and re.search(r"\d", t2) and re.search(r"[A-Za-z]", t2) \
            and (re.search(r"[A-Z]", t2) and re.search(r"[a-z]", t2) or re.search(r"[^\w]", t2)):
        return True   # a code / password / id string, not a sentence
    return bool(GAMES.match(t2) or TAPBACK.match(t2) or REACTION.match(t2) or URL_ONLY.match(t2) or OTP.search(t2))


def automated_handle(handle: str | None) -> bool:
    """Short codes (5–6 digits), alphanumeric sender ids ("AMZN"), no-reply style addresses."""
    h = (handle or "").strip().lower()
    if not h:
        return True
    if "@" in h:
        local = h.split("@")[0]
        return bool(re.search(r"no-?reply|noreply|notify|notification|alerts?|info|support|service|marketing|"
                              r"verify|bounce|mailer", local))
    digits = re.sub(r"\D", "", h)
    if re.search(r"[a-z]", h.replace("e:", "").replace("p:", "")):
        return True        # alphanumeric sender id
    return len(digits) < 7


def norm_handle(h: str | None) -> str:
    h = (h or "").strip().lower()
    if "@" in h:
        return h
    d = re.sub(r"\D", "", h)
    return d[-10:] if len(d) >= 7 else h


# ---------------------------------------------------------------- questions / requests

_AUX = r"(?:can|could|would|will|do|does|did|are|r|is|was|were|have|has|had|should|shall|wanna|want|tryna|u wanna|you wanna)"
_PRON = r"(?:you|u|ya|we|i|he|she|they|it|ur|your|this|that|there|anyone|someone|y'?all)"
_WH = r"(?:when|where|what|wat|wut|who|why|how|which|whats|what's|whens|wheres|how's|hows|hbu|wyd|wya|wbu)"
_FILL = r"(?:(?:hey|yo|ok|okay|so|and|but|also|oh|wait|bro|bruh|hi|hello|lol|yo yo)[\s,!]+)*"
QUESTION_START = re.compile(rf"^{_FILL}(?:{_AUX}\s+{_PRON}\b|{_WH}\b|(?:wanna|want to|tryna)\s+\w+)", re.I)
REQUEST = re.compile(
    r"\b(?:lmk|let me know|text me|call me|ft me|facetime me|hmu|send me|can you|can u|could you|could u|pls|plz|"
    r"please|you free|u free|ur free|you down|u down|are you coming|r u coming|you coming|u coming|pull up|come over|"
    r"come thru|come through|answer me|call back|call me back|get back to me|remind me|need you to|need u to|"
    r"you around|u around|you up|u up|when are you|when r u|where are you|where r u|what time)\b", re.I)
RETRACTION = re.compile(r"^(?:nvm|never ?mind|jk|all good|dw|don'?t worry|forget it|ignore that|nvm got it|found it)\b",
                        re.I)
STATEMENT_ONLY = re.compile(r"^(?:will let|i'?ll let|ok i'?ll|thanks|thank you|ty|love you|ily|gn|good ?night|night|"
                            r"ur welcome|you'?re welcome|your welcome|np|no problem|no worries)\b", re.I)


def expects_answer(text: str) -> bool:
    t = (text or "").strip()
    if is_noise(t) or RETRACTION.match(t) or STATEMENT_ONLY.match(t):
        return False
    if MARKETING.search(t):
        return False
    if "?" in t:
        return len(re.findall(r"\w+", t)) >= 1 and not re.fullmatch(r"\W*(?:what|huh|wdym|why|how|really|fr|wut|wat)"
                                                                    r"\W*", t, re.I)
    words = re.sub(rf"^{_FILL}", "", t, flags=re.I).split()
    return len(words) >= 3 and (bool(QUESTION_START.match(t)) or bool(REQUEST.search(t)))


# ---------------------------------------------------------------- threads

@dataclass
class Thread:
    key: str
    title: str
    group: bool
    handles: list
    items: list = field(default_factory=list)    # item rows, oldest first

    @property
    def last(self) -> dict:
        return self.items[-1]

    def other_lines(self, since: float = 0) -> list[Line]:
        return [ln for it in self.items if it["ts"] >= since for ln in parse(it.get("body")) if not ln.me]

    def my_lines(self, since: float = 0) -> list[Line]:
        return [ln for it in self.items if it["ts"] >= since for ln in parse(it.get("body")) if ln.me]


def thread_key(it: dict) -> str:
    meta = it.get("meta") if isinstance(it.get("meta"), dict) else {}
    handles = meta.get("handles") or it.get("participants") or []
    group = bool(meta.get("group")) or len(handles) > 1
    if not group and handles:
        return "h:" + norm_handle(str(handles[0]))
    return "c:" + str(meta.get("chat_guid") or meta.get("chat") or it.get("title") or it["id"])


def threads(days: int = IMPORTANCE_DAYS, now: float | None = None) -> dict[str, Thread]:
    now = config.now() if now is None else now
    out: dict[str, Thread] = {}
    for it in store.rows("SELECT * FROM items WHERE kind='message' AND ts>=? AND ts<=? ORDER BY ts, id",
                         (now - days * DAY, now + 3600)):
        meta = it.get("meta") if isinstance(it.get("meta"), dict) else {}
        k = thread_key(it)
        handles = list(meta.get("handles") or it.get("participants") or [])
        t = out.get(k)
        if t is None:
            t = out[k] = Thread(k, it.get("title") or meta.get("chat") or "", bool(meta.get("group")) or len(handles) > 1,
                                handles)
        t.items.append(it)
        t.title = it.get("title") or t.title
    return out


def is_self_chat(t: Thread, mine: set[str] | None = None) -> bool:
    """A chat with yourself: your handle, or every message echoed back word for word."""
    if t.group:
        return False
    if mine and any(norm_handle(h) in mine for h in t.handles):
        return True
    my = {ln.text for ln in t.my_lines() if len(ln.text) > 12 and not is_noise(ln.text)}
    other = [ln.text for ln in t.other_lines() if len(ln.text) > 12 and not is_noise(ln.text)]
    if len(other) < 2 or not my:
        return False
    echoed = sum(1 for x in other if x in my)
    return echoed / len(other) >= 0.6


def is_bot(t: Thread) -> bool:
    """An assistant / service on the other end: long, essay-like messages, many of them."""
    lens = [len(ln.text) for ln in t.other_lines() if not is_noise(ln.text)]
    if len(lens) < 12:
        return False
    return statistics.median(lens) >= 90


def importance(t: Thread, now: float | None = None) -> int:
    """Days in the last 90 with messages both ways."""
    now = config.now() if now is None else now
    n = 0
    for it in t.items:
        if it["ts"] < now - IMPORTANCE_DAYS * DAY:
            continue
        ls = parse(it.get("body"))
        if any(ln.me for ln in ls) and any(not ln.me and not is_noise(ln.text) for ln in ls):
            n += 1
    return n


def my_handles() -> set[str]:
    """The user's own handles: profile phone/email(s), plus chats with yourself."""
    out: set[str] = set()
    for k, v in store.profile().items():
        if ("phone" in k or "email" in k or k == "handles") and v:
            for part in re.split(r"[,;]\s*", str(v)):
                if part.strip():
                    out.add(norm_handle(part))
    return out


def self_chat_handles() -> tuple[set[str], list[str]]:
    """(handles, contact names) of chats with yourself — used to learn your own number / name."""
    hs: set[str] = set()
    names: list[str] = []
    for t in threads(days=365).values():
        if not t.group and t.handles and is_self_chat(t):
            hs |= {str(h) for h in t.handles}
            speakers = {ln.speaker for ln in t.other_lines()}
            names += [s for s in speakers if s and not re.fullmatch(r"[+\d\s()-]+|\S+@\S+", s)]
    return hs, names


def _first_name() -> str:
    p = store.profile()
    n = p.get("first_name") or p.get("name") or ""
    return n.split()[0] if n else ""


def _ago(ts: float, now: float) -> str:
    from . import dates
    h = (now - ts) / 3600
    if h < 1:
        return "just now"
    if h < 12:
        return f"{int(h)} hour{'s' * (int(h) != 1)} ago"
    d = dates.to_date(ts)
    return f"{dates.fmt_day(d)} at {dates.fmt_time(dates.to_dt(ts))}" if (dates.today() - d).days <= 1 \
        else dates.fmt_day(d)


def waiting_on_me(now: float | None = None, min_age_h: float = REPLY_MIN_AGE_H,
                  max_age_d: float = REPLY_MAX_AGE_D) -> list[dict]:
    """Conversations whose last word is someone else's question / request / invitation, 2 h – 5 days
    old, that you haven't answered. Each: {key, item_id, title, name, handle, group, ask, asked_by, ts,
    ago, importance, score, thread_lines}. Most important first."""
    now = config.now() if now is None else now
    mine = my_handles()
    first = _first_name().lower()
    all_threads = threads(now=now)
    out = []
    for t in all_threads.values():
        last = t.last
        age = now - last["ts"]
        if age < min_age_h * 3600 or age > max_age_d * DAY:
            continue
        ls = parse(last.get("body"))
        if not ls or ls[-1].me:
            continue
        if not t.group and (not t.handles or automated_handle(str(t.handles[0]))):
            continue
        if is_self_chat(t, mine) or is_bot(t):
            continue
        # their messages since your last one (in this day's item)
        run: list[Line] = []
        for ln in reversed(ls):
            if ln.me:
                break
            run.append(ln)
        run.reverse()
        real = [ln for ln in run if not is_noise(ln.text)]
        if not real or any(RETRACTION.match(ln.text) for ln in real[-1:]):
            continue
        if any(MARKETING.search(ln.text) for ln in real):
            continue
        asks = [ln for ln in real[-2:] if expects_answer(ln.text)]   # an ask they talked past isn't pending
        if not asks:
            continue
        speakers = {ln.speaker for it in t.items[-7:] for ln in parse(it.get("body")) if not ln.me}
        group = t.group or len(speakers) > 1
        if group:
            # group chatter isn't addressed to you unless it names you
            if not first or not any(re.search(rf"\b{re.escape(first)}\b", ln.text, re.I) for ln in asks):
                continue
        ask = asks[-1]
        imp = importance(t, now)
        two_way_ever = imp > 0 or any(ln.me for it in t.items for ln in parse(it.get("body")))
        if not two_way_ever:
            continue   # never written to them: probably not someone you owe a reply
        age_d = age / DAY
        score = math.log1p(imp) * 10 - age_d * 1.5 + (3 if not group else 0)
        name = ask.speaker if group else (t.title or ask.speaker)
        handle = "" if group else str(t.handles[0])
        # what to answer: today's exchange (plus the day before when today's is just a line or two)
        context = [ln for ln in ls if not is_noise(ln.text)]
        if len(ask.text.split()) <= 2 and len(t.items) > 1 and last["ts"] - t.items[-2]["ts"] < 2 * DAY:
            context = [ln for ln in parse(t.items[-2].get("body")) if not is_noise(ln.text)][-6:] + context
        context = context[-10:]
        meta = last.get("meta") if isinstance(last.get("meta"), dict) else {}
        out.append({"key": t.key, "item_id": last["id"], "title": t.title, "name": name, "handle": handle,
                    "group": group, "chat_guid": meta.get("chat_guid") or "", "ask": ask.text,
                    "asked_by": ask.speaker, "ts": last["ts"], "ago": _ago(last["ts"], now), "importance": imp,
                    "score": round(score, 2), "last_line": f"{ls[-1].speaker}: {ls[-1].text}",
                    "thread_lines": [("Me" if ln.me else ln.speaker) + ": " + ln.text for ln in context]})
    out.sort(key=lambda r: (-r["score"], -r["ts"]))
    return out


def quote(text: str, n: int = 140) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= n else t[: n - 1].rsplit(" ", 1)[0] + "…"
