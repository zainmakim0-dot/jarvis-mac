"""Decide how Jarvis does a task without taking the user's screen: "Give Jarvis a task".

    route(goal, app=None, url=None, use_llm=True) -> {"mode", "app", "url", "reason", "by"}

Modes:
  web     websites, online accounts, a URL       → the web executor, in Jarvis's own (off-screen) browser
  app     a named Mac app (Notes, Reminders...)  → the desktop executor, through Accessibility, app stays behind
  screen  only when neither can work (the page the user is looking at in their own logged-in browser, an app
          with no usable Accessibility tree)     → Take Over, but only after the user says yes

Cheap rules first (explicit app/url, URLs and domain names in the goal, "website"/"online", known services,
Mac app names, "this page"/"my screen"), then — only when the rules can't tell — one small model call
(settings.agent.router_role, strict JSON {"mode", "app", "url", "reason"}). If that's unavailable too, the
browser is the default: it never touches the user's screen.
"""
from __future__ import annotations

import json
import logging
import re

from .. import config, models

log = logging.getLogger("jarvis.agent.router")

MODES = ("web", "app", "screen")

# Mac apps the desktop executor drives well (AX tree) → canonical name: aliases (lowercase)
APPS: dict[str, tuple[str, ...]] = {
    "Notes": ("notes", "apple notes", "notes app"),
    "Reminders": ("reminders", "reminders app", "apple reminders"),
    "Calendar": ("calendar", "apple calendar", "ical", "calendar app"),
    "Mail": ("mail", "apple mail", "mail app"),
    "Messages": ("messages", "imessage", "imessages", "messages app"),
    "Finder": ("finder",),
    "Pages": ("pages",),
    "Numbers": ("numbers",),
    "Keynote": ("keynote",),
    "TextEdit": ("textedit", "text edit"),
    "Music": ("music", "apple music", "itunes", "music app"),
    "Photos": ("photos", "photos app"),
    "Contacts": ("contacts", "address book", "contacts app"),
    "Maps": ("maps", "apple maps"),
    "Preview": ("preview",),
    "Calculator": ("calculator",),
    "System Settings": ("system settings", "system preferences", "settings app"),
    "Shortcuts": ("shortcuts", "shortcuts app"),
    "Terminal": ("terminal",),
    "Podcasts": ("podcasts", "podcasts app"),
    "Books": ("books", "apple books"),
    "News": ("apple news",),
    "Stocks": ("stocks", "stocks app"),
    "Weather": ("weather app",),
    "Clock": ("clock app",),
    "Freeform": ("freeform",),
    "Voice Memos": ("voice memos",),
    "FaceTime": ("facetime",),
    "Home": ("home app",),
    "TV": ("apple tv", "tv app"),
    "Script Editor": ("script editor",),
    "Activity Monitor": ("activity monitor",),
    "Font Book": ("font book",),
    "Xcode": ("xcode",),
    "Microsoft Word": ("microsoft word", "word"),
    "Microsoft Excel": ("microsoft excel", "excel"),
    "Microsoft PowerPoint": ("microsoft powerpoint", "powerpoint"),
    "Microsoft Outlook": ("microsoft outlook", "outlook app"),
    "Things": ("things 3", "things app"),
    "OmniFocus": ("omnifocus",),
    "Bear": ("bear app",),
}
# Names that are also everyday words: only a match when clearly used as the app ("in Notes", "the Mail app",
# a capitalised name mid-sentence).
COMMON_WORDS = {"notes", "calendar", "mail", "messages", "pages", "numbers", "music", "photos", "contacts", "maps",
                "preview", "calculator", "shortcuts", "terminal", "podcasts", "books", "stocks", "finder", "word",
                "excel", "reminders", "weather", "clock", "home", "tv", "news", "keynote", "things", "bear"}
# Apps with no usable Accessibility tree for the desktop executor (Electron / custom-drawn UIs): screen.
NO_AX_APPS: dict[str, tuple[str, ...]] = {
    "Slack": ("slack",), "Discord": ("discord",), "Spotify": ("spotify app", "spotify desktop"),
    "Visual Studio Code": ("visual studio code", "vs code", "vscode"), "Figma": ("figma app", "figma desktop"),
    "Notion": ("notion app", "notion desktop"), "Obsidian": ("obsidian",), "Microsoft Teams": ("microsoft teams",),
    "Zoom": ("zoom app", "zoom.us app"), "Signal": ("signal app",), "Steam": ("steam",),
}
BROWSERS: dict[str, tuple[str, ...]] = {
    "Safari": ("safari",), "Google Chrome": ("google chrome", "chrome"), "Arc": ("arc browser", "arc"),
    "Firefox": ("firefox",), "Brave": ("brave browser", "brave"), "Microsoft Edge": ("microsoft edge", "edge browser"),
}
# Online services: always the web (the agent's own browser; it asks you to sign in there if needed).
SERVICES = ("gmail", "google docs", "google sheets", "google slides", "google drive", "google calendar",
            "google maps", "google flights", "youtube", "amazon", "ebay", "etsy", "netflix", "hulu", "disney+",
            "linkedin", "twitter", "facebook", "instagram", "reddit", "tiktok", "pinterest", "airbnb",
            "booking.com", "expedia", "kayak", "skyscanner", "tripadvisor", "uber", "lyft", "doordash", "ubereats",
            "uber eats", "instacart", "grubhub", "github", "gitlab", "paypal", "venmo", "wikipedia", "craigslist",
            "zillow", "opentable", "yelp", "ticketmaster", "stubhub", "dropbox", "icloud.com", "outlook.com",
            "hotmail", "yahoo mail", "spotify.com", "chatgpt", "notion.so", "figma.com", "canva", "shopify",
            "stripe", "quickbooks", "expensify", "turbotax", "irs.gov", "dmv", "united airlines", "delta",
            "american airlines", "southwest", "jetblue", "ryanair", "easyjet", "marriott", "hilton", "hyatt")
WEB_WORDS = re.compile(
    r"\b(website|web ?site|web ?page|online|on the web|on the internet|internet|browser|search the web|google it|"
    r"google for|look up online|sign up for|subscribe to|unsubscribe|subscription|newsletter|checkout|"
    r"book (a|me a) (hotel|flight|room|table|car)|order (a|some|me)|buy (a|some|me)|my account on|log ?in to|"
    r"sign ?in to|web form|online form|portal|look up|find out online|what time does)\b", re.I)
SCREEN_WORDS = re.compile(
    r"\b(this page|this tab|this site|this website|this form|this window|this screen|current (page|tab|window)|"
    r"the page i'?m (on|looking at)|the tab i'?m on|what i'?m looking at|on my screen|my screen|the screen|"
    r"in front of me|the open (tab|page|window)|where my cursor is|what'?s on screen)\b", re.I)
URL_RE = re.compile(r"\bhttps?://[^\s\"'<>]+", re.I)
TLDS = ("com|org|net|io|co|uk|de|fr|es|it|nl|ai|dev|gov|edu|me|us|ca|au|info|biz|tv|travel|shop|store|online|"
        "site|xyz|app|ly|gg|fm|so|to|eu|ch|se|no|dk|fi|pt|ie|nz|in|jp|br|mx")
DOMAIN_RE = re.compile(r"(?<![@\w.-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:" + TLDS + r"))(/[^\s\"'<>]*)?(?![\w-])",
                       re.I)
FILE_EXT = re.compile(r"\.(pdf|txt|md|docx?|xlsx?|pptx?|csv|json|png|jpe?g|gif|zip|rtf|pages|numbers|key)$", re.I)
APP_CUE = r"(?:in|into|to|on|using|with|open|opening|launch|from|via|inside)\s+(?:the\s+|my\s+|apple\s+)?"
# verbs that, with no other signal, clearly mean a Mac app
VERB_HINTS = (
    (re.compile(r"\bremind me\b|\badd (an? )?reminder\b|\bset (a|an) reminder\b|\bto my reminders\b", re.I), "Reminders"),
    (re.compile(r"\b(jot down|note down|make a note|write a note|new note|take a note)\b", re.I), "Notes"),
    (re.compile(r"\b(add|put|create|schedule) (an? )?(event|meeting|appointment)\b|\bon my calendar\b|"
                r"\bto my calendar\b", re.I), "Calendar"),
    (re.compile(r"\b(files?|folders?|screenshots?)\b.*\b(on|in|from) (my|the) (desktop|downloads|documents)\b|"
                r"\b(desktop|downloads|documents) folder\b", re.I), "Finder"),
    (re.compile(r"\b(send an? )?imessage\b|\btext (mom|dad|my \w+|[A-Z][a-z]+) (that|saying|to)\b", re.I), "Messages"),
)


def _norm(s: str | None) -> str:
    return " ".join(str(s or "").split())


def _canon(name: str | None, table: dict[str, tuple[str, ...]]) -> str | None:
    n = _norm(name).lower().removesuffix(".app").strip()
    if not n:
        return None
    for canon, aliases in table.items():
        if n == canon.lower() or n in aliases:
            return canon
    return None


def canonical_app(name: str | None) -> str | None:
    return _canon(name, APPS) or _canon(name, NO_AX_APPS) or _canon(name, BROWSERS)


def is_browser(name: str | None) -> bool:
    return _canon(name, BROWSERS) is not None


def has_no_ax(name: str | None) -> bool:
    return _canon(name, NO_AX_APPS) is not None


def find_url(goal: str) -> str | None:
    m = URL_RE.search(goal or "")
    if m:
        return m.group(0).rstrip(".,;:!?)]}")
    for m in DOMAIN_RE.finditer(goal or ""):
        host = m.group(1)
        if FILE_EXT.search(host) or host.lower().endswith(".app") and _canon(host[:-4], {**APPS, **NO_AX_APPS}):
            continue
        if re.fullmatch(r"[\d.]+", host):
            continue
        return "https://" + host + (m.group(2) or "").rstrip(".,;:!?)]}")
    return None


def _mentions(goal: str, table: dict[str, tuple[str, ...]], strict_common: bool = True) -> list[tuple[int, str]]:
    """(position, canonical app) for every app the goal clearly names."""
    found = []
    for canon, aliases in table.items():
        for alias in sorted({canon.lower(), *aliases}, key=len, reverse=True):
            pat = re.escape(alias).replace(r"\ ", r"\s+")
            for m in re.finditer(r"(?<![\w.@/-])" + pat + r"(?![\w-])", goal, re.I):
                word = m.group(0)
                common = alias in COMMON_WORDS
                if common and strict_common:
                    before = goal[:m.start()]
                    after = goal[m.end():]
                    cued = re.search(APP_CUE + r"$", before, re.I) is not None
                    app_word = re.match(r"\s+app\b", after, re.I) is not None
                    capital = word[:1].isupper() and m.start() > 0 and not re.search(r"[.!?]\s*$", before)
                    if not (cued or app_word or capital):
                        continue
                    if re.match(r"\s+(on|in|at|of)\s+(the\s+)?(web|website|online|google|gmail|linkedin|slack)\b",
                                after, re.I):
                        continue
                found.append((m.start(), canon))
                break
            else:
                continue
            break
    return sorted(found)


def _web_score(goal: str) -> int:
    low = goal.lower()
    n = len(WEB_WORDS.findall(goal))
    n += sum(1 for s in SERVICES if re.search(r"(?<![\w])" + re.escape(s) + r"(?![\w])", low))
    return n


def rules(goal: str, app: str | None = None, url: str | None = None) -> dict | None:
    """The cheap decision; None when it can't tell."""
    g = _norm(goal)
    if url:
        return _r("web", url=url, reason="You gave a web address")
    if app:
        if is_browser(app):
            if SCREEN_WORDS.search(g):
                return _r("screen", app=_canon(app, BROWSERS), reason="It's about the page open in your own browser")
            return _r("web", url=find_url(g), reason=f"Web work happens in Jarvis's own browser, not in {app}")
        if has_no_ax(app):
            return _r("screen", app=_canon(app, NO_AX_APPS),
                      reason=f"{_canon(app, NO_AX_APPS)} can't be worked in the background (no accessible controls)")
        return _r("app", app=_canon(app, APPS) or _norm(app), reason=f"You named {_norm(app)}")
    if not g:
        return None
    screen_ref = SCREEN_WORDS.search(g) is not None
    u = find_url(g)
    browsers = _mentions(g, BROWSERS, strict_common=False)
    if screen_ref:
        named = _mentions(g, APPS) or _mentions(g, NO_AX_APPS, strict_common=False)
        return _r("screen", app=(browsers or named or [(0, None)])[0][1],
                  reason="It's about what's on your screen right now")
    if u:
        return _r("web", url=u, reason="The goal names a website")
    no_ax = _mentions(g, NO_AX_APPS, strict_common=False)
    apps = _mentions(g, APPS)
    web = _web_score(g)
    if no_ax and not apps and not web:
        return _r("screen", app=no_ax[0][1], reason=f"{no_ax[0][1]} can't be worked in the background")
    if browsers and not apps:
        return _r("web", reason="Web work happens in Jarvis's own browser")
    if apps and not web:
        return _r("app", app=apps[0][1], reason=f"The goal names {apps[0][1]}")
    if web and not apps:
        return _r("web", reason="It's something online")
    if apps and web:
        return None          # e.g. "add my Gmail flight to Calendar": let the model decide
    for rx, app_name in VERB_HINTS:
        if rx.search(g):
            return _r("app", app=app_name, reason=f"That's a job for {app_name}")
    return None


def _r(mode: str, app: str | None = None, url: str | None = None, reason: str = "", by: str = "rules") -> dict:
    return {"mode": mode, "app": app or None, "url": url or None, "reason": reason, "by": by}


ROUTER_SYSTEM = """You decide how a Mac assistant should carry out a task WITHOUT using the user's screen.
Modes:
- "web": websites, online accounts, anything done in a web browser (the assistant has its own browser).
- "app": work inside one native macOS app (Notes, Reminders, Calendar, Mail, Messages, Finder, Pages, Numbers, TextEdit, Music, System Settings...). Give the app's exact name.
- "screen": ONLY if neither works: the task is about the page/window the user is looking at right now in their own browser, or an app with no accessible controls.
Reply with one JSON object only: {"mode": "web|app|screen", "app": "<app name or null>", "url": "<start URL or null>", "reason": "<a few words>"}"""


def llm_route(goal: str, app: str | None = None) -> dict | None:
    role = str((config.load_settings().get("agent") or {}).get("router_role") or "fast")
    msg = f"TASK: {goal}" + (f"\nAPP THE USER MENTIONED: {app}" if app else "")
    try:
        text = models.chat([{"role": "user", "content": msg}], role=role, system=ROUTER_SYSTEM, json=True,
                           timeout=25)
        out = models.parse_json(text)
    except (models.ModelUnavailable, json.JSONDecodeError, ValueError, TypeError) as e:
        log.info("router model unavailable/invalid: %s", e)
        return None
    if isinstance(out, list):
        out = next((x for x in out if isinstance(x, dict)), None)
    if not isinstance(out, dict):
        return None
    mode = str(out.get("mode") or "").strip().lower()
    if mode not in MODES:
        return None
    a = out.get("app")
    a = _norm(a) if isinstance(a, str) and _norm(a).lower() not in ("", "null", "none") else None
    u = out.get("url")
    u = u.strip() if isinstance(u, str) and u.strip().lower() not in ("", "null", "none") else None
    if u and not re.match(r"^https?://", u, re.I):
        u = find_url(u)
    if mode == "app":
        if not a or len(a) > 60 or not re.fullmatch(r"[\w][\w .&+'()-]*", a):
            return None
        if is_browser(a):
            mode, a = "web", None
        elif has_no_ax(a):
            mode = "screen"
        else:
            a = canonical_app(a) or a
    reason = _norm(out.get("reason"))[:160] or "Jarvis's model decided"
    return _r(mode, app=a if mode != "web" else None, url=u if mode == "web" else None, reason=reason, by="llm")


def route(goal: str, app: str | None = None, url: str | None = None, use_llm: bool = True) -> dict:
    r = rules(goal, app, url)
    if r is not None:
        return r
    if use_llm:
        r = llm_route(goal, app)
        if r is not None:
            return r
    return _r("web", reason="Jarvis will try this in its own browser", by="default")
