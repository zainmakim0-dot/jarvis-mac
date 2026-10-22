"""Gmail, read directly over IMAP (imap.gmail.com) with a Google *app password*.

Setup (Settings › Knowledge › Gmail): the user turns on 2-Step Verification and creates an app password at
https://myaccount.google.com/apppasswords, then pastes their address + that 16-letter password. Jarvis checks it
by logging in, keeps the password in the macOS Keychain (service "Jarvis Gmail") and the address in settings.

Read-only by construction: the mailbox is opened with EXAMINE (read-only) and bodies are fetched with
BODY.PEEK[], so nothing is marked read, moved or changed. All Mail ("\\All" special-use folder) covers inbox,
sent and archived mail; spam and trash are not in it. Incremental by UID (cursor = UIDVALIDITY + last UID);
the first run reads `lookback_days` back, in batches, and resumes where it stopped.

The app password is only ever sent to imap.gmail.com over TLS and never appears in errors, logs or the API.
"""
from __future__ import annotations

import email.utils
import imaplib
import json
import re
import socket
import ssl
import time
from datetime import datetime, timezone
from email.utils import getaddresses, parseaddr
from typing import Iterator

from .. import config, store
from . import Connector
from .mail import own_text, parse_message

HOST = "imap.gmail.com"
PORT = 993
KEYCHAIN_SERVICE = "Jarvis Gmail"
BATCH = 50
MAX_PER_RUN = 3000
TIMEOUT = 30
ADDRESS_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
APP_PASSWORD_RE = re.compile(r"^[a-z]{16}$")


class GmailError(RuntimeError):
    """A failure with a message that is safe to show (never contains the password)."""


def normalize_app_password(p: str | None) -> str:
    """Google shows it as 'abcd efgh ijkl mnop'."""
    return re.sub(r"\s+", "", str(p or "")).lower()


def address() -> str:
    return str((config.load_settings().get("gmail") or {}).get("address") or "").strip().lower()


def _keychain():
    from ..fill.card import keychain
    return keychain()


def save_credentials(addr: str, app_password: str, login=None) -> None:
    """Check the login with Google first, then store. Raises GmailError / ValueError."""
    addr = (addr or "").strip().lower()
    pw = normalize_app_password(app_password)
    if not ADDRESS_RE.match(addr):
        raise ValueError("That doesn't look like an email address")
    if not APP_PASSWORD_RE.match(pw):
        raise ValueError("An app password is 16 letters (Google shows it in four groups of four)")
    (login or _login)(addr, pw).logout()
    _keychain().set(KEYCHAIN_SERVICE, addr, pw, locked=False)
    config.save_settings({"gmail": {"address": addr}, "sources": {"gmail": True}})


def forget_credentials() -> None:
    addr = address()
    if addr:
        try:
            _keychain().delete(KEYCHAIN_SERVICE, addr)
        except Exception:  # noqa: BLE001
            pass
    config.save_settings({"gmail": {"address": ""}, "sources": {"gmail": False}})


def _login(addr: str, pw: str) -> imaplib.IMAP4_SSL:
    try:
        ctx = ssl.create_default_context()              # verifies Google's certificate and host name
        m = imaplib.IMAP4_SSL(HOST, PORT, ssl_context=ctx, timeout=TIMEOUT)
    except (OSError, ssl.SSLError, socket.timeout) as e:
        raise GmailError(f"Couldn't reach Gmail ({type(e).__name__})") from None
    try:
        m.login(addr, pw)
    except imaplib.IMAP4.error:
        try:
            m.logout()
        except Exception:  # noqa: BLE001
            pass
        raise GmailError("Gmail didn't accept that address and app password (check both, or create a new app "
                         "password)") from None
    return m


def _all_mail(m) -> str:
    """The All Mail folder's name (localised in some accounts): the one flagged \\All."""
    typ, data = m.list()
    if typ == "OK":
        for raw in data or []:
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            if "\\All" in line:
                mt = re.search(r'"([^"]+)"\s*$', line) or re.search(r"\s(\S+)\s*$", line)
                if mt:
                    return mt.group(1)
    return "[Gmail]/All Mail"


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


_FETCH_RE = re.compile(rb"UID (\d+)")
_LABELS_RE = re.compile(rb"X-GM-LABELS \((.*?)\)")
_MSGID_RE = re.compile(rb"X-GM-MSGID (\d+)")
_DATE_RE = re.compile(rb'INTERNALDATE "([^"]+)"')


def parse_fetch(resp: list) -> list[dict]:
    """imaplib FETCH response → [{uid, gm_msgid, labels, internaldate, raw}]."""
    out = []
    for part in resp or []:
        if not isinstance(part, tuple) or len(part) < 2:
            continue
        head, raw = part[0], part[1]
        uid = _FETCH_RE.search(head)
        if not uid:
            continue
        labels = _LABELS_RE.search(head)
        msgid = _MSGID_RE.search(head)
        date = _DATE_RE.search(head)
        ts = None
        if date:
            tt = imaplib.Internaldate2tuple(b'INTERNALDATE "' + date.group(1) + b'"')
            ts = time.mktime(tt) if tt else None
        out.append({"uid": int(uid.group(1)), "gm_msgid": msgid.group(1).decode() if msgid else None,
                    "labels": re.findall(r'"[^"]*"|\S+', labels.group(1).decode("utf-8", "replace")) if labels else [],
                    "internaldate": ts, "raw": raw})
    return out


class GmailConnector(Connector):
    name = "gmail"

    def __init__(self, login=None, password=None) -> None:
        super().__init__()
        self._login_fn = login or _login
        self._password_fn = password

    def _password(self, addr: str) -> str | None:
        if self._password_fn:
            return self._password_fn(addr)
        try:
            return _keychain().get(KEYCHAIN_SERVICE, addr)
        except Exception:  # noqa: BLE001
            return None

    def check(self) -> tuple[bool, str]:
        addr = address()
        if not addr:
            return False, "Connect Gmail in Settings › Knowledge (your address + a Google app password)"
        if not self._password(addr):
            return False, "Jarvis's Gmail app password is missing — connect Gmail again in Settings › Knowledge"
        return True, "ok"

    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        addr = address()
        pw = self._password(addr)
        if not addr or not pw:
            return
        state = json.loads(cursor) if cursor else {}
        m = self._login_fn(addr, pw)
        try:
            box = _all_mail(m)
            typ, data = m.select(_quote(box), readonly=True)          # EXAMINE: read-only
            if typ != "OK":
                raise GmailError("Couldn't open All Mail (is IMAP enabled in Gmail settings?)")
            typ, val = m.response("UIDVALIDITY")
            validity = val[0].decode() if val and val[0] else ""
            last = int(state.get("last_uid", 0)) if state.get("validity") == validity else 0
            if last:
                typ, data = m.uid("SEARCH", None, f"UID {last + 1}:*")
            else:
                day = datetime.fromtimestamp(since, timezone.utc).strftime("%d-%b-%Y")
                typ, data = m.uid("SEARCH", None, f"SINCE {day}")
            uids = sorted(int(u) for u in (data[0] or b"").split() if int(u) > last) if typ == "OK" else []
            uids = uids[:MAX_PER_RUN]
            done = last
            for i in range(0, len(uids), BATCH):
                chunk = uids[i:i + BATCH]
                typ, resp = m.uid("FETCH", ",".join(map(str, chunk)),
                                  "(UID X-GM-MSGID X-GM-LABELS INTERNALDATE BODY.PEEK[])")
                if typ != "OK":
                    raise GmailError("Gmail refused to send messages (try again later)")
                for msg in parse_fetch(resp):
                    item = self._item(msg, addr)
                    if item is not None:
                        yield item
                done = chunk[-1]
                self.new_cursor = json.dumps({"validity": validity, "last_uid": done})
            self.new_cursor = json.dumps({"validity": validity, "last_uid": max([done] + uids)})
        finally:
            try:
                m.logout()
            except Exception:  # noqa: BLE001
                pass

    def _item(self, msg: dict, account: str) -> store.Item | None:
        try:
            p = parse_message(msg["raw"])
        except Exception:  # noqa: BLE001 — one bad message never stops the run
            return None
        labels = [label.strip('"') for label in msg["labels"]]
        if any(label in ("\\\\Spam", "\\\\Trash", "\\Spam", "\\Trash") for label in labels):
            return None
        sender_name, sender_addr = parseaddr(p.get("from") or "")
        to = [f"{n} <{a}>" if n else a for n, a in getaddresses([p.get("to", "")]) if a]
        cc = [f"{n} <{a}>" if n else a for n, a in getaddresses([p.get("cc", "")]) if a]
        participants = [a.lower() for _, a in getaddresses([p.get("from", ""), p.get("to", ""), p.get("cc", "")]) if a]
        from_me = (sender_addr or "").lower() == account or any(label in ("\\\\Sent", "\\Sent") for label in labels)
        ts = msg.get("internaldate")
        if ts is None:
            try:
                ts = email.utils.parsedate_to_datetime(p.get("date") or "").timestamp()
            except Exception:  # noqa: BLE001
                ts = 0.0
        mid = p.get("message_id") or ""
        gm = msg.get("gm_msgid")
        meta = {"mailbox": ", ".join(lb for lb in labels if lb) or "All Mail", "labels": labels, "to": to, "cc": cc,
                "message_id": mid, "has_attachments": bool(p.get("has_attachments")), "account": account,
                "from_me": from_me}
        if from_me and p.get("body"):
            meta["own_text"] = own_text(p["body"])
        url = f"https://mail.google.com/mail/u/{account}/#all/{int(gm):x}" if gm else None
        author = f"{sender_name} <{sender_addr}>" if sender_name and sender_addr else (sender_addr or sender_name or None)
        return store.Item(source=self.name, ext_id=gm or mid or f"uid:{msg['uid']}", kind="email",
                          title=(p.get("subject") or "").strip(), body=p.get("body") or "", ts=float(ts or 0),
                          author=author, participants=participants, url=url, meta=meta)
