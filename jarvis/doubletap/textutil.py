"""Text helpers shared by context capture, voice learning and drafting: splitting quoted email
threads, stripping signatures, spotting greetings and sign-offs, parsing "Name: text" lines."""
from __future__ import annotations

import re

# ---------------------------------------------------------------- quoted replies

_QUOTE_HEADERS = [
    re.compile(r"^\s*On [^\n]{3,240}?(\n[^\n]{0,120}?)?\bwrote:\s*$", re.M),   # may wrap onto 2 lines
    re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}\s*$", re.M | re.I),
    re.compile(r"^\s*-{2,}\s*Forwarded message\s*-{2,}\s*$", re.M | re.I),
    re.compile(r"^\s*Begin forwarded message:\s*$", re.M),
    re.compile(r"^\s*From: [^\n]+\n\s*(Sent|Date): [^\n]+", re.M),
    re.compile(r"^\s*_{8,}\s*$", re.M),                                     # Outlook separator
    re.compile(r"^>", re.M),
]


def split_quote(body: str) -> tuple[str, str]:
    """(what was written above the quote, the quoted thread). Quote markers kept in the 2nd part."""
    body = (body or "").replace("\r\n", "\n").replace(" ", " ")
    idx = len(body)
    for rx in _QUOTE_HEADERS:
        m = rx.search(body)
        if m and m.start() < idx:
            idx = m.start()
    return body[:idx].rstrip(), body[idx:].strip()


def dequote(quoted: str) -> str:
    """Remove '>' prefixes (nested too) and drop the 'On … wrote:' header line(s)."""
    out = []
    for line in (quoted or "").splitlines():
        out.append(re.sub(r"^\s*(>\s?)+", "", line))
    text = "\n".join(out).strip()
    m = _QUOTE_HEADERS[0].match(text)
    if m:
        text = text[m.end():].strip()
    # nested quotes inside the quote: keep only the most recent message
    inner, _ = split_quote(text)
    return (inner or text).strip()


def quote_sender(quoted: str) -> str | None:
    """'On Tue, Oct 20, 2026, Sam Lee <sam@x.com> wrote:' → 'Sam Lee <sam@x.com>'."""
    m = re.search(r"On [^\n]*?\d{1,2}:\d{2}\s*(?:[AP]M)?,?\s*([^\n]+?)\s*\n?\s*wrote:", quoted or "", re.I)
    if not m:
        m = re.search(r"On [^\n]+?,\s*([^,\n]+?(?:<[^>]+>)?)\s*\n?\s*wrote:", quoted or "", re.I)
    if not m:
        m = re.search(r"^\s*From:\s*([^\n]+)", quoted or "", re.M)
    return m.group(1).strip() if m else None


# ---------------------------------------------------------------- signatures

_SIG_CUT = [
    re.compile(r"^--\s*$", re.M),
    re.compile(r"^\s*(Sent from my (iPhone|iPad|Android|mobile)[^\n]*|Sent from (Mail|Outlook)[^\n]*|"
               r"Get Outlook for [^\n]*|Sent via [^\n]*|Sent with [^\n]*)$", re.M | re.I),
]
_SIG_LINE = re.compile(
    r"(\+?\d[\d\s().-]{7,}\d)|(https?://|www\.)|([\w.+-]+@[\w-]+\.[\w.-]+)|(\s\|\s)|"
    r"^\s*(m|t|p|o|tel|phone|mobile|cell)[:.]\s|"
    r"\b(Head of|Director|Manager|CEO|CTO|COO|CFO|VP|Vice President|Founder|Co-founder|Lead|Engineer|Designer|"
    r"Inc\.?|LLC|Ltd\.?|GmbH|Pronouns|she/her|he/him|they/them)\b", re.I)


def strip_signature(text: str, full_name: str | None = None) -> str:
    """Cut '-- ' signature blocks, 'Sent from my iPhone', and trailing contact-block lines."""
    t = (text or "").rstrip()
    for rx in _SIG_CUT:
        m = rx.search(t)
        if m:
            t = t[:m.start()].rstrip()
    lines = t.split("\n")
    dropped_sig = False
    full = (full_name or "").strip().lower()
    while lines:
        ln = lines[-1].strip()
        if not ln:
            lines.pop()
            continue
        if len(lines) > 1 and len(ln) < 120 and _SIG_LINE.search(ln):
            lines.pop()
            dropped_sig = True
            continue
        if dropped_sig and full and ln.lower() == full and len(lines) > 1:
            lines.pop()
            continue
        break
    return "\n".join(lines).rstrip()


def clean_email(body: str, full_name: str | None = None) -> str:
    """The user's own words in an email: quoted thread and signature removed."""
    top, _ = split_quote(body)
    return strip_signature(top, full_name).strip()


# ---------------------------------------------------------------- greetings / sign-offs

_GREET = re.compile(
    r"^(?P<word>hi|hey|hello|dear|hiya|heya|yo|greetings|good (?:morning|afternoon|evening)|morning|afternoon|evening)"
    r"(?P<name>(?:\s+(?:all|team|everyone|folks|guys|both|there|[A-Z][\w'-]+)){0,2})"
    r"\s*(?P<punct>[,!.:]|\s[—–-]|—|–)?", re.I)
_NAME_ONLY = re.compile(r"^(?P<name>[A-Z][\w'-]+(?:\s[A-Z][\w'-]+)?)\s*(?P<punct>,|\s?[—–-])\s*$")

SIGNOFF_WORDS = ("thanks", "thank you", "thx", "ty", "best", "best regards", "kind regards", "regards", "warm regards",
                 "warmly", "cheers", "talk soon", "speak soon", "all the best", "many thanks", "thanks so much",
                 "thanks again", "sincerely", "yours", "love", "xx", "x", "take care", "later", "ttyl", "appreciate it",
                 "much appreciated", "have a good one", "have a great weekend", "onwards")
_SIGNOFF_RX = re.compile(r"^(?:%s)[!,.]*\s*$" % "|".join(re.escape(w) for w in sorted(SIGNOFF_WORDS, key=len, reverse=True)),
                         re.I)


def greeting(text: str) -> str:
    """Template of how the text opens: 'Hi {name},', 'hey {name} —', '{name},', 'Hello,' or 'none'."""
    first = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    if not first:
        return "none"
    m = _GREET.match(first)
    if m:
        word = m.group("word")
        name = m.group("name").strip()
        punct = (m.group("punct") or "").strip()
        rest = first[m.end():].strip()
        # 'Hey, quick question' (word followed by text) still counts; 'Hello world' style sentences don't matter
        if name.lower() in ("all", "team", "everyone", "folks", "guys", "both", "there"):
            tmpl = f"{word} {name}"
        elif name:
            tmpl = word + " {name}"
        else:
            tmpl = word
        if punct in ("-", "–"):
            punct = "—"
        tmpl = tmpl + ((" " + punct) if punct == "—" else punct)
        if not rest or punct or name:
            return tmpl
        return tmpl
    m = _NAME_ONLY.match(first)
    if m and len((text or "").strip().splitlines()) > 1:
        punct = m.group("punct").strip()
        return "{name}" + (" —" if punct in ("—", "–", "-") else ",")
    return "none"


def signoff(text: str, first_name: str | None = None, full_name: str | None = None) -> str:
    """The closing the user used ('Thanks,\\nMaya', '— M', 'Best,'), or 'none'."""
    lines = [ln.strip() for ln in (text or "").strip().splitlines() if ln.strip()]
    if len(lines) < 2:
        # one-liners can still end with a sign-off on the same line: "... Thanks, Maya"
        return "none"
    names = {n.lower() for n in (first_name, full_name) if n}
    if first_name:
        names |= {first_name[0].lower(), "-" + first_name[0].lower(), "— " + first_name[0].lower(),
                  "—" + first_name[0].lower(), "- " + first_name[0].lower()}
    last = lines[-1]
    last_l = last.lower().rstrip(".!")
    is_name = last_l in names or (bool(re.fullmatch(r"[—–-]\s?[A-Z]{1,2}", last)))
    if is_name:
        prev = lines[-2]
        if len(prev.split()) <= 4 and (_SIGNOFF_RX.match(prev) or (prev.endswith(",") and len(prev) < 30)):
            return prev + "\n" + last
        return last
    if _SIGNOFF_RX.match(last) and len(last) < 30:
        return last
    m = re.match(r"^(?P<w>%s)[,!]?\s+(?P<n>\w+)\s*$" % "|".join(re.escape(w) for w in SIGNOFF_WORDS), last, re.I)
    if m and m.group("n").lower() in names:
        return last
    return "none"


def strip_signoff(text: str, first_name: str | None = None, full_name: str | None = None,
                  generic: bool = True) -> tuple[str, str]:
    """Remove a trailing sign-off block (the user's, or a generic 'Best regards,\\n[Your Name]').
    Returns (body, removed)."""
    t = (text or "").rstrip()
    lines = t.split("\n")
    so = signoff(t, first_name, full_name)
    if so != "none":
        n = len(so.split("\n"))
        kept = [ln for ln in lines]
        # remove the last n non-empty lines
        removed = []
        while kept and n:
            ln = kept.pop()
            if ln.strip():
                removed.insert(0, ln)
                n -= 1
        return "\n".join(kept).rstrip(), "\n".join(removed)
    if generic:
        # 'Best regards,\n[Your Name]' / 'Thanks,' alone / 'Best,\nSomeName'
        nonempty = [i for i, ln in enumerate(lines) if ln.strip()]
        if nonempty:
            i = nonempty[-1]
            last = lines[i].strip()
            if re.fullmatch(r"\[[^\]]{2,30}\]", last) and len(nonempty) >= 2 and \
                    _SIGNOFF_RX.match(lines[nonempty[-2]].strip()):
                j = nonempty[-2]
                return "\n".join(lines[:j]).rstrip(), "\n".join(lines[j:i + 1])
            if _SIGNOFF_RX.match(last) and len(nonempty) >= 2:
                return "\n".join(lines[:i]).rstrip(), last
            if len(nonempty) >= 3 and _SIGNOFF_RX.match(lines[nonempty[-2]].strip()) and len(last.split()) <= 3:
                j = nonempty[-2]
                return "\n".join(lines[:j]).rstrip(), "\n".join(lines[j:i + 1])
    return t, ""


# ---------------------------------------------------------------- "Name: text" transcripts

_LINE = re.compile(r"^(?:\[?\d{1,2}:\d{2}(?:\s?[AaPp][Mm])?\]?\s+)?(?P<who>[^:\n]{1,40}?):\s?(?P<text>.*)$")


def parse_lines(body: str) -> list[tuple[str, str]]:
    """'Name: text' lines → [(who, text)]; lines without a speaker continue the previous one."""
    out: list[tuple[str, str]] = []
    for raw in (body or "").split("\n"):   # "\n" only: the connector's line boundary (no \u2028 tricks)
        if not raw.strip():
            continue
        m = _LINE.match(raw.strip())
        if m and not m.group("who").strip().lower().startswith(("http", "re", "fwd")) and \
                len(m.group("who").split()) <= 5:
            out.append((m.group("who").strip(), m.group("text").strip()))
        elif out:
            out[-1] = (out[-1][0], (out[-1][1] + "\n" + raw.strip()).strip())
    return out


def words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9']+|[^\sA-Za-z0-9']", text or "")


def word_count(text: str) -> int:
    return len(re.findall(r"\b[\w'’]+\b", text or ""))


def first_name(name: str | None) -> str:
    """'Sam Lee <sam@x.com>' → 'Sam'; 'sam.lee@x.com' → 'Sam'; '+1415…' → ''."""
    if not name:
        return ""
    n = re.sub(r"<[^>]*>", "", name).strip().strip('"')
    if not n and "<" in name:
        n = re.search(r"<([^>]+)>", name).group(1)
    if "@" in n:
        local = n.split("@")[0]
        part = re.split(r"[._+-]", local)[0]
        return part.capitalize() if part.isalpha() else ""
    if re.fullmatch(r"[+\d\s().-]+", n):
        return ""
    return n.split()[0] if n.split() else ""


def email_of(s: str | None) -> str:
    m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", s or "")
    return m.group(0).lower() if m else ""


def display_name(s: str | None) -> str:
    n = re.sub(r"<[^>]*>", "", s or "").strip().strip('"').strip()
    return n or email_of(s)
