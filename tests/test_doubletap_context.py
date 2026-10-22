import sqlite3

import pytest

from jarvis import store
from jarvis.doubletap import axutil, context, insert
from jarvis.doubletap.context import Context


class El:
    def __init__(self, role, children=(), **attrs):
        self.attrs = {"AXRole": role, **attrs}
        self.attrs["AXChildren"] = list(children)
        for c in children:
            c.attrs["AXParent"] = self


class FakeAX:
    """Mimics the adapter: AXSelectedText inserts at AXSelectedTextRange like a real text view."""

    def __init__(self, front, app_el, trusted=True, settable=True, broken_set=False):
        self.front, self.app_el, self._trusted = front, app_el, trusted
        self.settable_ok, self.broken_set = settable, broken_set
        self.sets = []

    def trusted(self, prompt=False):
        return self._trusted

    def frontmost(self):
        return self.front

    def app_element(self, pid):
        return self.app_el

    def attr(self, el, name):
        return None if el is None else el.attrs.get(name)

    def settable(self, el, name):
        return el is not None and not el.attrs.get("_readonly") and self.settable_ok

    def param_attr(self, el, name, param):
        v = el.attrs.get("AXValue") if el is not None else None
        if name == "AXStringForRange" and isinstance(v, str):
            return v[param[0]:param[0] + param[1]]
        if name == "AXBoundsForRange":
            return el.attrs.get("_bounds")
        return None

    def set_attr(self, el, name, value):
        self.sets.append((name, value))
        if name == "AXSelectedText":
            if not self.settable_ok:
                return False
            if self.broken_set:
                return True            # claims success, changes nothing (Electron-style)
            v = el.attrs.get("AXValue", "")
            loc, ln = el.attrs.get("AXSelectedTextRange", (len(v), 0))
            el.attrs["AXValue"] = v[:loc] + value + v[loc + ln:]
            el.attrs["AXSelectedTextRange"] = (loc + len(value), 0)
            return True
        el.attrs[name] = value
        return True


@pytest.fixture(autouse=True)
def restore_adapter():
    yield
    axutil.set_adapter(None)


def textedit(value="Hello Sam,\n", sel=None, selected=""):
    field = El("AXTextArea", AXValue=value, AXSelectedTextRange=sel or (len(value), 0), AXSelectedText=selected,
               _bounds=(400.0, 300.0, 1.0, 16.0))
    win = El("AXWindow", [El("AXScrollArea", [field])], AXTitle="Untitled")
    app = El("AXApplication", [win], AXFocusedUIElement=field, AXFocusedWindow=win)
    return FakeAX({"pid": 42, "name": "TextEdit", "bundle_id": "com.apple.TextEdit"}, app), field


def test_capture_generic_field():
    a, field = textedit("Sam asked: can you send the deck?\n\nSure — ", sel=(43, 0))
    ctx = context.capture(a)
    assert ctx.app == "TextEdit" and ctx.pid == 42 and ctx.role == "AXTextArea"
    assert ctx.window_title == "Untitled"
    assert ctx.before_cursor == "Sam asked: can you send the deck?\n\nSure — "[:43]
    assert ctx.caret_rect == (400.0, 300.0, 1.0, 16.0)
    assert ctx.thread_text == "Sam asked: can you send the deck?"     # the message above
    assert ctx.already_typed == "Sure — "                               # the reply being written
    assert ctx.element is field
    assert "element" not in ctx.to_dict()


def test_capture_selection_is_message_to_reply_to():
    v = "Jordan: dinner tonight?\n"
    a, _ = textedit(v, sel=(0, len(v) - 1), selected=v[:-1])
    ctx = context.capture(a)
    assert ctx.thread_text == "Jordan: dinner tonight?" and ctx.insert_after_selection
    assert ctx.recipient == "Jordan"
    m = insert.insert("haha yes", ctx, a)
    assert m == "ax" and _field(a).attrs["AXValue"] == "Jordan: dinner tonight?\n\nhaha yes\n"


def _field(a):
    return a.app_el.attrs["AXFocusedUIElement"]


def test_capture_never_throws_and_explains():
    a = FakeAX({"pid": 1, "name": "X", "bundle_id": "x"}, El("AXApplication"), trusted=False)
    ctx = context.capture(a)
    assert any("Accessibility" in n for n in ctx.notes)

    class Exploding(FakeAX):
        def attr(self, el, name):
            raise RuntimeError("AX hung")
    ctx = context.capture(Exploding({"pid": 1, "name": "X", "bundle_id": "x"}, El("AXApplication")))
    assert any("capture error" in n for n in ctx.notes)
    a = FakeAX({"pid": 1, "name": "X", "bundle_id": "x"}, El("AXApplication"))
    ctx = context.capture(a)
    assert any("focused element" in n for n in ctx.notes)


def test_password_field_not_read():
    f = El("AXTextField", AXValue="hunter2", AXSubrole="AXSecureTextField")
    a = FakeAX({"pid": 1, "name": "Safari", "bundle_id": "com.apple.Safari"},
               El("AXApplication", [], AXFocusedUIElement=f))
    ctx = context.capture(a)
    assert ctx.field_text == "" and any("password" in n for n in ctx.notes)


def test_capture_mail_reply():
    body = ("Hey Sam —\n\nFriday works\n\nOn Tue, Oct 20, 2026 at 3:14 PM, Sam Lee <sam@acme.com> wrote:\n"
            "> Hi Maya, can we move Thursday's sync to Friday?\n> Sam")
    web = El("AXWebArea", AXValue=body, AXSelectedTextRange=(23, 0))
    to = El("AXTextField", AXDescription="To:", AXValue="Sam Lee <sam@acme.com>")
    subj = El("AXTextField", AXDescription="Subject:", AXValue="Re: Thursday sync")
    win = El("AXWindow", [El("AXGroup", [to, subj]), El("AXScrollArea", [web])], AXTitle="Re: Thursday sync")
    app = El("AXApplication", [win], AXFocusedUIElement=web, AXFocusedWindow=win)
    ctx = context.capture(FakeAX({"pid": 7, "name": "Mail", "bundle_id": "com.apple.mail"}, app))
    assert ctx.kind == "email" and ctx.subject == "Re: Thursday sync"
    assert ctx.recipient == "Sam Lee <sam@acme.com>" and ctx.recipient_email == "sam@acme.com"
    assert ctx.already_typed == "Hey Sam —\n\nFriday works"
    assert "can we move Thursday's sync" in ctx.thread_text and "\n>" not in ctx.thread_text
    assert ctx.thread_text.startswith("From: Sam Lee")


def test_capture_mail_token_field_and_kb_lookup():
    store.upsert_item(store.Item(source="t", ext_id="1", kind="email", title="Deck", body="Can you send the deck?",
                                 ts=1.0, author="Priya Patel <priya@lumen.io>"))
    web = El("AXWebArea", AXValue="")
    to = El("AXTextField", [El("AXStaticText", AXValue="Priya Patel")], AXDescription="To:")
    win = El("AXWindow", [to, web], AXTitle="Re: Deck")
    app = El("AXApplication", [win], AXFocusedUIElement=web, AXFocusedWindow=win)
    ctx = context.capture(FakeAX({"pid": 7, "name": "Mail", "bundle_id": "com.apple.mail"}, app))
    assert ctx.recipient == "Priya Patel" and ctx.recipient_email == "priya@lumen.io"
    assert "Can you send the deck?" in ctx.thread_text      # from the KB by subject


def _chat_db(path):
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, guid TEXT, chat_identifier TEXT, display_name TEXT);
    CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
    CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER);
    CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, attributedBody BLOB, is_from_me INTEGER, date INTEGER, handle_id INTEGER);
    CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
    INSERT INTO chat VALUES (1, 'iMessage;-;+14155550111', '+14155550111', '');
    INSERT INTO handle VALUES (1, '+14155550111');
    INSERT INTO chat_handle_join VALUES (1, 1);
    INSERT INTO message VALUES (1, 'dinner tonight?', NULL, 0, 100, 1);
    INSERT INTO message VALUES (2, 'yes!!', NULL, 1, 200, 0);
    INSERT INTO chat_message_join VALUES (1, 1), (1, 2), (1, 3);
    """)
    blob = (b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject"
            b"\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+\x11thai place on 5th\x86")
    c.execute("INSERT INTO message VALUES (3, NULL, ?, 0, 300, 1)", (blob,))
    c.commit()
    c.close()


def test_capture_messages_reads_chat_db(tmp_path, monkeypatch):
    db = tmp_path / "chat.db"
    _chat_db(db)
    monkeypatch.setattr(context, "CHAT_DB", db)
    store.upsert_item(store.Item(source="t", ext_id="m", kind="message", title="Jordan", body="Jordan: hi", ts=1.0,
                                 meta={"handles": ["+14155550111"], "chat": "iMessage;-;+14155550111"}))
    field = El("AXTextField", AXValue="")
    win = El("AXWindow", [field], AXTitle="Jordan")
    app = El("AXApplication", [win], AXFocusedUIElement=field, AXFocusedWindow=win)
    ctx = context.capture(FakeAX({"pid": 9, "name": "Messages", "bundle_id": "com.apple.MobileSMS"}, app))
    assert ctx.kind == "message" and ctx.recipient == "Jordan"
    assert ctx.thread_text == "Jordan: dinner tonight?\nMe: yes!!\nJordan: thai place on 5th"


def test_messages_without_full_disk_access_falls_back_to_ax(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "CHAT_DB", tmp_path / "missing.db")
    field = El("AXTextField", AXValue="")
    win = El("AXWindow", [El("AXStaticText", AXValue="Jordan: you up?"), field], AXTitle="Jordan")
    app = El("AXApplication", [win], AXFocusedUIElement=field, AXFocusedWindow=win)
    ctx = context.capture(FakeAX({"pid": 9, "name": "Messages", "bundle_id": "com.apple.MobileSMS"}, app))
    assert "you up?" in ctx.thread_text and any("Accessibility" in n for n in ctx.notes)


def test_generic_browser_web_area_and_kind():
    field = El("AXTextArea", AXValue="")
    web = El("AXWebArea", [El("AXStaticText", AXValue="Alex Kim: are we still on for the review at 3?"), field])
    win = El("AXWindow", [web], AXTitle="Inbox (3) - maya@lumen.io - Gmail")
    app = El("AXApplication", [win], AXFocusedUIElement=field, AXFocusedWindow=win)
    a = FakeAX({"pid": 3, "name": "Google Chrome", "bundle_id": "com.google.Chrome"}, app)
    ctx = context.capture(a)
    assert ctx.kind == "email" and "review at 3" in ctx.thread_text
    assert ("AXManualAccessibility", True) in a.sets


def test_insert_ax_at_cursor_and_verify():
    a, field = textedit("Hey Sam —\n\n", sel=(11, 0))
    ctx = context.capture(a)
    assert insert.insert("Friday works.", ctx, a) == "ax"
    assert field.attrs["AXValue"] == "Hey Sam —\n\nFriday works."


class FakeClip:
    def __init__(self):
        self.board = [{"public.utf8-plain-text": b"old clipboard"}]
        self.count = 1
        self.pasted_to = None
        self.restored = False

    def snapshot(self):
        return [dict(d) for d in self.board]

    def put(self, text):
        self.board = [{"public.utf8-plain-text": text.encode()}]
        self.count += 1
        return self.count

    def change_count(self):
        return self.count

    def restore(self, saved):
        self.board = saved
        self.count += 1
        self.restored = True

    def post_paste(self, pid):
        self.pasted_to = pid
        return True


def test_insert_falls_back_to_paste_and_restores_clipboard():
    a, field = textedit("x", sel=(1, 0))
    a.broken_set = True
    ctx = context.capture(a)
    clip = FakeClip()
    assert insert.insert("hello", ctx, a, clipboard=clip, wait=True) == "paste"
    assert clip.pasted_to == 42 and clip.restored and clip.board == [{"public.utf8-plain-text": b"old clipboard"}]


def test_insert_paste_first_apps_and_failures():
    a, _ = textedit("x")
    ctx = context.capture(a)
    ctx.bundle_id = "com.tinyspeck.slackmacgap"
    clip = FakeClip()
    assert insert.insert("hi", ctx, a, clipboard=clip, wait=True) == "paste"
    assert not any(n == "AXSelectedText" for n, _ in a.sets)
    assert insert.insert("", ctx, a) == "failed:empty draft"
    a._trusted = False
    assert insert.insert("hi", ctx, a).startswith("failed:Accessibility")
    a._trusted = True

    class NoPaste(FakeClip):
        def post_paste(self, pid):
            return False
    a.settable_ok = False
    ctx.bundle_id = "com.apple.TextEdit"
    assert insert.insert("hi", ctx, a, clipboard=NoPaste()).startswith("failed:")


def test_context_from_dict_server_shape():
    ctx = Context.from_dict({"thread": "hi?", "recipient": "Sam <sam@a.com>", "kind": "weird", "field_text": "Hey"})
    assert ctx.thread_text == "hi?" and ctx.recipient_email == "sam@a.com" and ctx.kind == "other"
    assert ctx.already_typed == "Hey"
    s = ctx.summary()
    assert "thread_text" not in s and s["thread_chars"] == 3


def test_paste_refused_when_target_not_frontmost():
    a, _ = textedit("x")
    a.broken_set = True
    ctx = context.capture(a)
    a.front = {"pid": 99, "name": "Terminal", "bundle_id": "com.apple.Terminal"}   # focus moved elsewhere
    clip = FakeClip()
    m = insert.insert("hello", ctx, a, clipboard=clip, wait=True)
    assert m.startswith("failed:target app is no longer frontmost") and clip.pasted_to is None
    assert clip.board == [{"public.utf8-plain-text": b"old clipboard"}]



def test_messages_bubble_focus_uses_the_reply_box(tmp_path, monkeypatch):
    """Clicking a message bubble focuses its text (CKBalloonTextView): Jarvis must read and write the reply box."""
    monkeypatch.setattr(context, "CHAT_DB", tmp_path / "missing.db")
    bubble = El("AXTextArea", AXValue="Jordan's long message about the trip " * 10, AXIdentifier="CKBalloonTextView",
                AXSelectedText="about the trip", _readonly=True)
    reply = El("AXTextArea", AXValue="", AXDescription="iMessage")
    win = El("AXWindow", [El("AXStaticText", AXValue="Jordan: you coming?"), bubble, reply], AXTitle="Jordan")
    app = El("AXApplication", [win], AXFocusedUIElement=bubble, AXFocusedWindow=win)
    ctx = context.capture(FakeAX({"pid": 9, "name": "Messages", "bundle_id": "com.apple.MobileSMS"}, app))
    assert ctx.element is reply
    assert ctx.already_typed == "" and ctx.selected_text == ""
    assert "you coming?" in ctx.thread_text
