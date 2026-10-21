import json
import os

import pytest

from sentient import connectors, store
from sentient.connectors import mail
from sentient.connectors.mail import MailConnector, mailbox_name, parse_message, read_emlx

from test_connectors_fixtures import NOW, ACCT, add_mail, build_accounts, build_mail, emlx

SINCE = NOW - 180 * 86400


@pytest.fixture
def mailroot(tmp_path):
    build_mail(tmp_path / "Mail")
    return tmp_path / "Mail"


def fetch_all(conn, cursor=None, since=SINCE):
    items = list(conn.fetch(cursor, since))
    return {i.ext_id: i for i in items}, conn.new_cursor


def test_check_ok_and_missing(mailroot, tmp_path):
    assert MailConnector(root=mailroot).check() == (True, "ok")
    ok, why = MailConnector(root=tmp_path / "nope").check()
    assert not ok and "not found" in why
    (tmp_path / "empty").mkdir()
    ok, why = MailConnector(root=tmp_path / "empty").check()
    assert not ok and "Envelope Index" in why


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_check_denied_mentions_full_disk_access(tmp_path):
    locked = tmp_path / "Mail"
    locked.mkdir()
    os.chmod(locked, 0)
    try:
        ok, why = MailConnector(root=locked).check()
    finally:
        os.chmod(locked, 0o755)
    assert not ok and "Full Disk Access" in why


def test_fetch_items_shape(mailroot, tmp_path):
    c = MailConnector(root=mailroot, accounts_db=build_accounts(tmp_path / "Accounts4.sqlite"))
    items, cur = fetch_all(c)
    # trash, deleted and too-old messages are skipped
    assert set(items) == {"m1@acme.com", "m2@stream.tv", "m3@example.com", "m7@client.io", "m1234@example.com"}

    a = items["m1@acme.com"]
    assert a.kind == "email" and a.source == "mail"
    assert a.title == "Lunch on Friday?"
    assert a.author == "Alice Smith <alice@acme.com>"
    assert "free for lunch on Friday" in a.body
    assert a.url == "message://%3Cm1@acme.com%3E"
    assert set(a.participants) == {"alice@acme.com", "me@example.com", "bob@acme.com"}
    assert a.meta["mailbox"] == "INBOX"
    assert a.meta["to"] == ["Me Person <me@example.com>"] and a.meta["cc"] == ["Bob <bob@acme.com>"]
    assert a.meta["message_id"] == "m1@acme.com"
    assert a.meta["account"] == "me@example.com"
    assert a.meta["from_me"] is False
    assert abs(a.ts - (NOW - 2 * 86400)) < 2

    h = items["m2@stream.tv"]           # html-only, partial emlx, attachment
    assert "renews on Nov 1" in h.body and "$15.99 /month" in h.body
    assert "color:red" not in h.body and "x()" not in h.body and "<" not in h.body
    assert h.meta["has_attachments"] is True

    assert items["m3@example.com"].meta["from_me"] is True              # Sent mailbox
    assert items["m3@example.com"].meta["own_text"] == "Sounds great, see you at noon!"
    assert "own_text" not in a.meta
    assert items["m3@example.com"].meta["mailbox"] == "[Gmail]/Sent Mail"
    assert items["m1234@example.com"].meta["from_me"] is True           # my address, All Mail, Data/1/Messages
    assert "send the deck by Thursday" in items["m1234@example.com"].body
    s = items["m7@client.io"]                                            # no .emlx on disk → summary
    assert s.body == "Attached is the contract draft for review." and s.meta.get("body_missing")
    assert json.loads(cur)["rowid"] == 1234


def test_from_me_without_accounts_db_uses_sent_senders(mailroot, tmp_path):
    items, _ = fetch_all(MailConnector(root=mailroot, accounts_db=tmp_path / "missing.sqlite"))
    assert items["m1234@example.com"].meta["from_me"] is True
    assert items["m1@acme.com"].meta["from_me"] is False
    assert items["m1@acme.com"].meta["account"] == ACCT


def test_cursor_resume_and_per_run_cap(mailroot):
    c = MailConnector(root=mailroot, per_run=2)
    seen = {}
    cursor = None
    for _ in range(6):
        items, cursor = fetch_all(c, cursor)
        seen.update(items)
    assert len(seen) == 5
    # nothing new → nothing yielded, cursor stable
    items, cursor2 = fetch_all(c, cursor)
    assert items == {} and json.loads(cursor2)["rowid"] == json.loads(cursor)["rowid"]
    # new mail arrives
    add_mail(mailroot, 2000, "Invoice #77", "Please find the invoice.", NOW - 60, "m2000@new.co")
    items, cursor3 = fetch_all(c, cursor2)
    assert list(items) == ["m2000@new.co"] and items["m2000@new.co"].author == "Dave <dave@new.co>"


def test_lookback_floor_persists_across_capped_runs(mailroot):
    """The first run's lookback stays the floor even while catching up over several runs."""
    c = MailConnector(root=mailroot, per_run=1)
    cursor = None
    titles = []
    for _ in range(10):
        items, cursor = fetch_all(c, cursor, since=SINCE + 30)   # `since` moves forward each run
        titles += [i.title for i in items.values()]
    assert "Ancient history" not in titles and len(titles) == 5


def test_bad_record_is_skipped(mailroot, monkeypatch):
    real = mail.parse_message

    def boom(raw):
        if b"Lunch on Friday" in raw and b"Alice" in raw[:200]:
            raise ValueError("corrupt")
        return real(raw)
    monkeypatch.setattr(mail, "parse_message", boom)
    items, _ = fetch_all(MailConnector(root=mailroot))
    assert "m1@acme.com" in items and items["m1@acme.com"].body == ""   # falls back to the index row
    assert len(items) == 5


def test_emlx_and_mailbox_helpers(tmp_path):
    p = tmp_path / "1.emlx"
    p.write_bytes(emlx("From: a@b.c\nSubject: Hi\nMessage-ID: <x@y>\n\nHello"))
    parsed = parse_message(read_emlx(p))
    assert parsed["message_id"] == "x@y" and parsed["subject"] == "Hi" and parsed["body"] == "Hello"
    assert b"plist" not in read_emlx(p)
    assert mailbox_name("imap://U/%5BGmail%5D/Sent%20Mail") == "[Gmail]/Sent Mail"
    assert mail.SENT_RE.search("Sent Messages") and mail.SENT_RE.search("[Gmail]/Sent Mail")
    assert not mail.SENT_RE.search("Consent forms")
    assert mail.SKIP_RE.search("[Gmail]/Spam") and mail.SKIP_RE.search("Deleted Messages")
    assert mail.own_text("Sounds good!\n\nOn Mon, 1 Jan 2026 at 10:00, Alice <a@b.c> wrote:\n> hi") == "Sounds good!"
    assert mail.own_text("Thanks\n> quoted") == "Thanks"


def test_ingest_end_to_end(mailroot, tmp_path, monkeypatch):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    monkeypatch.setattr(mail, "MAIL_ROOT", mailroot)
    monkeypatch.setattr(mail, "ACCOUNTS_DB", build_accounts(tmp_path / "Accounts4.sqlite"))
    r = connectors.ingest(["mail"])
    assert r["mail"]["status"] == "ok" and r["mail"]["new"] == 5
    st = store.source_state("mail")
    assert st["status"] == "ok" and json.loads(st["cursor"])["rowid"] == 1234
    row = store.one("SELECT * FROM items WHERE ext_id='m3@example.com'")
    assert row["kind"] == "email" and row["meta"]["from_me"] is True
    # second run: nothing new; then new mail
    assert connectors.ingest(["mail"])["mail"]["new"] == 0
    add_mail(mailroot, 2001, "Hello again", "Body", NOW - 10, "m2001@new.co")
    r = connectors.ingest(["mail"])
    assert r["mail"]["new"] == 1 and r["mail"]["updated"] == 0


def test_ingest_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(mail, "MAIL_ROOT", tmp_path / "no-mail")
    r = connectors.ingest(["mail"])
    assert r["mail"]["status"] == "unavailable" and "Mail" in r["mail"]["detail"]
    assert store.source_state("mail")["status"] == "unavailable"
