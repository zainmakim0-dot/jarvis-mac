"""Messages (iMessage / SMS / RCS) from ~/Library/Messages/chat.db, read-only.

One Item per chat per local day, so a thread reads naturally:
    ext_id  = "<chat guid>:<YYYY-MM-DD>"
    body    = "Name: text" lines; the user's own lines are always "Me: text"
Needs Full Disk Access.
"""
from __future__ import annotations

import glob
import json
import re
import sqlite3
from pathlib import Path
from typing import Iterator

from .. import store
from . import Connector
from ._util import (SqliteDenied, apple_to_unix, cleanup, fda_reason, local_day, local_day_bounds,
                    open_sqlite_ro, table_columns, unix_to_apple)

CHAT_DB = Path("~/Library/Messages/chat.db").expanduser()
ADDRESSBOOK_DIR = Path("~/Library/Application Support/AddressBook").expanduser()

PER_RUN = 20000          # new message rows scanned per run (each touched chat-day is rebuilt)
MAX_LINES = 2000         # per chat-day item


# ---------------------------------------------------------------- attributedBody

def decode_attributed_body(blob: bytes | None) -> str | None:
    """Pull the plain string out of a typedstream-archived NSAttributedString.

    Layout after the class chain: b"NSString" <class version + refs> b"\\x84\\x01+" <length> <utf-8 bytes>
    where <length> is one byte (< 0x80), or 0x81 + uint16 LE, or 0x82 + uint32 LE."""
    if not blob:
        return None
    b = bytes(blob)
    for marker in (b"NSString", b"NSMutableString"):
        i = b.find(marker)
        if i < 0:
            continue
        j = i + len(marker)
        plus = b.find(b"+", j, j + 16)
        if plus < 0:
            continue
        p = plus + 1
        if p >= len(b):
            return None
        lead = b[p]
        if lead == 0x81:
            n, start = int.from_bytes(b[p + 1:p + 3], "little"), p + 3
        elif lead == 0x82:
            n, start = int.from_bytes(b[p + 1:p + 5], "little"), p + 5
        elif lead == 0x83:  # not seen in practice; 64-bit form
            n, start = int.from_bytes(b[p + 1:p + 9], "little"), p + 9
        else:
            n, start = lead, p + 1
        if n <= 0 or start + n > len(b):
            # truncated or unexpected: take what's there up to the end-of-object marker
            end = b.find(b"\x86\x84", start)
            raw = b[start:end if end > 0 else len(b)]
        else:
            raw = b[start:start + n]
        text = raw.decode("utf-8", "replace")
        return text
    return None


# ---------------------------------------------------------------- contacts

def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


class Contacts:
    """handle (phone/email) → display name, from the AddressBook sqlite DBs (read-only)."""

    def __init__(self, ab_dir: Path | None) -> None:
        self.by_email: dict[str, str] = {}
        self.by_phone: dict[str, str] = {}
        if ab_dir is None:
            return
        paths = glob.glob(str(ab_dir / "AddressBook-v22.abcddb")) + \
            glob.glob(str(ab_dir / "Sources" / "*" / "AddressBook-v22.abcddb")) + \
            glob.glob(str(ab_dir / "**" / "*.abcddb"), recursive=True)
        for p in dict.fromkeys(paths):
            self._load(Path(p))

    def _load(self, path: Path) -> None:
        try:
            conn, tmp = open_sqlite_ro(path)
        except Exception:  # noqa: BLE001
            return
        try:
            names: dict[int, str] = {}
            for r in conn.execute("SELECT Z_PK pk, ZFIRSTNAME f, ZLASTNAME l, ZNICKNAME nick, ZORGANIZATION org "
                                  "FROM ZABCDRECORD"):
                full = " ".join(x for x in (r["f"], r["l"]) if x) or r["nick"] or r["org"]
                if full:
                    names[r["pk"]] = str(full).strip()
            for r in conn.execute("SELECT ZOWNER o, ZFULLNUMBER n FROM ZABCDPHONENUMBER"):
                d = _digits(r["n"] or "")
                if d and r["o"] in names:
                    self.by_phone.setdefault(d[-10:], names[r["o"]])
            for r in conn.execute("SELECT ZOWNER o, ZADDRESS a FROM ZABCDEMAILADDRESS"):
                if r["a"] and r["o"] in names:
                    self.by_email.setdefault(str(r["a"]).strip().lower(), names[r["o"]])
        except sqlite3.Error:
            pass
        finally:
            conn.close()
            cleanup(tmp)

    def name(self, handle: str | None) -> str | None:
        if not handle:
            return None
        h = handle.strip()
        if "@" in h:
            return self.by_email.get(h.lower())
        d = _digits(h)
        return self.by_phone.get(d[-10:]) if len(d) >= 7 else None


def _ab_paths(ab_dir: Path) -> list[str]:
    paths = glob.glob(str(ab_dir / "AddressBook-v22.abcddb")) + \
        glob.glob(str(ab_dir / "Sources" / "*" / "AddressBook-v22.abcddb")) + \
        glob.glob(str(ab_dir / "**" / "*.abcddb"), recursive=True)
    return list(dict.fromkeys(paths))


def _apple_date(v) -> str | None:
    """Core Data timestamp (seconds since 2001-01-01 UTC) → YYYY-MM-DD (birthdays are stored at noon GMT)."""
    try:
        from datetime import datetime, timedelta, timezone
        d = datetime(2001, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=float(v))
        return d.date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def me_card(ab_dir: Path | str | None = None) -> dict | None:
    """The macOS Contacts "My Card", read-only: {first_name, last_name, name, nickname, organization,
    job_title, phones: [..], emails: [..], address: {street, city, state, zip, country}, birthday}.
    The card is the record a container points at (container.ZME) or that says it is "me"
    (ZCONTAINERWHERECONTACTISME). None if there is no card or the DBs can't be read."""
    ab = Path(ab_dir) if ab_dir else ADDRESSBOOK_DIR
    for p in _ab_paths(ab):
        try:
            conn, tmp = open_sqlite_ro(Path(p))
        except Exception:  # noqa: BLE001
            continue
        try:
            cols = table_columns(conn, "ZABCDRECORD")
            pks: list[int] = []
            if "ZCONTAINERWHERECONTACTISME" in cols:
                pks += [r[0] for r in conn.execute(
                    "SELECT Z_PK FROM ZABCDRECORD WHERE ZCONTAINERWHERECONTACTISME IS NOT NULL")]
            if "ZME" in cols:
                pks += [r[0] for r in conn.execute("SELECT ZME FROM ZABCDRECORD WHERE ZME IS NOT NULL")]
            for pk in dict.fromkeys(pks):
                card = _card(conn, cols, int(pk))
                if card and (card.get("first_name") or card.get("last_name")):
                    return card
        except sqlite3.Error:
            continue
        finally:
            conn.close()
            cleanup(tmp)
    return None


def _card(conn, cols: set, pk: int) -> dict | None:
    want = [c for c in ("ZFIRSTNAME", "ZLASTNAME", "ZMIDDLENAME", "ZNICKNAME", "ZORGANIZATION", "ZJOBTITLE",
                        "ZBIRTHDAY") if c in cols]
    if not want:
        return None
    r = conn.execute(f"SELECT {', '.join(want)} FROM ZABCDRECORD WHERE Z_PK=?", (pk,)).fetchone()
    if r is None:
        return None
    g = {c: (r[c] if c in r.keys() else None) for c in want}

    def clean(v):
        return str(v).strip() if v not in (None, "") and str(v).strip() else None
    out: dict = {"first_name": clean(g.get("ZFIRSTNAME")), "last_name": clean(g.get("ZLASTNAME")),
                 "nickname": clean(g.get("ZNICKNAME")), "organization": clean(g.get("ZORGANIZATION")),
                 "job_title": clean(g.get("ZJOBTITLE"))}
    full = " ".join(x for x in (out["first_name"], clean(g.get("ZMIDDLENAME")), out["last_name"]) if x)
    out["name"] = full or None
    if g.get("ZBIRTHDAY") is not None:
        out["birthday"] = _apple_date(g["ZBIRTHDAY"])

    def multi(sql: str) -> list:
        try:
            return [x for x in conn.execute(sql, (pk,)).fetchall()]
        except sqlite3.Error:
            return []
    order = "ORDER BY ZISPRIMARY DESC, ZORDERINGINDEX" if "ZISPRIMARY" in table_columns(conn, "ZABCDPHONENUMBER") else ""
    out["phones"] = [str(x["ZFULLNUMBER"]).strip() for x in multi(
        f"SELECT ZFULLNUMBER FROM ZABCDPHONENUMBER WHERE ZOWNER=? {order}") if x["ZFULLNUMBER"]]
    order = "ORDER BY ZISPRIMARY DESC, ZORDERINGINDEX" if "ZISPRIMARY" in table_columns(conn, "ZABCDEMAILADDRESS") else ""
    out["emails"] = [str(x["ZADDRESS"]).strip().lower() for x in multi(
        f"SELECT ZADDRESS FROM ZABCDEMAILADDRESS WHERE ZOWNER=? {order}") if x["ZADDRESS"]]
    pcols = table_columns(conn, "ZABCDPOSTALADDRESS")
    if {"ZSTREET", "ZCITY"} <= pcols:
        sel = ", ".join(c for c in ("ZSTREET", "ZCITY", "ZSTATE", "ZZIPCODE", "ZCOUNTRYNAME") if c in pcols)
        rows = multi(f"SELECT {sel} FROM ZABCDPOSTALADDRESS WHERE ZOWNER=?")
        if rows:
            a = rows[0]
            k = a.keys()
            out["address"] = {"street": clean(a["ZSTREET"]), "city": clean(a["ZCITY"]),
                              "state": clean(a["ZSTATE"]) if "ZSTATE" in k else None,
                              "zip": clean(a["ZZIPCODE"]) if "ZZIPCODE" in k else None,
                              "country": clean(a["ZCOUNTRYNAME"]) if "ZCOUNTRYNAME" in k else None}
    return out


# ---------------------------------------------------------------- connector

class MessagesConnector(Connector):
    name = "messages"

    def __init__(self, db_path: Path | str | None = None, addressbook_dir: Path | str | None = None,
                 per_run: int | None = None) -> None:
        super().__init__()
        self.db_path = Path(db_path) if db_path else CHAT_DB
        self.addressbook_dir = Path(addressbook_dir) if addressbook_dir else ADDRESSBOOK_DIR
        self.per_run = per_run or PER_RUN

    def check(self) -> tuple[bool, str]:
        try:
            conn, tmp = open_sqlite_ro(self.db_path)
        except SqliteDenied:
            return False, fda_reason("Messages")
        except FileNotFoundError:
            return False, "Messages has no history on this Mac (~/Library/Messages/chat.db not found)"
        except Exception as e:  # noqa: BLE001
            return False, f"Can't open Messages' database: {e}"
        try:
            conn.execute("SELECT 1 FROM message LIMIT 1").fetchall()
            conn.execute("SELECT 1 FROM chat_message_join LIMIT 1").fetchall()
        except sqlite3.Error as e:
            if "authorization denied" in str(e).lower():
                return False, fda_reason("Messages")
            return False, f"Messages' database has an unexpected layout: {e}"
        finally:
            conn.close()
            cleanup(tmp)
        return True, "ok"

    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        try:
            state = json.loads(cursor) if cursor else {}
        except (json.JSONDecodeError, TypeError):
            state = {}
        last = int(state.get("rowid") or 0)
        floor = float(state.get("floor") if state.get("floor") is not None else since)
        conn, tmp = open_sqlite_ro(self.db_path)
        try:
            yield from self._fetch(conn, last, floor)
        finally:
            conn.close()
            cleanup(tmp)

    def _fetch(self, conn: sqlite3.Connection, last: int, floor: float) -> Iterator[store.Item]:
        mx = conn.execute("SELECT MAX(date) FROM message").fetchone()[0] or 0
        nanos = abs(float(mx)) > 1e11
        floor_apple = unix_to_apple(floor, nanos)
        top = int(conn.execute("SELECT MAX(ROWID) FROM message").fetchone()[0] or last)

        # 1. which chat-days have new messages (stream; only keep the small set of keys)
        days: dict[tuple[int, str], None] = {}
        max_rowid = last
        n = 0
        for r in conn.execute("SELECT m.ROWID rowid, m.date date, j.chat_id chat FROM message m "
                              "JOIN chat_message_join j ON j.message_id = m.ROWID "
                              "WHERE m.ROWID > ? AND m.date >= ? ORDER BY m.ROWID LIMIT ?",
                              (last, floor_apple, self.per_run)):
            n += 1
            max_rowid = max(max_rowid, int(r["rowid"]))
            ts = apple_to_unix(r["date"])
            if ts is not None:
                days[(int(r["chat"]), local_day(ts))] = None
        capped = n >= self.per_run
        if not capped:
            # scanned everything: skip past rows below the floor or outside any chat
            max_rowid = max(max_rowid, top)
        if n == 0:
            self.new_cursor = json.dumps({"rowid": max_rowid, "floor": floor})
            return

        contacts = Contacts(self.addressbook_dir)
        mcols = table_columns(conn, "message")
        ccols = table_columns(conn, "chat")

        def col(name, default="NULL"):
            return f"m.{name}" if name in mcols else default

        msg_sql = (f"SELECT m.ROWID rowid, m.date date, m.text text, {col('attributedBody')} ab, "
                   f"{col('is_from_me', '0')} from_me, h.id handle, {col('associated_message_type', '0')} assoc, "
                   f"{col('item_type', '0')} item_type, {col('cache_has_attachments', '0')} has_att, "
                   f"{col('is_system_message', '0')} sys "
                   "FROM message m JOIN chat_message_join j ON j.message_id = m.ROWID "
                   "LEFT JOIN handle h ON h.ROWID = m.handle_id "
                   "WHERE j.chat_id = ? AND m.date >= ? AND m.date < ? ORDER BY m.date, m.ROWID LIMIT ?")
        chat_sql = ("SELECT ROWID, guid, chat_identifier ident, "
                    + ("display_name" if "display_name" in ccols else "NULL") + " display, "
                    + ("service_name" if "service_name" in ccols else "NULL") + " service FROM chat WHERE ROWID=?")
        chat_cache: dict[int, dict] = {}

        for chat_id, day in sorted(days, key=lambda k: (k[1], k[0])):
            try:
                if chat_id not in chat_cache:
                    chat_cache[chat_id] = self._chat_info(conn, chat_sql, chat_id, contacts)
                item = self._day_item(conn, msg_sql, chat_cache[chat_id], day, nanos, contacts)
            except Exception:  # noqa: BLE001 — one bad chat-day never stops the run
                continue
            if item is not None:
                yield item
        self.new_cursor = json.dumps({"rowid": max_rowid, "floor": floor, "partial": capped})

    def _chat_info(self, conn, chat_sql, chat_id, contacts) -> dict:
        c = conn.execute(chat_sql, (chat_id,)).fetchone()
        handles = [r[0] for r in conn.execute(
            "SELECT h.id FROM chat_handle_join ch JOIN handle h ON h.ROWID = ch.handle_id WHERE ch.chat_id=?",
            (chat_id,)) if r[0]]
        names = [contacts.name(h) or h for h in handles]
        title = (c["display"] or "").strip() if c else ""
        if not title:
            title = ", ".join(names[:4]) + (f" +{len(names) - 4}" if len(names) > 4 else "") if names \
                else ((c["ident"] if c else None) or f"chat {chat_id}")
        return {"rowid": chat_id, "guid": (c["guid"] if c else None) or f"chat-{chat_id}", "ident": c["ident"] if c else None,
                "service": (c["service"] if c else None) or "", "handles": handles, "title": title,
                "group": len(handles) > 1 or bool(c and c["display"])}

    def _day_item(self, conn, msg_sql, chat, day, nanos, contacts) -> store.Item | None:
        start, end = local_day_bounds(day)
        lines: list[str] = []
        mine = 0
        first_ts = last_ts = None
        for r in conn.execute(msg_sql, (chat["rowid"], unix_to_apple(start, nanos), unix_to_apple(end, nanos),
                                        MAX_LINES * 2)):
            try:
                if r["item_type"] not in (0, None) or r["sys"]:
                    continue  # group renames, joins, etc.
                if r["assoc"] and 2000 <= int(r["assoc"]) < 4000:
                    continue  # tapback reactions
                text = r["text"]
                if text is None:
                    text = decode_attributed_body(r["ab"])
                text = (text or "").replace("￼", "[attachment]").replace("\r", "\n").strip()
                if not text:
                    if r["has_att"]:
                        text = "[attachment]"
                    else:
                        continue
                # one message = one line, whatever separators it contains (\u2028, \v, \x85…), so nobody
                # can fake a "Me: …" line inside their own message
                text = " ".join(text.splitlines())
                if r["from_me"]:
                    who = "Me"
                    mine += 1
                else:
                    who = contacts.name(r["handle"]) or r["handle"] or chat["title"]
                lines.append(f"{who}: {text}")
                ts = apple_to_unix(r["date"])
                first_ts = ts if first_ts is None else first_ts
                last_ts = ts
            except Exception:  # noqa: BLE001
                continue
            if len(lines) >= MAX_LINES:
                break
        if not lines:
            return None
        handles = chat["handles"]
        author = None
        url = None
        if not chat["group"] and handles:
            h = handles[0]
            nm = contacts.name(h)
            author = f"{nm} <{h}>" if nm else h
            url = f"imessage:{h}" if chat["service"] == "iMessage" else f"sms:{h}"
        return store.Item(source=self.name, ext_id=f"{chat['guid']}:{day}", kind="message",
                          title=chat["title"], body="\n".join(lines), ts=float(last_ts or start),
                          author=author, participants=list(handles), url=url,
                          meta={"chat": chat["title"], "chat_guid": chat["guid"], "chat_identifier": chat["ident"],
                                "service": chat["service"], "handles": handles, "from_me": mine,
                                "date": day, "group": chat["group"], "first_ts": first_ts})
