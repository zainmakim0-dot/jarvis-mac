"""Read what's on screen where the cursor is: the app, the focused field, the conversation.

`capture()` never raises. It returns whatever it could read plus `notes` explaining what was
missing (no Accessibility, no Full Disk Access, an app that exposes nothing...). All AX calls go
through `axutil.ax()` (fakeable) and are bounded by a messaging timeout and node/time budgets.
"""
from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import axutil
from .textutil import dequote, display_name, email_of, parse_lines, quote_sender, split_quote

MAIL = "com.apple.mail"
MESSAGES = "com.apple.MobileSMS"
CHAT_APPS = {
    "com.tinyspeck.slackmacgap": "Slack", "com.hnc.Discord": "Discord", "net.whatsapp.WhatsApp": "WhatsApp",
    "ru.keepcoder.Telegram": "Telegram", "com.tdesktop.Telegram": "Telegram", "org.whispersystems.signal-desktop": "Signal",
    "com.microsoft.teams": "Teams", "com.microsoft.teams2": "Teams", "com.facebook.archon": "Messenger",
    "com.apple.iChat": "Messages",
}
EMAIL_APPS = {"com.microsoft.Outlook", "com.readdle.smartemail-Mac", "com.superhuman.electron", "it.bloop.airmail2",
              "com.mimestream.Mimestream", "com.google.Gmail"}
BROWSERS = {"com.google.Chrome", "com.apple.Safari", "company.thebrowser.Browser", "org.mozilla.firefox",
            "com.brave.Browser", "com.microsoft.edgemac", "com.operasoftware.Opera", "com.vivaldi.Vivaldi"}
# Chromium/Electron only expose web content to AX when asked
MANUAL_AX = {"com.google.Chrome", "com.brave.Browser", "com.microsoft.edgemac", "company.thebrowser.Browser",
             "com.tinyspeck.slackmacgap", "com.hnc.Discord", "com.microsoft.teams2", "com.superhuman.electron",
             "org.whispersystems.signal-desktop", "com.microsoft.VSCode"}
TEXT_ROLES = {"AXTextArea", "AXTextField", "AXComboBox", "AXSearchField", "AXWebArea"}
CHAT_DB = Path.home() / "Library/Messages/chat.db"
APPLE_EPOCH = 978307200


@dataclass
class Context:
    app: str = ""
    bundle_id: str = ""
    pid: int | None = None
    window_title: str = ""
    selected_text: str = ""
    field_text: str = ""          # the focused field's full value (when readable)
    before_cursor: str = ""
    after_cursor: str = ""
    already_typed: str = ""       # what the user has written of their reply so far
    recipient: str = ""           # best guess: "Name <email>" | name | handle
    recipient_email: str = ""
    subject: str = ""
    thread_text: str = ""         # the conversation being replied to (most recent last)
    kind: str = "other"           # email | message | chat | other
    role: str = ""                # AX role of the focused element
    caret_rect: tuple | None = None   # (x, y, w, h) screen coords, top-left origin
    selection_range: tuple | None = None
    insert_after_selection: bool = False  # selection is the message being replied to: don't replace it
    notes: list = field(default_factory=list)
    element: object = field(default=None, repr=False, compare=False)   # AX element (not serialised)
    ms: int = 0

    def to_dict(self) -> dict:
        # not asdict(): it deep-copies every field, and the live AX element can't be copied
        from dataclasses import fields as _fields
        return {f.name: (list(v) if isinstance(v := getattr(self, f.name), (list, tuple)) else v)
                for f in _fields(self) if f.name != "element"}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Context":
        d = dict(d or {})
        if "thread" in d and "thread_text" not in d:          # server body shape
            d["thread_text"] = d.pop("thread")
        if "field_text" in d and "already_typed" not in d:
            d["already_typed"] = d.get("field_text") or ""
        known = {f for f in cls.__dataclass_fields__}
        ctx = cls(**{k: v for k, v in d.items() if k in known and k != "element"})
        if ctx.recipient and not ctx.recipient_email:
            ctx.recipient_email = email_of(ctx.recipient)
        if ctx.kind not in ("email", "message", "chat", "other"):
            ctx.kind = "other"
        return ctx

    def summary(self) -> dict:
        """Metadata only — safe for logs (no text content)."""
        return {"app": self.app, "bundle_id": self.bundle_id, "kind": self.kind, "role": self.role,
                "thread_chars": len(self.thread_text), "typed_chars": len(self.already_typed),
                "has_selection": bool(self.selected_text), "has_recipient": bool(self.recipient),
                "notes": list(self.notes), "ms": self.ms}


# ---------------------------------------------------------------- capture

def capture(a=None, pid: int | None = None) -> Context:
    """Read the frontmost app's focused field (or, with `pid`, that app's)."""
    t0 = time.monotonic()
    ctx = Context()
    try:
        a = a or axutil.ax()
        front = (a.app_info(pid) if pid and hasattr(a, "app_info") else None) or a.frontmost() or {}
        ctx.app, ctx.bundle_id, ctx.pid = front.get("name", ""), front.get("bundle_id", ""), front.get("pid")
        ctx.kind = _kind_for_app(ctx.bundle_id, "")
        if not a.trusted():
            ctx.notes.append("Accessibility permission not granted — can't read the focused field "
                             "(System Settings → Privacy & Security → Accessibility).")
            return _finish(ctx, t0)
        if ctx.pid is None:
            ctx.notes.append("no frontmost app")
            return _finish(ctx, t0)
        app_el = a.app_element(ctx.pid)
        if ctx.bundle_id in MANUAL_AX:
            a.set_attr(app_el, "AXManualAccessibility", True)
        focused = a.attr(app_el, "AXFocusedUIElement")
        window = a.attr(app_el, "AXFocusedWindow") or (a.attr(focused, "AXWindow") if focused is not None else None)
        ctx.window_title = str(a.attr(window, "AXTitle") or "")
        ctx.kind = _kind_for_app(ctx.bundle_id, ctx.window_title)
        if focused is None:
            ctx.notes.append(f"{ctx.app or 'this app'} doesn't expose a focused element to Accessibility")
        else:
            ctx.element = focused
            _read_field(a, focused, ctx)
            if ctx.role == "AXSecureTextField" or a.attr(focused, "AXSubrole") == "AXSecureTextField":
                ctx.notes.append("focused field is a password field — not reading it")
                ctx.field_text = ctx.before_cursor = ctx.after_cursor = ctx.selected_text = ""
                return _finish(ctx, t0)
        if ctx.bundle_id == MAIL:
            _mail(a, window, focused, ctx)
        elif ctx.bundle_id == MESSAGES:
            _messages(a, window, focused, ctx)
        else:
            _generic(a, window, focused, ctx)
        _guess_recipient(ctx)
    except Exception as e:  # never throw
        ctx.notes.append(f"capture error: {type(e).__name__}: {e}")
    return _finish(ctx, t0)


def _finish(ctx: Context, t0: float) -> Context:
    ctx.ms = int((time.monotonic() - t0) * 1000)
    ctx.thread_text = (ctx.thread_text or "").strip()[-8000:]
    return ctx


def _kind_for_app(bundle_id: str, title: str) -> str:
    if bundle_id == MAIL or bundle_id in EMAIL_APPS:
        return "email"
    if bundle_id == MESSAGES:
        return "message"
    if bundle_id in CHAT_APPS:
        return "chat"
    t = (title or "").lower()
    if bundle_id in BROWSERS or not bundle_id:
        if any(w in t for w in ("gmail", "outlook", "inbox", "mail", "superhuman", "fastmail", "proton mail")):
            return "email"
        if any(w in t for w in ("slack", "whatsapp", "messenger", "discord", "telegram", "teams", "linkedin")):
            return "chat"
    return "other"


def _read_field(a, el, ctx: Context) -> None:
    ctx.role = str(a.attr(el, "AXRole") or "")
    value = a.attr(el, "AXValue")
    value = value if isinstance(value, str) else ""
    sel = a.attr(el, "AXSelectedText")
    ctx.selected_text = sel if isinstance(sel, str) else ""
    rng = a.attr(el, "AXSelectedTextRange")
    if isinstance(rng, (tuple, list)) and len(rng) == 2:
        ctx.selection_range = (int(rng[0]), int(rng[1]))
    ctx.field_text = value
    if value and ctx.selection_range:
        loc, ln = ctx.selection_range
        ctx.before_cursor, ctx.after_cursor = value[:loc], value[loc + ln:]
    elif value:
        ctx.before_cursor = value
    elif ctx.selection_range:
        s = a.param_attr(el, "AXStringForRange", (max(0, ctx.selection_range[0] - 6000), min(6000, ctx.selection_range[0])))
        if isinstance(s, str):
            ctx.before_cursor = s
    if ctx.selection_range:
        r = a.param_attr(el, "AXBoundsForRange", (ctx.selection_range[0], max(ctx.selection_range[1], 0)))
        if isinstance(r, tuple) and len(r) == 4 and (r[2] > 0 or r[3] > 0 or r[0] > 0):
            ctx.caret_rect = r
    if ctx.caret_rect is None:
        pos, size = a.attr(el, "AXPosition"), a.attr(el, "AXSize")
        if isinstance(pos, tuple) and isinstance(size, tuple):
            ctx.caret_rect = (pos[0], pos[1] + min(size[1], 24), 1.0, 1.0)


# ---------------------------------------------------------------- Mail

def _labels(a, el) -> str:
    return " ".join(str(a.attr(el, k) or "") for k in ("AXDescription", "AXTitle", "AXPlaceholderValue",
                                                         "AXIdentifier")).strip().lower()


def _mail(a, window, focused, ctx: Context) -> None:
    to, subject, body_el = "", "", None
    for el, _ in axutil.walk(a, window, max_nodes=500, max_depth=16, budget_s=1.0):
        role = a.attr(el, "AXRole")
        if role in ("AXTextField", "AXTokenField", "AXComboBox"):
            lab = _labels(a, el).rstrip(":")
            if not to and re.match(r"^to\b", lab):
                to = _field_value(a, el)
            elif not subject and lab.startswith("subject"):
                subject = _field_value(a, el)
        elif role == "AXWebArea" and body_el is None:
            body_el = el
    if focused is not None and ctx.role in ("AXWebArea", "AXTextArea") and body_el is None:
        body_el = focused
    body = axutil.text_of(a, body_el) if body_el is not None else ""
    if not body and body_el is not None:
        body = axutil.static_text(a, body_el, max_chars=12000)
    ctx.subject = subject or re.sub(r"\s*[—-]\s*(Mail|Re:.*)?$", "", ctx.window_title).strip()
    if to:
        ctx.recipient = to.split(",")[0].strip()
    if body:
        typed, quoted = split_quote(body)
        ctx.already_typed = typed
        ctx.thread_text = dequote(quoted) if quoted else ""
        sender = quote_sender(quoted) if quoted else None
        if sender and not ctx.recipient:
            ctx.recipient = sender
        if quoted:
            ctx.thread_text = (f"From: {sender}\n" if sender else "") + ctx.thread_text
    else:
        ctx.notes.append("couldn't read the Mail message body via Accessibility")
        ctx.already_typed = ctx.before_cursor
    if not ctx.thread_text and ctx.subject:
        prev = _kb_thread_by_subject(ctx.subject)
        if prev:
            ctx.thread_text = prev
            ctx.notes.append("thread taken from the knowledge base (no quoted original in the reply)")
    if not ctx.thread_text:
        ctx.notes.append("no quoted original found — drafting from the subject and recipient only")


def _field_value(a, el) -> str:
    v = a.attr(el, "AXValue")
    if isinstance(v, str) and v.strip():
        return v.strip()
    # token fields: the tokens are children
    parts = []
    for k in a.attr(el, "AXChildren") or []:
        t = a.attr(k, "AXValue") or a.attr(k, "AXTitle") or a.attr(k, "AXDescription")
        if isinstance(t, str) and t.strip():
            parts.append(t.strip())
    return ", ".join(parts)


def _norm_subject(s: str) -> str:
    return re.sub(r"^\s*((re|fwd?|aw|sv)\s*:\s*)+", "", s or "", flags=re.I).strip().lower()


def _kb_thread_by_subject(subject: str) -> str:
    try:
        from .. import store
        subj = _norm_subject(subject)
        if not subj:
            return ""
        rows = store.rows("SELECT title, body, author, meta FROM items WHERE kind='email' ORDER BY ts DESC LIMIT 400")
        for r in rows:
            if _norm_subject(r["title"]) == subj and not (r.get("meta") or {}).get("from_me"):
                top, _ = split_quote(r["body"])
                return f"From: {r['author'] or ''}\n{top[:4000]}"
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------- Messages

BALLOON_IDS = ("CKBalloonTextView",)   # a message bubble's text (selectable, not where you type)


def _is_messages_compose(a, el) -> bool:
    if el is None or a.attr(el, "AXRole") not in ("AXTextArea", "AXTextField"):
        return False
    if str(a.attr(el, "AXIdentifier") or "") in BALLOON_IDS:
        return False
    return a.settable(el, "AXValue")


def _messages_compose(a, window):
    """The reply box: an editable text area that isn't a bubble; prefer one labelled iMessage / Text Message."""
    best = None
    for el, _ in axutil.walk(a, window, max_nodes=900, max_depth=24, budget_s=0.8):
        if _is_messages_compose(a, el):
            lab = _labels(a, el)
            if any(w in lab for w in ("imessage", "text message", "message", "rcs", "sms")):
                return el
            best = best or el
    return best


def _messages(a, window, focused, ctx: Context) -> None:
    ctx.kind = "message"
    if not _is_messages_compose(a, focused):
        # focus is on a message bubble (or nothing): read and write the reply box, not the bubble
        compose = _messages_compose(a, window) if window is not None else None
        ctx.field_text = ctx.before_cursor = ctx.after_cursor = ctx.selected_text = ""
        ctx.selection_range = None
        ctx.element = compose
        if compose is not None:
            _read_field(a, compose, ctx)
        else:
            ctx.notes.append("couldn't find the Messages reply box — click in it and try again")
    ctx.already_typed = ctx.field_text or ctx.before_cursor
    name = ctx.window_title if ctx.window_title and ctx.window_title.lower() != "messages" else ""
    if not name:
        name = _messages_selected_conversation(a, window)
    ctx.recipient = name
    lines, note = (None, "no conversation name visible")
    if name:
        lines, note = read_chat_db(name)
    if lines:
        ctx.thread_text = "\n".join(lines)
    else:
        if note:
            ctx.notes.append(note)
        txt = axutil.static_text(a, window, max_chars=4000) if window is not None else ""
        if txt:
            ctx.thread_text = txt
            ctx.notes.append("read the visible transcript via Accessibility")
        else:
            ctx.notes.append("couldn't read the Messages transcript")


def _messages_selected_conversation(a, window) -> str:
    for el, _ in axutil.walk(a, window, max_nodes=300, max_depth=12, budget_s=0.6):
        if a.attr(el, "AXRole") in ("AXRow", "AXCell") and a.attr(el, "AXSelected") is True:
            d = a.attr(el, "AXDescription") or ""
            if not d:
                d = axutil.static_text(a, el, max_chars=200, max_nodes=20)
            if isinstance(d, str) and d.strip():
                return d.strip().split("\n")[0].split(",")[0].strip()
    return ""


def _decode_attributed(blob: bytes | None) -> str:
    """Pull the plain string out of an NSAttributedString typedstream (chat.db attributedBody)."""
    if not blob:
        return ""
    try:
        i = blob.find(b"NSString")
        if i < 0:
            return ""
        j = blob.find(b"+", i)
        if j < 0:
            return ""
        j += 1
        n = blob[j]
        j += 1
        if n == 0x81:
            n = int.from_bytes(blob[j:j + 2], "little"); j += 2
        elif n == 0x82:
            n = int.from_bytes(blob[j:j + 4], "little"); j += 4
        return blob[j:j + n].decode("utf-8", "replace")
    except Exception:
        return ""


def _open_ro(path: Path) -> sqlite3.Connection:
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)
        c.execute("SELECT 1 FROM message LIMIT 1")
        return c
    except sqlite3.OperationalError as e:
        if "locked" not in str(e):
            raise
        tmp = Path(tempfile.mkdtemp()) / "chat.db"
        shutil.copy2(path, tmp)
        for ext in ("-wal", "-shm"):
            if Path(str(path) + ext).exists():
                shutil.copy2(str(path) + ext, str(tmp) + ext)
        return sqlite3.connect(f"file:{tmp}?mode=ro", uri=True, timeout=1)


def _kb_handles(name: str) -> tuple[set, set]:
    """Handles / chat ids for a conversation name, from message items in the KB."""
    handles, chats = set(), set()
    try:
        from .. import store
        for r in store.rows("SELECT meta FROM items WHERE kind='message' AND title=? COLLATE NOCASE "
                            "ORDER BY ts DESC LIMIT 20", (name,)):
            m = r.get("meta") or {}
            for h in m.get("handles") or []:
                handles.add(str(h))
            if m.get("chat"):
                chats.add(str(m["chat"]))
    except Exception:
        pass
    return handles, chats


def read_chat_db(name: str, limit: int = 24, path: Path | None = None) -> tuple[list[str] | None, str]:
    """Recent messages of the conversation called `name`, read-only. Returns (lines, note)."""
    path = Path(path or CHAT_DB)
    if not path.exists():
        return None, "Messages database not found"
    try:
        conn = _open_ro(path)
    except Exception:
        return None, "no Full Disk Access — can't read Messages history (System Settings → Privacy & Security → Full Disk Access)"
    try:
        handles, chats = _kb_handles(name)
        if "@" in name or re.fullmatch(r"[+\d\s().-]{6,}", name):
            handles.add(re.sub(r"[\s().-]", "", name))
        q = ("SELECT c.ROWID FROM chat c WHERE c.display_name = ? COLLATE NOCASE OR c.chat_identifier = ? "
             + (f"OR c.chat_identifier IN ({','.join('?' * len(handles))}) " if handles else "")
             + (f"OR c.guid IN ({','.join('?' * len(chats))}) " if chats else ""))
        ids = [r[0] for r in conn.execute(q, (name, name, *handles, *chats)).fetchall()]
        if not ids and handles:
            ids = [r[0] for r in conn.execute(
                f"SELECT chj.chat_id FROM chat_handle_join chj JOIN handle h ON h.ROWID=chj.handle_id "
                f"WHERE h.id IN ({','.join('?' * len(handles))})", tuple(handles)).fetchall()]
        if not ids:
            return None, "conversation not found in Messages history"
        rows = conn.execute(
            f"SELECT m.text, m.attributedBody, m.is_from_me, m.date, h.id FROM message m "
            f"JOIN chat_message_join cmj ON cmj.message_id = m.ROWID LEFT JOIN handle h ON h.ROWID = m.handle_id "
            f"WHERE cmj.chat_id IN ({','.join('?' * len(ids))}) ORDER BY m.date DESC LIMIT ?",
            (*ids, limit)).fetchall()
        lines = []
        for text, ab, from_me, _date, handle in reversed(rows):
            t = text if text else _decode_attributed(ab)
            t = (t or "").replace("￼", "").strip()
            if not t:
                continue
            who = "Me" if from_me else (name if len(ids) == 1 and not _is_group(conn, ids[0]) else (handle or name))
            lines.append(f"{who}: {t}")
        return (lines or None), ("" if lines else "conversation has no text messages")
    except Exception as e:
        return None, f"couldn't read Messages history: {type(e).__name__}"
    finally:
        conn.close()


def _is_group(conn, chat_id) -> bool:
    try:
        n = conn.execute("SELECT COUNT(*) FROM chat_handle_join WHERE chat_id=?", (chat_id,)).fetchone()[0]
        return n > 1
    except Exception:
        return False


# ---------------------------------------------------------------- generic apps

def _web_ancestor(a, el, max_up: int = 25):
    cur = el
    for _ in range(max_up):
        if cur is None:
            return None
        if a.attr(cur, "AXRole") == "AXWebArea":
            return cur
        cur = a.attr(cur, "AXParent")
    return None


def _generic(a, window, focused, ctx: Context) -> None:
    if ctx.selected_text.strip():
        # the selection is the message to reply to; insert after it rather than over it
        ctx.thread_text = ctx.selected_text
        ctx.already_typed = ""
        ctx.insert_after_selection = bool(ctx.field_text) and ctx.role in TEXT_ROLES
        return
    ctx.already_typed = ctx.before_cursor
    area = None
    if focused is not None:
        area = _web_ancestor(a, focused)
    if area is None and window is not None:
        for el, _ in axutil.walk(a, window, max_nodes=200, max_depth=10, budget_s=0.5):
            if a.attr(el, "AXRole") == "AXWebArea":
                area = el
                break
    visible = ""
    if area is not None:
        visible = axutil.static_text(a, area, max_chars=6000, max_nodes=800)
    elif window is not None:
        visible = axutil.static_text(a, window, max_chars=6000, max_nodes=500)
    # drop the focused field's own text and the window title: what's left is the conversation
    own = (ctx.field_text or "").strip()
    keep = []
    for ln in visible.splitlines():
        st = ln.strip()
        if not st or st == ctx.window_title.strip() or (own and st in own):
            continue
        keep.append(ln)
    visible = "\n".join(keep).strip()
    if visible and len(visible) > 20:
        ctx.thread_text = visible
    elif ctx.before_cursor.strip():
        # a plain document: the message sits above, the user's reply is the last paragraph
        before = ctx.before_cursor
        parts = re.split(r"\n\s*\n", before.rstrip("\n"))
        if len(parts) >= 2 and not before.endswith("\n\n"):
            ctx.already_typed = parts[-1]
            ctx.thread_text = before[: len(before.rstrip("\n")) - len(parts[-1])].strip()
        else:
            ctx.thread_text, ctx.already_typed = before.strip(), ""
        ctx.notes.append("no separate conversation visible — using the text above the cursor")
    else:
        ctx.notes.append("nothing to reply to: select the message first, or put the cursor in a reply box")
    if ctx.kind == "other" and ctx.thread_text:
        if re.search(r"^(From|To|Subject):", ctx.thread_text, re.M) or re.search(r"\bwrote:\s*$", ctx.thread_text, re.M):
            ctx.kind = "email"


def _guess_recipient(ctx: Context) -> None:
    if not ctx.recipient and ctx.thread_text:
        m = re.search(r"^From:\s*([^\n]+)", ctx.thread_text, re.M)
        if m:
            ctx.recipient = m.group(1).strip()
        else:
            speakers = [w for w, _ in parse_lines(ctx.thread_text[-3000:]) if w.lower() not in ("me", "you")]
            names = [w for w in speakers if re.fullmatch(r"[A-Z][\w'.-]*(?: [A-Z][\w'.-]*){0,2}", w)]
            if names:
                ctx.recipient = names[-1]
    if not ctx.recipient and ctx.kind == "chat" and ctx.window_title:
        t = re.sub(r"\s*[-|—]\s*(Slack|Discord|WhatsApp|Telegram|Microsoft Teams|Messenger).*$", "", ctx.window_title)
        t = re.sub(r"\s*\(DM\)|\s*\(Channel\)", "", t).strip()
        if t and len(t) < 60:
            ctx.recipient = t
    if ctx.recipient and not ctx.recipient_email:
        ctx.recipient_email = email_of(ctx.recipient)
    if ctx.recipient and not ctx.recipient_email:
        # look the name up in the KB (Mail's To: field often shows display names only)
        try:
            from .. import store
            nm = display_name(ctx.recipient)
            r = store.one("SELECT author FROM items WHERE kind='email' AND author LIKE ? ORDER BY ts DESC LIMIT 1",
                          (f"{nm} <%",))
            if r and r.get("author"):
                ctx.recipient_email = email_of(r["author"])
        except Exception:
            pass
