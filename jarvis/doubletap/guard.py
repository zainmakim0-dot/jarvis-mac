"""Deterministic guard against invented specifics.

Local models still slip in "10am", "by EOD", "Oct 23" or "$40" that appear nowhere in what they
were given. `unsupported_specifics(draft, source)` replaces every time, date, deadline phrase and
amount in the draft that the source text (thread + facts + the user's own typing and instruction)
doesn't support with a short [placeholder], so the user sees exactly what to fill in.
"""
from __future__ import annotations

import re

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"], 1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
TIME_12 = re.compile(r"\b(\d{1,2})(?::([0-5]\d))?\s?(am|pm|a\.m\.|p\.m\.)(?![a-z])", re.I)
TIME_24 = re.compile(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:]|\s?(?:am|pm|a\.m|p\.m))", re.I)
RANGE = re.compile(r"(\d{1,2}(?::\d{2})?\s?(?:am|pm)?)\s?(?:–|-|to)\s?(\d{1,2}(?::\d{2})?\s?(?:am|pm)?)", re.I)
DATE_MD = re.compile(r"\b" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)
DATE_DM = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + _MON + r"(?![a-z])", re.I)
DATE_NUM = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])")
DEADLINE = re.compile(r"\b(eod|eow|cob|end of (?:the )?day|end of (?:the )?week|tonight|tomorrow|this afternoon|"
                      r"this morning|this evening|later today|next week|today)\b", re.I)
MONEY = re.compile(r"[$€£]\s?\d[\d,]*(?:\.\d+)?(?:\s?[kKmM]\b)?|\b\d+(?:\.\d+)?\s?%")


def _minutes(h: str, m: str | None, ampm: str | None) -> int:
    h_i, m_i = int(h), int(m or 0)
    a = (ampm or "").lower().replace(".", "")
    if a == "pm" and h_i < 12:
        h_i += 12
    if a == "am" and h_i == 12:
        h_i = 0
    return h_i * 60 + m_i


def _parse_t(s: str) -> int | None:
    m = re.match(r"\s*(\d{1,2})(?::(\d{2}))?\s?(am|pm)?\s*$", s, re.I)
    if not m:
        return None
    return _minutes(m.group(1), m.group(2), m.group(3))


def source_index(source: str) -> dict:
    s = source or ""
    times = {_minutes(h, m, a) for h, m, a in TIME_12.findall(s)} | {int(h) * 60 + int(m) for h, m in TIME_24.findall(s)}
    ranges = []
    for a, b in RANGE.findall(s):
        ta, tb = _parse_t(a), _parse_t(b)
        if ta is not None and tb is not None:
            if tb < ta and tb < 13 * 60:   # "10-2" style ranges
                tb += 12 * 60
            if tb > ta:
                ranges.append((ta, tb))
    dates = {(MONTHS[mo[:3].lower()], int(d)) for mo, d in DATE_MD.findall(s)} | \
            {(MONTHS[mo[:3].lower()], int(d)) for d, mo in DATE_DM.findall(s)} | \
            {(int(a), int(b)) for a, b in DATE_NUM.findall(s)}
    deadlines = {d.lower().replace("the ", "") for d in DEADLINE.findall(s)}
    money = {re.sub(r"[\s,]", "", m).lower() for m in MONEY.findall(s)}
    return {"times": times, "ranges": ranges, "dates": dates, "deadlines": deadlines, "money": money}


def unsupported_specifics(draft: str, source: str) -> tuple[str, list[str]]:
    """(guarded draft, list of replaced snippets)."""
    idx = source_index(source)
    replaced: list[str] = []

    def time_ok(mins: int) -> bool:
        return mins in idx["times"] or any(a <= mins <= b for a, b in idx["ranges"])

    def sub_time12(m):
        if time_ok(_minutes(m.group(1), m.group(2), m.group(3))):
            return m.group(0)
        replaced.append(m.group(0))
        return "[time]"

    def sub_time24(m):
        if time_ok(int(m.group(1)) * 60 + int(m.group(2))):
            return m.group(0)
        replaced.append(m.group(0))
        return "[time]"

    def sub_md(m):
        if (MONTHS[m.group(1)[:3].lower()], int(m.group(2))) in idx["dates"]:
            return m.group(0)
        replaced.append(m.group(0))
        return "[date]"

    def sub_dm(m):
        if (MONTHS[m.group(2)[:3].lower()], int(m.group(1))) in idx["dates"]:
            return m.group(0)
        replaced.append(m.group(0))
        return "[date]"

    def sub_deadline(m):
        if m.group(0).lower().replace("the ", "") in idx["deadlines"]:
            return m.group(0)
        replaced.append(m.group(0))
        return "[when]"

    def sub_money(m):
        if re.sub(r"[\s,]", "", m.group(0)).lower() in idx["money"]:
            return m.group(0)
        replaced.append(m.group(0))
        return "[amount]"

    t = TIME_12.sub(sub_time12, draft or "")
    t = TIME_24.sub(sub_time24, t)
    t = DATE_MD.sub(sub_md, t)
    t = DATE_DM.sub(sub_dm, t)
    t = DEADLINE.sub(sub_deadline, t)
    t = MONEY.sub(sub_money, t)
    # tidy: "[when] [when]" → "[when]", "by [when] [when]" etc.
    t = re.sub(r"(\[(time|date|when|amount)\])(\s+\1)+", r"\1", t)
    t = re.sub(r"\[when\],? \[when\]", "[when]", t)
    t = re.sub(r"\[(time|date)\]\s+\[when\]", "[when]", t)
    t = re.sub(r"\[when\]\s+(today|tomorrow|tonight|this (morning|afternoon|evening))\b", "[when]", t, flags=re.I)
    return t, replaced
