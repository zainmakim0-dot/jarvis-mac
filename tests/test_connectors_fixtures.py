"""Synthetic stand-ins for the user's real data (never touched by tests): an Envelope
Index + .emlx tree, an Accounts DB, a chat.db with text and attributedBody rows, an
AddressBook DB, a documents folder and a rendered screenshot. Imported by the other
test_connectors_* modules; also sanity-tests the builders themselves."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

APPLE_EPOCH = 978307200
NOW = datetime(2026, 10, 21, 12, 0, 0).timestamp()   # local noon, fixed
ACCT = "3B7EC9C3-DA2A-4B36-84C0-4A06A30CFCC9"
LOCAL = "11111111-2222-3333-4444-555555555555"


# ---------------------------------------------------------------- mail

def emlx(raw: str) -> bytes:
    b = raw.replace("\n", "\r\n").encode()
    plist = (b'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict><key>flags</key>'
             b'<integer>8590195713</integer></dict></plist>\n')
    return str(len(b)).encode() + b"\n" + b + plist


def _msg(mid, frm, to, subject, body, html=False, date="Mon, 19 Oct 2026 09:00:00 +0000", cc=None, attach=False):
    head = f"From: {frm}\nTo: {to}\n" + (f"Cc: {cc}\n" if cc else "") + \
        f"Subject: {subject}\nDate: {date}\nMessage-ID: <{mid}>\nMIME-Version: 1.0\n"
    if attach:
        return head + ('Content-Type: multipart/mixed; boundary="XX"\n\n--XX\nContent-Type: text/plain; charset=utf-8\n\n'
                       f"{body}\n--XX\nContent-Type: application/pdf\nContent-Disposition: attachment; filename=a.pdf\n"
                       "Content-Transfer-Encoding: base64\n\nJVBERi0xLjQK\n--XX--\n")
    if html:
        return head + "Content-Type: text/html; charset=utf-8\n\n" + body + "\n"
    return head + "Content-Type: text/plain; charset=utf-8\n\n" + body + "\n"


def build_mail(root: Path, now: float = NOW) -> dict:
    """root/V10/MailData/Envelope Index + emlx files. Returns facts the tests assert on."""
    v = root / "V10"
    (v / "MailData").mkdir(parents=True)
    db = sqlite3.connect(v / "MailData" / "Envelope Index")
    db.executescript("""
    CREATE TABLE mailboxes (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT, total_count INTEGER);
    CREATE TABLE subjects (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT);
    CREATE TABLE addresses (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT, comment TEXT);
    CREATE TABLE summaries (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, summary TEXT);
    CREATE TABLE message_global_data (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, message_id INTEGER,
        message_id_header TEXT);
    CREATE TABLE messages (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, message_id INTEGER, global_message_id INTEGER,
        sender INTEGER, subject_prefix TEXT, subject INTEGER, summary INTEGER, date_sent INTEGER,
        date_received INTEGER, mailbox INTEGER, flags INTEGER, read INTEGER, deleted INTEGER, size INTEGER);
    CREATE TABLE recipients (ROWID INTEGER PRIMARY KEY, message INTEGER, address INTEGER, type INTEGER,
        position INTEGER);
    CREATE TABLE attachments (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, message INTEGER, attachment_id TEXT,
        name TEXT);
    """)
    boxes = {"INBOX": f"imap://{ACCT}/INBOX", "SENT": f"imap://{ACCT}/%5BGmail%5D/Sent%20Mail",
             "TRASH": f"imap://{ACCT}/%5BGmail%5D/Bin", "ALL": f"imap://{ACCT}/%5BGmail%5D/All%20Mail"}
    box_id = {}
    for k, url in boxes.items():
        box_id[k] = db.execute("INSERT INTO mailboxes(url,total_count) VALUES(?,0)", (url,)).lastrowid
    addr_id = {}

    def addr(a, name=None):
        if a not in addr_id:
            addr_id[a] = db.execute("INSERT INTO addresses(address,comment) VALUES(?,?)", (a, name or "")).lastrowid
        return addr_id[a]

    def disk(box_url_path: str, rowid: int, raw: str, partial=False):
        mbox = v / ACCT
        for part in box_url_path.split("/"):
            mbox = mbox / f"{part}.mbox"
        sub = "/".join(reversed(str(rowid // 1000))) if rowid >= 1000 else ""
        d = mbox / "8286FDB7-81C3-49AE-9B04-68AD5ECF441A" / "Data" / sub / "Messages" if sub else \
            mbox / "8286FDB7-81C3-49AE-9B04-68AD5ECF441A" / "Data" / "Messages"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{rowid}{'.partial' if partial else ''}.emlx").write_bytes(emlx(raw))

    def add(rowid, box, sender, sender_name, subject, date, to, raw=None, box_path="INBOX", deleted=0,
            summary=None, mid=None, partial=False, attach=False, cc=()):
        sid = db.execute("INSERT INTO subjects(subject) VALUES(?)", (subject,)).lastrowid
        gid = db.execute("INSERT INTO message_global_data(message_id, message_id_header) VALUES(?,?)",
                         (rowid * 7, f"<{mid}>" if mid else None)).lastrowid
        sm = db.execute("INSERT INTO summaries(summary) VALUES(?)", (summary,)).lastrowid if summary else None
        db.execute("INSERT INTO messages(ROWID, message_id, global_message_id, sender, subject_prefix, subject, summary,"
                   " date_sent, date_received, mailbox, deleted) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (rowid, rowid * 7, gid, addr(sender, sender_name), "", sid, sm, int(date), int(date),
                    box_id[box], deleted))
        for pos, (a, n) in enumerate(to):
            db.execute("INSERT INTO recipients(message,address,type,position) VALUES(?,?,0,?)", (rowid, addr(a, n), pos))
        for pos, (a, n) in enumerate(cc):
            db.execute("INSERT INTO recipients(message,address,type,position) VALUES(?,?,1,?)", (rowid, addr(a, n), pos))
        if attach:
            db.execute("INSERT INTO attachments(message,attachment_id,name) VALUES(?,?,?)", (rowid, "2", "a.pdf"))
        if raw is not None:
            disk(box_path, rowid, raw, partial)

    day = 86400
    # 1: plain inbound email
    add(1, "INBOX", "alice@acme.com", "Alice Smith", "Lunch on Friday?", now - 2 * day,
        [("me@example.com", "Me Person")],
        _msg("m1@acme.com", "Alice Smith <alice@acme.com>", "me@example.com", "Lunch on Friday?",
             "Hi! Are you free for lunch on Friday?\n\nAlice"), mid="m1@acme.com", cc=[("bob@acme.com", "Bob")])
    # 2: HTML only, with attachment, partial emlx
    add(2, "INBOX", "billing@stream.tv", "StreamTV", "Your plan renews soon", now - 1 * day,
        [("me@example.com", None)],
        _msg("m2@stream.tv", "StreamTV <billing@stream.tv>", "me@example.com", "Your plan renews soon",
             "<html><head><style>p{color:red}</style></head><body><p>Your plan renews on "
             "<b>Nov 1</b>.</p><p>Total: $15.99&nbsp;/month</p><script>x()</script></body></html>", html=True),
        mid="m2@stream.tv", partial=True, attach=True)
    # 3: sent by me (Sent mailbox)
    add(3, "SENT", "me@example.com", "Me Person", "Re: Lunch on Friday?", now - 1.5 * day,
        [("alice@acme.com", "Alice Smith")],
        _msg("m3@example.com", "Me Person <me@example.com>", "alice@acme.com", "Re: Lunch on Friday?",
             "Sounds great, see you at noon!"), box_path="[Gmail]/Sent Mail", mid="m3@example.com")
    # 4: in the trash → skipped
    add(4, "TRASH", "spam@junk.biz", None, "WIN NOW", now - day, [("me@example.com", None)],
        _msg("m4@junk.biz", "spam@junk.biz", "me@example.com", "WIN NOW", "click"), box_path="[Gmail]/Bin",
        mid="m4@junk.biz")
    # 5: deleted flag → skipped
    add(5, "INBOX", "old@acme.com", None, "Deleted one", now - day, [("me@example.com", None)], None,
        mid="m5@acme.com", deleted=1)
    # 6: older than the lookback → skipped on first run
    add(6, "INBOX", "ancient@acme.com", None, "Ancient history", now - 400 * day, [("me@example.com", None)], None,
        mid="m6@acme.com")
    # 7: body not downloaded (no emlx) → summary used
    add(7, "INBOX", "carol@client.io", "Carol", "Contract draft", now - 3 * day, [("me@example.com", None)], None,
        summary="Attached is the contract draft for review.", mid="m7@client.io")
    # 1234: in All Mail, sent from my address (not a Sent mailbox) → from_me via address; nested Data/1/
    add(1234, "ALL", "me@example.com", "Me Person", "Notes for the offsite", now - 0.5 * day,
        [("team@acme.com", None)],
        _msg("m1234@example.com", "Me Person <me@example.com>", "team@acme.com", "Notes for the offsite",
             "Agenda attached. I'll send the deck by Thursday."), box_path="[Gmail]/All Mail",
        mid="m1234@example.com")
    db.commit()
    db.close()
    return {"vdir": v, "add": None}


def add_mail(root: Path, rowid: int, subject: str, body: str, date: float, mid: str) -> None:
    """Append one more inbound message (simulates new mail arriving)."""
    v = root / "V10"
    db = sqlite3.connect(v / "MailData" / "Envelope Index")
    sid = db.execute("INSERT INTO subjects(subject) VALUES(?)", (subject,)).lastrowid
    gid = db.execute("INSERT INTO message_global_data(message_id, message_id_header) VALUES(?,?)",
                     (rowid, f"<{mid}>")).lastrowid
    a = db.execute("INSERT INTO addresses(address,comment) VALUES(?,?)", ("dave@new.co", "Dave")).lastrowid
    db.execute("INSERT INTO messages(ROWID, global_message_id, sender, subject, date_received, mailbox, deleted)"
               " VALUES(?,?,?,?,?,1,0)", (rowid, gid, a, sid, int(date)))
    db.commit()
    db.close()
    d = v / ACCT / "INBOX.mbox" / "8286FDB7-81C3-49AE-9B04-68AD5ECF441A" / "Data" / "Messages"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{rowid}.emlx").write_bytes(emlx(_msg(mid, "Dave <dave@new.co>", "me@example.com", subject, body)))


def build_accounts(path: Path) -> Path:
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE ZACCOUNTTYPE (Z_PK INTEGER PRIMARY KEY, ZIDENTIFIER TEXT);
    CREATE TABLE ZACCOUNT (Z_PK INTEGER PRIMARY KEY, ZIDENTIFIER TEXT, ZUSERNAME TEXT, ZPARENTACCOUNT INTEGER,
        ZACCOUNTTYPE INTEGER);
    INSERT INTO ZACCOUNTTYPE VALUES (1, 'com.apple.account.IMAP'), (2, 'com.apple.account.CalDAV'),
        (3, 'com.apple.account.Google');
    """)
    db.execute("INSERT INTO ZACCOUNT VALUES (1, 'GOOGLE-PARENT', 'me@example.com', NULL, 3)")
    db.execute("INSERT INTO ZACCOUNT VALUES (2, ?, NULL, 1, 1)", (ACCT,))
    db.execute("INSERT INTO ZACCOUNT VALUES (3, 'CAL', 'someone@else.com', NULL, 2)")
    db.commit()
    db.close()
    return path


# ---------------------------------------------------------------- messages

def typedstream(text: str) -> bytes:
    """A realistic NSAttributedString typedstream blob, as Messages stores in attributedBody."""
    data = text.encode("utf-8")
    n = len(data)
    if n < 0x80:
        ln = bytes([n])
    elif n < 0x10000:
        ln = b"\x81" + n.to_bytes(2, "little")
    else:
        ln = b"\x82" + n.to_bytes(4, "little")
    return (b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject"
            b"\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + ln + data +
            b"\x86\x84\x02iI\x01" + bytes([min(n, 0x7f)]) + b"\x92\x84\x84\x84\x0cNSDictionary\x00\x94\x84\x01i\x01"
            b"\x92\x84\x96\x96\x1d__kIMMessagePartAttributeName\x86\x92\x84\x84\x84\x08NSNumber\x00\x84\x84\x07NSValue"
            b"\x00\x94\x84\x01*\x84\x99\x99\x00\x86\x86\x86")


def apple_ns(ts: float) -> int:
    return int((ts - APPLE_EPOCH) * 1e9)


def build_chat_db(path: Path, now: float = NOW) -> None:
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE handle (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT, country TEXT, service TEXT,
        uncanonicalized_id TEXT, person_centric_id TEXT);
    CREATE TABLE chat (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT, style INTEGER, chat_identifier TEXT,
        service_name TEXT, display_name TEXT);
    CREATE TABLE message (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT, text TEXT, handle_id INTEGER,
        attributedBody BLOB, service TEXT, date INTEGER, is_from_me INTEGER, item_type INTEGER DEFAULT 0,
        associated_message_type INTEGER DEFAULT 0, cache_has_attachments INTEGER DEFAULT 0,
        is_system_message INTEGER DEFAULT 0);
    CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER, message_date INTEGER);
    CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER);
    INSERT INTO handle(id, service) VALUES ('+14155550123', 'iMessage'), ('bob@icloud.com', 'iMessage'),
        ('+442071234567', 'SMS');
    INSERT INTO chat(guid, style, chat_identifier, service_name, display_name) VALUES
        ('iMessage;-;+14155550123', 45, '+14155550123', 'iMessage', NULL),
        ('iMessage;+;chat123456', 43, 'chat123456', 'iMessage', 'Weekend crew'),
        ('SMS;-;+442071234567', 45, '+442071234567', 'SMS', NULL);
    INSERT INTO chat_handle_join VALUES (1, 1), (2, 1), (2, 2), (3, 3);
    """)
    yesterday = datetime.fromtimestamp(now).replace(hour=9, minute=0) - timedelta(days=1)
    today = datetime.fromtimestamp(now).replace(hour=9, minute=0)
    long_text = "This is a long message that goes on and on " * 8   # > 127 bytes → 0x81 length form
    rows = [
        # (chat, handle, text, attributedBody, from_me, when, assoc, item_type)
        (1, 1, "Are we still on for dinner tonight?", None, 0, yesterday, 0, 0),
        (1, 0, None, typedstream("Yes! 7pm at Nopa 🍝"), 1, yesterday + timedelta(minutes=3), 0, 0),
        (1, 1, None, typedstream("Loved “Yes! 7pm at Nopa 🍝”"), 0, yesterday + timedelta(minutes=4), 2000, 0),
        (1, 1, None, typedstream(long_text), 0, today, 0, 0),
        (2, 2, "Who's driving Saturday?", None, 0, today + timedelta(hours=1), 0, 0),
        (2, 0, "I can drive", None, 1, today + timedelta(hours=1, minutes=2), 0, 0),
        (2, 1, None, None, 0, today + timedelta(hours=1, minutes=3), 0, 1),   # system: renamed group
        (3, 3, "Your code is 123456", None, 0, today - timedelta(days=400), 0, 0),  # older than lookback
    ]
    for i, (chat, h, text, ab, me, when, assoc, it) in enumerate(rows, 1):
        d = apple_ns(when.timestamp())
        db.execute("INSERT INTO message(guid,text,handle_id,attributedBody,service,date,is_from_me,"
                   "associated_message_type,item_type) VALUES(?,?,?,?,?,?,?,?,?)",
                   (f"G{i}", text, h, ab, "iMessage", d, me, assoc, it))
        db.execute("INSERT INTO chat_message_join VALUES(?,?,?)", (chat, i, d))
    db.commit()
    db.close()


def add_chat_message(path: Path, chat: int, handle: int, text: str, when: float, from_me: int = 0) -> None:
    db = sqlite3.connect(path)
    d = apple_ns(when)
    cur = db.execute("INSERT INTO message(guid,text,handle_id,date,is_from_me) VALUES(?,?,?,?,?)",
                     (f"N{time.time_ns()}", text, handle, d, from_me))
    db.execute("INSERT INTO chat_message_join VALUES(?,?,?)", (chat, cur.lastrowid, d))
    db.commit()
    db.close()


def build_addressbook(ab_dir: Path) -> None:
    src = ab_dir / "Sources" / "56D13D38-B759-4028-A844-8DAC04EF60BB"
    src.mkdir(parents=True)
    db = sqlite3.connect(src / "AddressBook-v22.abcddb")
    db.executescript("""
    CREATE TABLE ZABCDRECORD (Z_PK INTEGER PRIMARY KEY, ZFIRSTNAME TEXT, ZLASTNAME TEXT, ZNICKNAME TEXT,
        ZORGANIZATION TEXT);
    CREATE TABLE ZABCDPHONENUMBER (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZFULLNUMBER TEXT);
    CREATE TABLE ZABCDEMAILADDRESS (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZADDRESS TEXT);
    INSERT INTO ZABCDRECORD VALUES (1, 'Jamie', 'Rivera', NULL, NULL), (2, 'Bob', NULL, NULL, NULL);
    INSERT INTO ZABCDPHONENUMBER VALUES (1, 1, '(415) 555-0123');
    INSERT INTO ZABCDEMAILADDRESS VALUES (1, 2, 'Bob@iCloud.com');
    """)
    db.commit()
    db.close()


# ---------------------------------------------------------------- files

def minimal_pdf(text: str) -> bytes:
    """A valid one-page PDF with `text` drawn in Helvetica (offsets computed properly)."""
    stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def build_files(root: Path) -> Path:
    docs = root / "Documents"
    (docs / "trip").mkdir(parents=True)
    (docs / "node_modules" / "pkg").mkdir(parents=True)
    (docs / ".hidden").mkdir()
    (docs / "Photos.photoslibrary").mkdir()
    (docs / "plan.txt").write_text("Q4 plan: ship the beta by November.\n")
    (docs / "notes.md").write_text("# Ideas\n\n- overnight indexing\n")
    (docs / "trip" / "itinerary.html").write_text(
        "<html><head><title>x</title><style>.a{}</style></head><body><h1>Lisbon</h1><p>Hotel&nbsp;Avenida, "
        "check-in Nov 3</p></body></html>")
    (docs / "trip" / "receipt.pdf").write_bytes(minimal_pdf("Receipt total 42.50 EUR"))
    (docs / "legacy.txt").write_bytes(b"Caf\xe9 au lait \x96 menu")  # cp1252 bytes
    (docs / "letter.rtf").write_text(r"{\rtf1\ansi{\fonttbl\f0\fswiss Helvetica;}\f0\pard Dear team,\par "
                                     r"Thanks for the help.\par}")
    (docs / "data.csv").write_text("name,amount\ncoffee,4.50\n")
    (docs / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n")            # not an allowed extension
    (docs / "node_modules" / "pkg" / "readme.txt").write_text("ignore me")
    (docs / ".hidden" / "secret.txt").write_text("ignore me")
    (docs / "Photos.photoslibrary" / "x.txt").write_text("ignore me")
    (docs / "big.txt").write_text("x" * 20_000)                          # over the test size cap
    return docs


def render_text_png(path: Path, lines: list[str], width=1200, height=360) -> bool:
    """Draw black text on white with AppKit and save a PNG. False if AppKit isn't available."""
    try:
        from AppKit import (NSBitmapImageRep, NSColor, NSDeviceRGBColorSpace, NSFont, NSFontAttributeName,
                            NSForegroundColorAttributeName, NSGraphicsContext, NSMakeRect, NSPNGFileType,
                            NSRectFill, NSString)
    except Exception:  # noqa: BLE001
        return False
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(  # noqa: E501
        None, width, height, 8, 4, True, False, NSDeviceRGBColorSpace, 0, 0)
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    NSColor.whiteColor().set()
    NSRectFill(NSMakeRect(0, 0, width, height))
    attrs = {NSFontAttributeName: NSFont.systemFontOfSize_(44), NSForegroundColorAttributeName: NSColor.blackColor()}
    y = height - 90
    for ln in lines:
        NSString.stringWithString_(ln).drawAtPoint_withAttributes_((40, y), attrs)
        y -= 90
    NSGraphicsContext.restoreGraphicsState()
    data = rep.representationUsingType_properties_(NSPNGFileType, {})
    return bool(data.writeToFile_atomically_(str(path), True))


# ---------------------------------------------------------------- builder sanity

def test_builders(tmp_path):
    build_mail(tmp_path / "Mail")
    assert (tmp_path / "Mail/V10/MailData/Envelope Index").exists()
    build_chat_db(tmp_path / "chat.db")
    build_addressbook(tmp_path / "AB")
    assert minimal_pdf("hi").startswith(b"%PDF")
