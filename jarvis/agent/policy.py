"""What needs the user's approval.

    needs_approval(action, element) -> str | None    # a human-readable reason, or None

Rules (deliberately conservative, cheap and explainable):
- Typing, selecting, ticking, scrolling, waiting, reading: never.
- Clicking a button-like element whose label/value matches settings.agent.approval_keywords
  ("Confirm booking — $412", "Submit", "Pay now", "Cancel subscription"...).
- Clicking a submit button of a POST form (it sends data somewhere), unless its label is plainly
  navigational ("Next", "Continue", "Search"...), or of any form whose action URL looks like a
  checkout / payment / confirmation endpoint.
- Links are judged by their label (a link labelled "Buy now" / "Cancel subscription" is gated
  even if its href looks harmless — sites often handle it in JS) and by where they go: a URL
  whose path/query looks like checkout / payment / confirmation, or that contains an approval
  keyword (/buy, /book, /subscription/cancel, ?action=submit). Plain navigational links
  ("Next", "View details", "Sign up") stay ungated so the agent can move through flows.
- Pressing a key that activates a focused button-like element or link (Enter/Return/
  NumpadEnter/Space) is judged exactly like clicking it; Enter inside a form field is judged
  as clicking that form's submit button.
- goto(url) to a URL that looks consequential by the same URL rules.
- Desktop (native app) elements: any Return/Enter press, with or without modifiers, needs approval.
- Mac apps (desktop + Take Over): shortcuts that quit, close, trash or log out (⌘Q, ⌘W, ⌘⌫, ⌥⌘Esc,
  ⇧⌘Q...), a window's close button, and buttons / menu items such as "Don't Save", "Quit",
  "Move to Trash", "Erase", "Allow" need approval.
- Take Over apps (app_reason): Jarvis itself, password managers / Keychain Access and System
  Settings › Privacy & Security need approval for every action; apps that can run commands or
  change the system (Terminal, Script Editor, System Settings...) for their first action.

- Fill with Jarvis (Take Over typing): text with a saved-card placeholder ({{card_number}}...) needs
  approval naming the site — "Enter your card ending 4242 on shop.example.com?" (card_reason; the
  runner lets one approval cover the card fields of that page in that task). Typing into a field that
  is a password (AXSecureTextField or classified as one) is refused: the runner asks the user instead
  (typing_refusal).

`element` is the observation dict for the target (web: role, name, type, value, href, submit,
form={method, action, submit_name}; desktop: role, name, value). It may be None.
"""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from .. import config

CONSEQUENTIAL_URL = re.compile(
    r"/(checkout|pay|payment|payments|purchase|place[-_]?order|confirm|confirmation|unsubscribe|delete)(?=$|[/?#._-])",
    re.I)
# Labels that only move you through a flow; used to excuse submit buttons of POST forms.
SAFE_LABELS = re.compile(
    r"^\s*(next|continue|go|search|find|filter|apply|sort|back|previous|prev|view|show|see|select|choose|"
    r"sign in|log in|login|check availability|update|refresh|add|save draft|preview|review)\b", re.I)
SAFE_PHRASES = ("sign in", "log in", "sign-in", "login")
# Extra phrases excused for links / URLs only: following a "Sign up" link just opens a form
# (submitting that form is still gated by the POST-form rule).
LINK_SAFE_PHRASES = ("sign up", "sign-up")
BUTTON_TYPES = ("submit", "button", "image", "reset")
ACTIVATE_BASES = {"Enter", "NumpadEnter", "Space"}   # base keys that activate a focused control / submit a form

_KEY_NAMES = {
    "enter": "Enter", "return": "Enter", "numpadenter": "NumpadEnter", "kpenter": "NumpadEnter",
    "space": "Space", "spacebar": "Space", "tab": "Tab", "escape": "Escape", "esc": "Escape",
    "backspace": "Backspace", "delete": "Delete", "del": "Delete", "insert": "Insert",
    "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
    "arrowup": "ArrowUp", "arrowdown": "ArrowDown", "arrowleft": "ArrowLeft", "arrowright": "ArrowRight",
    "pageup": "PageUp", "pagedown": "PageDown", "home": "Home", "end": "End",
}
_MOD_NAMES = {"cmd": "Meta", "command": "Meta", "meta": "Meta", "super": "Meta", "win": "Meta",
              "ctrl": "Control", "control": "Control", "alt": "Alt", "option": "Alt", "opt": "Alt",
              "shift": "Shift"}
KNOWN_MODS = {"Meta", "Control", "Alt", "Shift"}


def normalize_key(key) -> str:
    """Canonical Playwright-style key: ' ' → 'Space', 'cmd + return' → 'Meta+Enter', 'spacebar' → 'Space'.

    The web executor presses exactly this string and the policy judges exactly this string.
    Unknown base keys are returned as given (see is_known_key); empty input → ''.
    """
    if key is None:
        return ""
    s = str(key)
    if s and not s.strip():
        return "Tab" if s == "\t" else ("Enter" if s in ("\n", "\r", "\r\n") else "Space")
    s = s.strip()
    if not s:
        return ""
    if s == "+":
        tokens = ["+"]
    else:
        tokens = re.split(r"\s*\+\s*", s)
        if tokens and tokens[-1] == "" and s.endswith("++"):
            tokens = tokens[:-2] + ["+"]
        tokens = [t for t in tokens if t != ""] or [""]
    out = []
    for i, tok in enumerate(tokens):
        low = tok.lower()
        if i < len(tokens) - 1:
            out.append(_MOD_NAMES.get(low, tok))
        elif low in _KEY_NAMES:
            out.append(_KEY_NAMES[low])
        elif re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", low):
            out.append(low.upper())
        elif len(tok) == 1:
            out.append(tok)
        else:
            out.append(tok[:1].upper() + tok[1:])
    return "+".join(out)


def is_known_key(base: str) -> bool:
    return bool(base) and (base in set(_KEY_NAMES.values()) or len(base) == 1 or bool(re.fullmatch(r"F\d{1,2}", base)))
NEVER = {"type", "set_value", "select", "check", "scroll", "wait", "extract", "ask_user", "done", "fail", "hover",
         "focus", "activate", "open_app", "switch_app"}

# Mac apps: labels that discard, destroy, quit or grant something (judged on top of approval_keywords).
MAC_KEYWORDS = ("don't save", "dont save", "do not save", "discard", "quit", "close", "move to trash", "empty trash",
                "erase", "log out", "shut down", "restart", "uninstall", "revert", "replace", "overwrite",
                "remove", "allow", "always allow", "install", "force quit", "unlock")
# ⌘-shortcuts (base keys) that quit, close or trash: ⌘Q, ⌘W, ⌘⌫ (move to trash), ⌘⌦
MAC_DANGEROUS_BASES = {"q", "w", "Backspace", "Delete"}
CLOSE_SUBROLES = {"AXCloseButton"}


def mac_keyword_hit(text: str) -> str | None:
    t = " ".join((text or "").lower().replace("\u2019", "'").replace("_", " ").split())
    if not t:
        return None
    for kw in MAC_KEYWORDS:
        if re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", t):
            return kw
    return None


# ---------------------------------------------------------------- Take Over: which apps are sensitive

JARVIS_APPS = {"jarvis", "local.jarvis"}
PASSWORD_APPS = {"1password", "1password 7", "1password 8", "com.1password.1password", "com.agilebits.onepassword7",
                 "bitwarden", "com.bitwarden.desktop", "lastpass", "com.lastpass.lastpassmacdesktop", "dashlane",
                 "keepassxc", "org.keepassxc.keepassxc", "keeper password manager", "keeper", "enpass", "proton pass",
                 "passwords", "com.apple.passwords", "keychain access", "com.apple.keychainaccess"}
SETTINGS_APPS = {"system settings", "system preferences", "com.apple.systempreferences", "com.apple.settings"}
PRIVACY_TITLES = re.compile(r"privacy|security|passwords|login items|users & groups|touch id", re.I)
# Apps where keystrokes can run code (terminals, editors with a built-in terminal, script runners):
# Take Over asks before EVERY action in them.
CODE_APPS = {"terminal", "com.apple.terminal", "iterm", "iterm2", "com.googlecode.iterm2", "warp", "dev.warp.warp-stable",
             "ghostty", "com.mitchellh.ghostty", "kitty", "net.kovidgoyal.kitty", "alacritty", "org.alacritty",
             "hyper", "co.zeit.hyper", "wezterm", "com.github.wez.wezterm", "tabby", "termius",
             "script editor", "com.apple.scripteditor2", "automator", "com.apple.automator", "shortcuts",
             "com.apple.shortcuts", "visual studio code", "code", "com.microsoft.vscode", "cursor",
             "com.todesktop.230313mzl4w4u92", "zed", "dev.zed.zed", "windsurf", "xcode", "com.apple.dt.xcode",
             "intellij idea", "pycharm", "webstorm", "goland", "rubymine", "phpstorm", "clion", "rider", "datagrip",
             "android studio", "fleet", "sublime text", "com.sublimetext.4", "nova", "com.panic.nova",
             "python launcher", "utm", "parallels desktop", "docker desktop", "console", "activity monitor"}


def _norm_app(name: str | None) -> str:
    n = " ".join(str(name or "").strip().lower().split()).removesuffix(".app")
    return n.rsplit("/", 1)[-1]


# Families: editions and channels of the same tools ("IntelliJ IDEA CE", "Visual Studio Code - Insiders",
# com.jetbrains.pycharm.ce, com.microsoft.VSCodeInsiders...).
CODE_BUNDLE_PREFIXES = ("com.jetbrains.", "com.microsoft.vscode", "com.sublimetext.", "com.todesktop.", "dev.zed.",
                        "com.exafunction.", "com.googlecode.iterm", "dev.warp.", "com.mitchellh.ghostty",
                        "com.apple.dt.", "com.google.android.studio", "com.panic.nova", "io.alacritty",
                        "org.alacritty", "net.kovidgoyal.kitty", "com.github.wez.wezterm", "com.docker.")
CODE_NAME_PREFIXES = ("intellij idea", "pycharm", "webstorm", "goland", "rubymine", "phpstorm", "clion", "rider",
                      "datagrip", "dataspell", "rustrover", "aqua", "android studio", "visual studio code", "code -",
                      "cursor", "zed", "windsurf", "sublime text", "xcode", "iterm", "warp", "ghostty", "wezterm",
                      "terminal", "script editor", "parallels desktop", "docker desktop")


def is_code_app(names: set[str]) -> bool:
    """Can keystrokes in this app run code? Exact names, plus whole families by bundle id / name prefix."""
    for n in names:
        if n in CODE_APPS or n.startswith(CODE_BUNDLE_PREFIXES) or n.startswith(CODE_NAME_PREFIXES):
            return True
    return False


def app_reason(app: str | None, bundle_id: str | None = None, window_title: str | None = None) -> dict | None:
    """Take Over: {"reason", "every": bool} when acting in this app needs approval (every action, or
    only the first one), else None."""
    names = {_norm_app(app), _norm_app(bundle_id)} - {""}
    label = app or bundle_id or "this app"
    if names & JARVIS_APPS:
        return {"every": True, "reason": "This is Jarvis itself; Jarvis asks before it touches its own controls"}
    if names & PASSWORD_APPS:
        return {"every": True, "reason": f"{label} holds your passwords, so Jarvis asks before every action there"}
    if names & SETTINGS_APPS and PRIVACY_TITLES.search(window_title or ""):
        return {"every": True, "reason": "This is System Settings › Privacy & Security, so Jarvis asks before "
                                         "every action there"}
    if is_code_app(names):
        return {"every": True, "reason": f"{label} can run code, so Jarvis asks before every action there"}
    from .desktop import is_sensitive_app
    if any(is_sensitive_app(n) for n in names):
        return {"every": False, "reason": f"{label} can run commands or change system settings, so Jarvis asks "
                                          "before its first action there"}
    return None


def _keywords() -> list[str]:
    try:
        return [k.lower() for k in config.load_settings()["agent"].get("approval_keywords", []) if k]
    except Exception:  # unreadable settings must not crash the agent; fall back to defaults
        return [k.lower() for k in config.DEFAULTS["agent"]["approval_keywords"]]


def keyword_hit(text: str, extra_safe: tuple[str, ...] = ()) -> str | None:
    """The approval keyword found in `text` (as a whole word / phrase), or None."""
    t = " ".join((text or "").lower().replace("_", " ").split())
    if not t:
        return None
    for phrase in SAFE_PHRASES + tuple(extra_safe):
        t = t.replace(phrase, " ")
    for kw in _keywords():
        if re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?:s|es|ed)?(?![a-z0-9])", t):
            return kw
    return None


def _label(el: dict) -> str:
    parts = [el.get("name"), el.get("text"), el.get("label")]
    if (el.get("type") or "").lower() in ("submit", "button", "image", "reset") or el.get("role") == "button":
        parts.append(el.get("value"))
    seen, out = set(), []
    for p in parts:
        p = (str(p) if p is not None else "").strip()
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return " / ".join(out)


def _quote(el: dict) -> str:
    lab = _label(el) or el.get("role") or "element"
    return f"“{lab[:80]}”"


def _url_rest(url: str) -> str:
    """Path + query + fragment of `url` (the host is dropped: "book.example.com" is not a verb).
    Parsed the way a browser parses it (WHATWG treats "\\" like "/" in http(s) URLs, and
    percent-escapes in the path are decoded) so the checks see the URL the browser will open."""
    u = (url or "").strip().replace("\\", "/")
    if "://" in u or u.startswith("//"):
        p = urlsplit(u if "://" in u else "https:" + u)
        rest = p.path or ""
        if p.query:
            rest += "?" + p.query
        if p.fragment:
            rest += "#" + p.fragment
    else:
        rest = u
    return unquote(rest)


def url_reason(url: str) -> str | None:
    """Why opening `url` looks consequential, or None."""
    rest = _url_rest(url)
    if not rest:
        return None
    if CONSEQUENTIAL_URL.search(rest):
        return "looks like a checkout / payment / confirmation step"
    words = [w for w in re.split(r"[^a-z0-9]+", unquote(rest).lower()) if w]
    text = " ".join(words)
    kw = keyword_hit(text, LINK_SAFE_PHRASES)
    if not kw:
        tokens = set(words)
        for k in _keywords():
            parts = k.split()
            # multi-word keywords in any order: /subscription/cancel, /order/place
            if len(parts) > 1 and all(p in tokens or p + "s" in tokens for p in parts):
                kw = k
                break
    if kw:
        return f"contains “{kw}”"
    return None


def _is_link(el: dict) -> bool:
    href = (el.get("href") or "").strip()
    return (el.get("role") == "link" or el.get("tag") == "a") and bool(href) and not href.startswith(
        ("javascript:", "#")) and not el.get("submit")


def _activatable(el: dict) -> bool:
    """A focused element that Enter/Space activates like a click (button-ish or a link)."""
    if not el:
        return False
    role = (el.get("role") or "").lower()
    tag = (el.get("tag") or "").lower()
    typ = (el.get("type") or "").lower()
    if role in ("button", "link", "menuitem", "tab", "switch") or tag == "button":
        return True
    if tag == "input" and typ in BUTTON_TYPES:
        return True
    if el.get("submit"):
        return True
    return tag == "a" and bool(el.get("href"))


def _form_reason(form: dict | None, label: str, who: str) -> str | None:
    if not form:
        return None
    action = form.get("action") or ""
    if CONSEQUENTIAL_URL.search(_url_rest(action)):
        return f"{who} sends the form to {action}, which looks like a checkout/confirmation step"
    if (form.get("method") or "get").lower() == "post" and not SAFE_LABELS.search(label or ""):
        return f"{who} submits a form (it sends your data to the site)"
    return None


def is_desktop(element: dict | None, executor: str | None = None) -> bool:
    el = element or {}
    return executor in ("desktop", "screen") or bool(el.get("ax_role")) or str(el.get("tag") or "").startswith("AX")


def card_reason(action: dict) -> str | None:
    """Typing a saved card's details ({{card_…}} placeholders) needs the user's OK, naming the site.
    The runner puts the card's last four digits and the page's host on the action (card_last4 / card_host)."""
    from ..fill.card import placeholders_in
    if (action.get("type") or "").lower() != "type" or not placeholders_in(action.get("text")):
        return None
    last4 = str(action.get("card_last4") or "").strip()
    host = str(action.get("card_host") or "").strip()
    where = host or (f"this page in {action['app']}" if action.get("app") else "this page")
    return f"Enter your card ending {last4} on {where}?" if last4 else f"Enter your saved card on {where}?"


def typing_refusal(action: dict, element: dict | None) -> str | None:
    """Take Over never types into a password field (secure, or labelled like one): ask the user instead."""
    if (action or {}).get("type") != "type" or not element:
        return None
    from ..fill.fields import element_kind
    secure = bool(element.get("secure")) or "AXSecureTextField" in (element.get("ax_role"), element.get("subrole"),
                                                                     element.get("tag"))
    if not secure and element_kind(element) != "password":
        return None
    name = (element.get("name") or element.get("placeholder") or "password").strip()[:60]
    return (f"Jarvis doesn't type passwords. Please type it yourself into “{name}”, then reply here "
            "(for example “done”) and Jarvis will carry on.")


def needs_approval(action: dict, element: dict | None, executor: str | None = None) -> str | None:
    """`executor` ("web" | "desktop") is optional; desktop elements are also recognised by their AX role."""
    if not action:
        return None
    kind = (action.get("type") or "").lower()
    el = element or {}
    if kind == "type":
        r = card_reason(action)
        if r:
            return r
    if kind in NEVER:
        return None

    if kind == "goto":
        url = action.get("url") or ""
        why = url_reason(url)
        if why:
            return f"Opening {url} looks consequential (the address {why})"
        return None

    if kind in ("click", "press_element"):
        label = _label(el)
        if _is_link(el):
            href = el.get("href") or ""
            kw = keyword_hit(label, LINK_SAFE_PHRASES)
            if kw:
                return f"Clicking the link {_quote(el)} looks consequential (matches “{kw}”)"
            why = url_reason(href)
            if why:
                return f"The link {_quote(el)} goes to {href}, which {why}"
            return None
        kw = keyword_hit(label)
        if kw:
            return f"Clicking {_quote(el)} looks consequential (matches “{kw}”)"
        if is_desktop(el, executor):
            if el.get("subrole") in CLOSE_SUBROLES:
                return "Closing a window can discard unsaved changes"
            mk = mac_keyword_hit(" / ".join(str(x) for x in (label, el.get("description"), el.get("value") or "")
                                            if x))
            if mk:
                return f"Clicking {_quote(el)} may quit, close, discard or grant something (matches “{mk}”)"
        if el.get("submit"):
            r = _form_reason(el.get("form"), label, f"Clicking {_quote(el)}")
            if r:
                return r
        return None

    if kind == "press":
        raw = action.get("key")
        norm = normalize_key(raw)
        parts = norm.split("+") if norm else []
        if norm.endswith("++") or norm == "+":
            parts = (norm[:-2].split("+") if norm != "+" else []) + ["+"]
        base = parts[-1] if parts else ""
        mods = set(parts[:-1])
        if is_desktop(element, executor) and "Control" in mods and base.lower() in ("m", "j", "o"):
            # ⌃M / ⌃J / ⌃O are carriage return / line feed in terminals and many text fields: a Return in disguise
            return f"Pressing {norm} in a Mac app works like Return (it can send or run something)"
        if is_desktop(element, executor) and base in ("Enter", "NumpadEnter"):
            # in native apps Return sends (Messages, Mail), runs (Terminal) or confirms dialogs
            return f"Pressing {norm} in a Mac app can send, run or confirm something"
        if is_desktop(element, executor):
            low = base if base in ("Backspace", "Delete") else base.lower()
            if "Meta" in mods and low in MAC_DANGEROUS_BASES:
                what = {"q": "quits the app", "w": "closes the window"}.get(low, "moves things to the Trash")
                return f"The shortcut {norm} {what} (unsaved changes could be lost)"
            if "Meta" in mods and "Alt" in mods and base == "Escape":
                return f"The shortcut {norm} opens Force Quit"
        if not element and base in ACTIVATE_BASES and not is_desktop(element, executor):
            # we can't tell what has focus (e.g. a control inside a cross-origin frame): it could be a
            # Pay button or a form's submit, so ask
            return f"Pressing {norm} where Jarvis can't see what has focus could submit or confirm something"
        if _activatable(el):
            if base in ACTIVATE_BASES:
                # Enter/Space (with any modifiers) on a focused button or link activates it: same as clicking it
                return needs_approval({"type": "click"}, el)
            if not is_known_key(base) or not mods <= KNOWN_MODS:
                return f"Pressing an unrecognised key ({raw!r}) on {_quote(el)} might activate it"
        # shortcuts like cmd+enter / cmd+s / ctrl+enter can send or save
        if (("Meta" in mods and base.lower() in ("enter", "numpadenter", "s", "d"))
                or ("Control" in mods and base in ("Enter", "NumpadEnter"))):
            return f"The shortcut {norm} may send or save something"
        if base not in ("Enter", "NumpadEnter"):
            return None  # Space etc. in a text field just types
        if ((el.get("tag") == "textarea") or el.get("role") in ("textarea", "multiline")) and not (mods - {"Shift"}):
            return None  # Enter / Shift+Enter in a web textarea is a newline (desktop handled above)
        form = el.get("form")
        if form:
            submit_name = form.get("submit_name") or ""
            kw = keyword_hit(submit_name)
            if kw:
                return f"Pressing {norm} submits the form (its button is “{submit_name}”, matches “{kw}”)"
            r = _form_reason(form, submit_name, f"Pressing {norm}")
            if r:
                return r
        return None

    # unknown action types on an element: judge by its label
    kw = keyword_hit(_label(el))
    return f"{kind} on {_quote(el)} looks consequential (matches “{kw}”)" if kw else None
