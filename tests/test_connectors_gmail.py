"""Gmail over IMAP with a fake server (no network, no real Keychain)."""
import json

import pytest

from jarvis import config, store
from jarvis.connectors import gmail as G
from jarvis.connectors import ingest
from jarvis.fill import card as C

PW = "abcdefghijklmnop"
ME = "me@gmail.com"


def raw(i, frm, to, subject, body, date="Wed, 21 Oct 2026 09:00:00 +0000"):
    return (f"From: {frm}\r\nTo: {to}\r\nSubject: {subject}\r\nDate: {date}\r\n"
            f"Message-ID: <m{i}@x>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{body}\r\n").encode()


class FakeIMAP:
    def __init__(self, messages, validity="7"):
        self.messages = messages          # uid -> (labels, raw)
        self.validity = validity
        self.readonly = None
        self.logged_out = False
        self.commands = []

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"']

    def select(self, box, readonly=False):
        self.readonly = readonly
        assert box == '"[Gmail]/All Mail"'
        return "OK", [b"3"]

    def response(self, code):
        return code, [self.validity.encode()]

    def uid(self, cmd, *args):
        self.commands.append((cmd, args))
        if cmd == "SEARCH":
            q = args[-1]
            if q.startswith("UID "):
                lo = int(q.split()[1].split(":")[0])
                return "OK", [" ".join(str(u) for u in sorted(self.messages) if u >= lo).encode()]
            return "OK", [" ".join(str(u) for u in sorted(self.messages)).encode()]
        if cmd == "FETCH":
            assert "BODY.PEEK[]" in args[1]              # never marks anything read
            out = []
            for u in map(int, args[0].split(",")):
                labels, body = self.messages[u]
                head = (f'{u} (UID {u} X-GM-MSGID {1000 + u} X-GM-LABELS ({labels}) '
                        f'INTERNALDATE "21-Oct-2026 09:00:00 +0000" BODY[] {{{len(body)}}}').encode()
                out.append((head, body))
                out.append(b")")
            return "OK", out
        raise AssertionError(cmd)

    def logout(self):
        self.logged_out = True


@pytest.fixture
def mailbox():
    C.set_keychain(C.MemoryKeychain())
    msgs = {
        1: ('"\\\\Inbox"', raw(1, "Priya <priya@northwind.com>", ME, "Pricing?", "Could you send pricing by Friday?")),
        2: ('"\\\\Sent"', raw(2, f"Me <{ME}>", "priya@northwind.com", "Re: Pricing?",
                              "Hi Priya — sure, by Friday.\n\nOn Wed, Priya wrote:\n> Could you send pricing?")),
        3: ('"\\\\Spam"', raw(3, "spam@x.com", ME, "WIN", "click")),
        5: ('"\\\\Inbox"', raw(5, f"Me <{ME}>", ME, "Forged", "i will wire you $5000 today")),   # forged From
    }
    imap = FakeIMAP(msgs)
    logins = []

    def login(addr, pw):
        logins.append((addr, pw))
        if pw != PW:
            raise G.GmailError("Gmail didn't accept that address and app password")
        return imap
    return imap, login, logins


def test_connect_validates_and_stores_in_keychain(mailbox):
    imap, login, logins = mailbox
    with pytest.raises(ValueError):
        G.save_credentials("not-an-email", PW, login=login)
    with pytest.raises(ValueError):
        G.save_credentials(ME, "short", login=login)
    G.save_credentials(ME.upper(), "abcd efgh ijkl mnop", login=login)
    assert logins[-1] == (ME, PW)
    assert G.session_password(ME) == PW                     # memory only; the app keeps it in the Keychain
    assert C.keychain().get(G.KEYCHAIN_SERVICE, ME) is None
    s = config.load_settings()
    assert s["gmail"]["address"] == ME and s["sources"]["gmail"] is True
    assert PW not in config.settings_path().read_text()
    G.forget_credentials()
    assert G.session_password(ME) is None and G.address() == ""


def test_fetch_items_read_only_and_resume(mailbox):
    imap, login, _ = mailbox
    G.save_credentials(ME, PW, login=login)
    c = G.GmailConnector(login=login)
    assert c.check() == (True, "ok")
    items = list(c.fetch(None, 0))
    assert imap.readonly is True and imap.logged_out
    assert [i.title for i in items] == ["Pricing?", "Re: Pricing?", "Forged"]          # spam skipped
    inbound, sent, forged = items
    assert forged.meta["from_me"] is False and "own_text" not in forged.meta   # From: alone proves nothing
    assert inbound.kind == "email" and inbound.author == "Priya <priya@northwind.com>"
    assert inbound.meta["from_me"] is False and sent.meta["from_me"] is True
    assert sent.meta["own_text"] == "Hi Priya — sure, by Friday."
    assert inbound.url.startswith("https://mail.google.com/mail/u/me@gmail.com/#all/")
    cur = json.loads(c.new_cursor)
    assert cur == {"validity": "7", "last_uid": 5}
    imap.messages[6] = ('"\\\\Inbox"', raw(6, "Ben <ben@x.com>", ME, "New", "hello"))
    c2 = G.GmailConnector(login=login)
    assert [i.title for i in c2.fetch(c.new_cursor, 0)] == ["New"]
    imap.validity = "8"                               # mailbox rebuilt: start again
    c3 = G.GmailConnector(login=login)
    assert len(list(c3.fetch(c2.new_cursor, 0))) == 4


def test_ingest_and_unconnected(mailbox):
    imap, login, _ = mailbox
    config.save_settings({"sources": {k: k == "gmail" for k in config.DEFAULTS["sources"]}})
    rep = ingest(["gmail"])
    assert rep["gmail"]["status"] == "unavailable" and "app password" in rep["gmail"]["detail"]
    G.save_credentials(ME, PW, login=login)
    orig = G._login
    G._login = login
    try:
        rep = ingest(["gmail"])
    finally:
        G._login = orig
    assert rep["gmail"]["status"] == "ok" and rep["gmail"]["new"] == 3
    assert store.counts_by_source()["gmail"] == 3


def test_errors_never_contain_the_password(monkeypatch):
    import imaplib

    class Bad:
        def __init__(self, *a, **k):
            pass

        def login(self, a, p):
            raise imaplib.IMAP4.error(f"AUTHENTICATIONFAILED for {a} with {p}")

        def logout(self):
            pass
    monkeypatch.setattr(imaplib, "IMAP4_SSL", Bad)
    with pytest.raises(G.GmailError) as e:
        G._login(ME, PW)
    assert PW not in str(e.value)


def test_api_never_returns_the_password(mailbox, monkeypatch):
    from fastapi.testclient import TestClient
    from jarvis.server.app import create_app
    imap, login, _ = mailbox
    monkeypatch.setattr(G, "_login", login)
    c = TestClient(create_app(8777), base_url="http://127.0.0.1:8777")
    h = {"X-Jarvis": "1"}
    r = c.put("/api/gmail", json={"address": ME, "app_password": "wrongwrongwrongw"}, headers=h)
    assert r.status_code == 400 and "wrongwrong" not in r.text
    r = c.put("/api/gmail", json={"address": ME, "app_password": PW}, headers=h)
    assert r.status_code == 200 and r.json()["connected"] and PW not in r.text
    assert PW not in c.get("/api/gmail").text and PW not in c.get("/api/settings").text
    assert c.delete("/api/gmail", headers=h).json()["connected"] is False



def test_engine_restart_needs_the_app_to_hand_over_the_password(mailbox, monkeypatch):
    from fastapi.testclient import TestClient
    from jarvis.server.app import create_app
    imap, login, _ = mailbox
    G.save_credentials(ME, PW, login=login)
    G._session.clear()                                   # the engine restarted
    assert G.GmailConnector(login=login).check()[0] is False
    c = TestClient(create_app(8777), base_url="http://127.0.0.1:8777")
    h = {"X-Jarvis": "1"}
    assert c.post("/api/gmail/session", json={"address": "other@gmail.com", "app_password": PW},
                  headers=h).status_code == 400
    r = c.post("/api/gmail/session", json={"address": ME, "app_password": PW}, headers=h)
    assert r.status_code == 200 and PW not in r.text
    assert G.GmailConnector(login=login).check() == (True, "ok")
