"""Apple Mail: the Envelope Index sqlite database plus the .emlx files beside it.

Read-only throughout. Needs Full Disk Access (macOS hides ~/Library/Mail otherwise).

Layout (Mail V2–V10):
    ~/Library/Mail/V10/MailData/Envelope Index              sqlite: messages, subjects, addresses, ...
    ~/Library/Mail/V10/<account-uuid>/<Box>.mbox/[<uuid>/]Data/<d>/<d>/Messages/<ROWID>[.partial].emlx
An .emlx is "<byte count>\\n" + that many bytes of RFC822 + an XML plist of flags.
"""
from __future__ import annotations

import email
import email.policy
import json
import os
import re
import sqlite3
from email.utils import getaddresses, parseaddr
from pathlib import Path
from typing import Iterator
from urllib.parse import quote, unquote, urlparse

from .. import store
from . import Connector
from ._util import SqliteDenied, cleanup, fda_reason, html_to_text, open_sqlite_ro, table_columns, tidy

MAIL_ROOT = Path("~/Library/Mail").expanduser()
ACCOUNTS_DB = Path("~/Library/Accounts/Accounts4.sqlite").expanduser()

PER_RUN = 5000

SENT_RE = re.compile(r"(^|/)(sent( mail| messages| items)?|gesendet[e]?( objekte| elemente)?|envoy[ée]s|"
                     r"enviados|elementos enviados|inviata|posta inviata|verzonden( items)?)$", re.I)
SKIP_RE = re.compile(r"(^|/)(trash|bin|deleted( messages| items)?|junk( e-?mail)?|spam|drafts?|"
                     r"papierkorb|corbeille|outbox|sendlater)$", re.I)
MAIL_ACCOUNT_TYPES = ("IMAP", "Google", "Exchange", "POP", "SMTP", "AppleAccount", "Yahoo", "AOL",
                      "Outlook", "Hotmail", "iCloud")


def find_envelope_index(root: Path) -> Path | None:
    """Newest ~/Library/Mail/V*/MailData/Envelope Index."""
    try:
        versions = [p for p in root.iterdir() if re.fullmatch(r"V\d+", p.name)]
    except (FileNotFoundError, NotADirectoryError):
        return None
    for v in sorted(versions, key=lambda p: int(p.name[1:]), reverse=True):
        idx = v / "MailData" / "Envelope Index"
        if idx.exists():
            return idx
    return None


def mailbox_name(url: str | None) -> str:
    """'imap://UUID/%5BGmail%5D/Sent%20Mail' → '[Gmail]/Sent Mail'."""
    if not url:
        return ""
    try:
        return unquote(urlparse(url).path.lstrip("/"))
    except Exception:  # noqa: BLE001
        return url


def mailbox_account(url: str | None) -> str:
    try:
        return urlparse(url or "").netloc
    except Exception:  # noqa: BLE001
        return ""


def read_emlx(path: Path) -> bytes:
    """The RFC822 bytes of an .emlx/.partial.emlx (without the trailing plist)."""
    with open(path, "rb") as f:
        first = f.readline(64)
        try:
            n = int(first.strip())
        except ValueError:  # not byte-count prefixed: treat the whole file as a message
            return first + f.read(20_000_000)
        return f.read(min(n, 50_000_000))


def _part_text(part) -> str:
    try:
        return part.get_content()
    except Exception:  # noqa: BLE001 — unknown charset, bad transfer encoding...
        raw = part.get_payload(decode=True) or b""
        return raw.decode(part.get_content_charset() or "utf-8", "replace")


def parse_message(raw: bytes) -> dict:
    """{message_id, subject, from, to, cc, date, body, has_attachments} from RFC822 bytes."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    plain: list[str] = []
    htmls: list[str] = []
    attach = False
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.is_multipart():
            continue
        disp = (part.get_content_disposition() or "").lower()
        ctype = part.get_content_type()
        if disp == "attachment" or (part.get_filename() and not ctype.startswith("text/")):
            attach = True
            continue
        if ctype == "text/plain":
            plain.append(_part_text(part))
        elif ctype == "text/html":
            htmls.append(_part_text(part))
        elif not ctype.startswith(("text/", "multipart/")):
            attach = attach or disp == "inline" and bool(part.get_filename())
    body = tidy("\n\n".join(plain)) if any(p.strip() for p in plain) else html_to_text("\n".join(htmls))

    def h(name):
        try:
            v = msg.get(name)
            return str(v) if v is not None else ""
        except Exception:  # noqa: BLE001 — malformed header
            return ""
    return {"message_id": h("Message-ID").strip().strip("<>"), "subject": h("Subject"), "from": h("From"),
            "to": h("To"), "cc": h("Cc"), "date": h("Date"), "body": body, "has_attachments": attach}


_QUOTE_START = re.compile(r"^(On .{4,200}wrote:|-{2,}\s*Original Message\s*-{2,}|From: .+|Am .{4,200}schrieb .+:|"
                          r"Le .{4,200}a écrit :|El .{4,200}escribió:|_{8,})\s*$", re.I)


def own_text(body: str) -> str:
    """The newly written part of a reply: everything before the quoted original."""
    out: list[str] = []
    for line in body.split("\n"):
        if line.startswith(">") or _QUOTE_START.match(line.strip()):
            break
        out.append(line)
    return "\n".join(out).strip()


class _EmlxFinder:
    """Locate <ROWID>.emlx for a message: try the computed path first, then a one-off walk."""

    def __init__(self, vdir: Path) -> None:
        self.vdir = vdir
        self._index: dict[int, Path] | None = None
        self._mbox_dirs: dict[str, list[Path]] = {}

    def _data_dirs(self, url: str) -> list[Path]:
        if url in self._mbox_dirs:
            return self._mbox_dirs[url]
        out: list[Path] = []
        acct = mailbox_account(url)
        parts = [p for p in mailbox_name(url).split("/") if p]
        if acct and parts:
            mbox = self.vdir / acct
            for p in parts:
                mbox = mbox / f"{p}.mbox"
            if mbox.is_dir():
                out.append(mbox)
                try:
                    out += [d for d in mbox.iterdir() if d.is_dir() and (d / "Data").is_dir()]
                except OSError:
                    pass
        self._mbox_dirs[url] = out
        return out

    def find(self, rowid: int, url: str) -> Path | None:
        sub = "/".join(reversed(str(rowid // 1000))) if rowid >= 1000 else ""
        for d in self._data_dirs(url):
            for base in (d / "Data" / sub / "Messages" if sub else d / "Data" / "Messages", d / "Messages"):
                for name in (f"{rowid}.emlx", f"{rowid}.partial.emlx"):
                    p = base / name
                    if p.exists():
                        return p
        if self._index is None:
            self._index = {}
            for dirpath, dirnames, filenames in os.walk(self.vdir):
                dirnames[:] = [d for d in dirnames if d not in ("MailData", "Attachments")]
                for fn in filenames:
                    if fn.endswith(".emlx"):
                        stem = fn.split(".", 1)[0]
                        if stem.isdigit():
                            n = int(stem)
                            # full messages win over partial ones
                            if n not in self._index or not fn.endswith(".partial.emlx"):
                                self._index[n] = Path(dirpath) / fn
        return self._index.get(rowid)


class MailConnector(Connector):
    name = "mail"

    def __init__(self, root: Path | str | None = None, accounts_db: Path | str | None = None,
                 per_run: int | None = None) -> None:
        super().__init__()
        self.root = Path(root) if root else MAIL_ROOT
        self.accounts_db = Path(accounts_db) if accounts_db else ACCOUNTS_DB
        self.per_run = per_run or PER_RUN

    # ------------------------------------------------------------ check
    def check(self) -> tuple[bool, str]:
        try:
            os.listdir(self.root)
        except PermissionError:
            return False, fda_reason("Apple Mail")
        except FileNotFoundError:
            return False, "Apple Mail has no data on this Mac (~/Library/Mail not found) — set up Mail first"
        idx = find_envelope_index(self.root)
        if idx is None:
            return False, "Apple Mail's Envelope Index wasn't found (~/Library/Mail/V*/MailData) — open Mail once"
        try:
            conn, tmp = open_sqlite_ro(idx)
        except SqliteDenied:
            return False, fda_reason("Apple Mail")
        except Exception as e:  # noqa: BLE001
            return False, f"Can't open Apple Mail's database: {e}"
        try:
            if "messages" not in {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
                return False, "Apple Mail's database has an unexpected layout (no messages table)"
            conn.execute("SELECT 1 FROM messages LIMIT 1").fetchall()
        except sqlite3.Error as e:
            return False, f"Can't read Apple Mail's database: {e}"
        finally:
            conn.close()
            cleanup(tmp)
        return True, "ok"

    # ------------------------------------------------------------ accounts
    def _accounts(self) -> tuple[dict[str, str], set[str]]:
        """({account uuid: email}, {the user's addresses}) from the system Accounts DB."""
        by_id: dict[str, str] = {}
        mine: set[str] = set()
        try:
            conn, tmp = open_sqlite_ro(self.accounts_db)
        except Exception:  # noqa: BLE001
            return by_id, mine
        try:
            rows = conn.execute(
                "SELECT a.Z_PK pk, a.ZIDENTIFIER ident, a.ZUSERNAME user, a.ZPARENTACCOUNT parent, "
                "t.ZIDENTIFIER type FROM ZACCOUNT a LEFT JOIN ZACCOUNTTYPE t ON a.ZACCOUNTTYPE=t.Z_PK").fetchall()
            pk_user = {r["pk"]: r["user"] for r in rows}
            for r in rows:
                user = r["user"] if r["user"] and "@" in str(r["user"]) else pk_user.get(r["parent"])
                if not user or "@" not in str(user):
                    continue
                user = str(user).strip().lower()
                typ = str(r["type"] or "")
                if r["ident"]:
                    by_id[str(r["ident"])] = user
                if any(t.lower() in typ.lower() for t in MAIL_ACCOUNT_TYPES):
                    mine.add(user)
        except sqlite3.Error:
            pass
        finally:
            conn.close()
            cleanup(tmp)
        return by_id, mine

    # ------------------------------------------------------------ fetch
    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        idx = find_envelope_index(self.root)
        if idx is None:
            return
        try:
            state = json.loads(cursor) if cursor else {}
        except (json.JSONDecodeError, TypeError):
            state = {}
        last_rowid = int(state.get("rowid") or 0)
        floor = float(state.get("floor") if state.get("floor") is not None else since)
        conn, tmp = open_sqlite_ro(idx)
        try:
            yield from self._fetch(conn, idx.parent.parent, last_rowid, floor)
        finally:
            conn.close()
            cleanup(tmp)

    def _fetch(self, conn: sqlite3.Connection, vdir: Path, last_rowid: int, floor: float) -> Iterator[store.Item]:
        cols = table_columns(conn, "messages")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        date_col = "date_received" if "date_received" in cols else ("date_sent" if "date_sent" in cols else None)

        sel = ["m.ROWID AS rowid", f"m.{date_col} AS date" if date_col else "NULL AS date",
               "mb.url AS mbox_url" if "mailbox" in cols and "mailboxes" in tables else "NULL AS mbox_url"]
        joins = []
        if "mailbox" in cols and "mailboxes" in tables:
            joins.append("LEFT JOIN mailboxes mb ON mb.ROWID = m.mailbox")
        if "subject" in cols and "subjects" in tables:
            sel.append("COALESCE(m.subject_prefix,'') || COALESCE(su.subject,'') AS subject"
                       if "subject_prefix" in cols else "su.subject AS subject")
            joins.append("LEFT JOIN subjects su ON su.ROWID = m.subject")
        else:
            sel.append("NULL AS subject")
        if "sender" in cols and "addresses" in tables:
            sel += ["sa.address AS sender_addr", "sa.comment AS sender_name"]
            joins.append("LEFT JOIN addresses sa ON sa.ROWID = m.sender")
        else:
            sel += ["NULL AS sender_addr", "NULL AS sender_name"]
        if "global_message_id" in cols and "message_global_data" in tables and \
                "message_id_header" in table_columns(conn, "message_global_data"):
            sel.append("g.message_id_header AS mid")
            joins.append("LEFT JOIN message_global_data g ON g.ROWID = m.global_message_id")
        else:
            sel.append("NULL AS mid")
        if "summary" in cols and "summaries" in tables:
            sel.append("sm.summary AS summary")
            joins.append("LEFT JOIN summaries sm ON sm.ROWID = m.summary")
        else:
            sel.append("NULL AS summary")
        where = ["m.ROWID > ?"]
        args: list = [last_rowid]
        if "deleted" in cols:
            where.append("COALESCE(m.deleted,0)=0")
        if date_col:
            where.append(f"m.{date_col} >= ?")
            args.append(floor)
        sql = (f"SELECT {', '.join(sel)} FROM messages m {' '.join(joins)} WHERE {' AND '.join(where)} "
               f"ORDER BY m.ROWID LIMIT ?")
        args.append(self.per_run)

        has_recips = "recipients" in tables and "addresses" in tables
        rcols = table_columns(conn, "recipients")
        has_attach = "attachments" in tables
        acct_email, mine = self._accounts()
        mine |= self._sent_senders(conn, tables, cols)
        finder = _EmlxFinder(vdir)

        seen: set[str] = set()
        n = 0
        max_rowid = last_rowid
        for r in conn.execute(sql, args).fetchall():  # ≤ per_run small rows
            n += 1
            max_rowid = max(max_rowid, int(r["rowid"]))
            try:
                item = self._item(conn, r, finder, acct_email, mine, has_recips, rcols, has_attach)
            except Exception:  # noqa: BLE001 — one bad message never stops the run
                continue
            if item is None or item.ext_id in seen:
                continue
            seen.add(item.ext_id)
            yield item
        self.new_cursor = json.dumps({"rowid": max_rowid, "floor": floor, "partial": n >= self.per_run})

    def _sent_senders(self, conn, tables, cols) -> set[str]:
        """Addresses that send the mail in Sent mailboxes = the user's own addresses."""
        if not ({"mailboxes", "addresses"} <= tables and {"mailbox", "sender"} <= cols):
            return set()
        try:
            boxes = [r["ROWID"] for r in conn.execute("SELECT ROWID, url FROM mailboxes")
                     if SENT_RE.search(mailbox_name(r["url"]))]
            if not boxes:
                return set()
            q = ",".join("?" * len(boxes))
            rows = conn.execute(f"SELECT a.address addr, COUNT(*) n FROM messages m JOIN addresses a ON a.ROWID=m.sender "
                                f"WHERE m.mailbox IN ({q}) GROUP BY a.address ORDER BY n DESC LIMIT 50", boxes).fetchall()
            total = sum(r["n"] for r in rows) or 1
            return {str(r["addr"]).strip().lower() for r in rows
                    if r["addr"] and (r["n"] >= 2 or r["n"] / total >= 0.2)}
        except sqlite3.Error:
            return set()

    def _item(self, conn, r, finder, acct_email, mine, has_recips, rcols, has_attach) -> store.Item | None:
        rowid = int(r["rowid"])
        url = r["mbox_url"] or ""
        box = mailbox_name(url)
        if SKIP_RE.search(box):
            return None
        to: list[str] = []
        cc: list[str] = []
        participants: list[str] = []
        if has_recips:
            order = " ORDER BY r.type, r.position" if "position" in rcols else ""
            for rr in conn.execute(f"SELECT r.type t, a.address addr, a.comment name FROM recipients r "
                                   f"JOIN addresses a ON a.ROWID=r.address WHERE r.message=?{order}", (rowid,)):
                if not rr["addr"]:
                    continue
                disp = f"{rr['name']} <{rr['addr']}>" if rr["name"] else rr["addr"]
                if rr["t"] == 1:
                    cc.append(disp)
                elif rr["t"] in (0, None):
                    to.append(disp)
                participants.append(str(rr["addr"]).lower())
        attachments = False
        if has_attach:
            attachments = conn.execute("SELECT 1 FROM attachments WHERE message=? LIMIT 1", (rowid,)).fetchone() is not None

        parsed: dict = {}
        path = finder.find(rowid, url)
        if path is not None:
            try:
                parsed = parse_message(read_emlx(path))
            except Exception:  # noqa: BLE001 — unreadable/corrupt file: fall back to the index
                parsed = {}

        sender_addr = (r["sender_addr"] or "").strip()
        sender_name = (r["sender_name"] or "").strip()
        if not sender_addr and parsed.get("from"):
            sender_name, sender_addr = parseaddr(parsed["from"])
        if parsed and not to and not cc:
            to = [f"{n} <{a}>" if n else a for n, a in getaddresses([parsed.get("to", "")]) if a]
            cc = [f"{n} <{a}>" if n else a for n, a in getaddresses([parsed.get("cc", "")]) if a]
            participants = [a.lower() for _, a in getaddresses([parsed.get("to", ""), parsed.get("cc", "")]) if a]
        author = f"{sender_name} <{sender_addr}>" if sender_name and sender_addr else (sender_addr or sender_name or None)
        if sender_addr and sender_addr.lower() not in participants:
            participants.insert(0, sender_addr.lower())

        subject = r["subject"] or parsed.get("subject") or ""
        body = parsed.get("body") or tidy(r["summary"] or "")
        mid = (r["mid"] or parsed.get("message_id") or "").strip().strip("<>")
        acct_uuid = mailbox_account(url)
        account = acct_email.get(acct_uuid, acct_uuid)
        from_me = bool(SENT_RE.search(box)) or (sender_addr.lower() in mine if sender_addr else False)
        ts = float(r["date"]) if r["date"] is not None else 0.0
        meta = {"mailbox": box, "to": to, "cc": cc, "message_id": mid,
                "has_attachments": bool(attachments or parsed.get("has_attachments")),
                "account": account, "from_me": from_me}
        if from_me and body:
            meta["own_text"] = own_text(body)  # what the user wrote, without the quoted thread (Double Tap)
        if path is None:
            meta["body_missing"] = True  # not downloaded to this Mac; summary only
        return store.Item(source=self.name, ext_id=mid or f"{acct_uuid}:{rowid}", kind="email",
                          title=subject.strip(), body=body, ts=ts, author=author, participants=participants,
                          url=f"message://%3C{quote(mid, safe='@.!$&*+-_~')}%3E" if mid else None, meta=meta)
