"""Maya Chen — the synthetic demo persona.

Who she is
    Maya Chen, Head of Product at Tessellate (a ~40-person B2B analytics startup in San
    Francisco). Lives in Oakland with her partner Alex Rivera. Climbs at Ironworks with her
    friend Nina. Sister Lily lives in Brooklyn; Mom (Linda) lives in Pasadena.
    Work mail maya@tessellate.io, personal mail maya.chen.oak@gmail.com, cell (510) 555-0147.

Everything is generated relative to `config.now()` (the local day it falls on), with a seeded
RNG, so the dataset is always "current" and identical for the same day. ext_ids never contain
dates, so re-ingesting on a later day updates items in place instead of duplicating them.

The content lives in mail.py (email), chats.py (Messages), life.py (notes, calendar, files,
screenshots). This module holds the builder, the cast and the timeline offsets.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.utils import parseaddr
from urllib.parse import quote

from .. import config, store
from ..intel import dates as D

VERSION = "maya-v1"
SEED = 19910314

ME = "Maya Chen"
WORK = "maya@tessellate.io"
PERSONAL = "maya.chen.oak@gmail.com"
PHONE = "(510) 555-0147"
ADDRESS = "2741 Grand Ave, Apt 4B, Oakland, CA 94610"
WORK_ME = f"{ME} <{WORK}>"
HOME_ME = f"{ME} <{PERSONAL}>"
SIGNATURE = f"{ME} | Head of Product, Tessellate\n{PHONE} · tessellate.io"

HOME_CAL = "Home"
WORK_CAL = WORK


@dataclass(frozen=True)
class Person:
    name: str
    email: str | None = None
    handle: str | None = None      # Messages handle (phone)
    role: str = ""

    @property
    def addr(self) -> str:
        return f"{self.name} <{self.email}>"

    @property
    def first(self) -> str:
        return self.name.split()[0]


# Colleagues (Tessellate)
JORDAN = Person("Jordan Lee", "jordan@tessellate.io", "+14155550123", "Engineering lead, Tessellate")
AISHA = Person("Aisha Patel", "aisha@tessellate.io", "+14155550161", "Design lead, Tessellate")
BEN = Person("Ben Carter", "ben@tessellate.io", None, "CEO, Tessellate")
ROSA = Person("Rosa Martinez", "rosa@tessellate.io", None, "Account executive, Tessellate")
# External
PRIYA = Person("Priya Raman", "priya.raman@northwindhealth.com", None, "VP Operations, Northwind Health")
DANIEL = Person("Daniel Okafor", "daniel.okafor@northwindhealth.com", None, "IT & security lead, Northwind Health")
SAM = Person("Sam Whitfield", "sam@halyard.vc", None, "Partner, Halyard Ventures")
TOM = Person("Tom Becker", "tbecker@meridianfreight.com", None, "Director of Operations, Meridian Freight")
RUTH = Person("Ruth Adeyemi", "radeyemi@meridianfreight.com", None, "VP Product, Meridian Freight")
GRACE = Person("Grace Kim", "gracekim.pm@gmail.com", None, "PM candidate")
KAREN = Person("Karen Liu", "karen@bayviewpm.com", None, "Property manager, Bayview Property Management")
MARCUS = Person("Marcus Hill", "marcus.hill@foundrytalent.com", None, "Recruiter, Foundry Talent")
# Family & friends
ALEX = Person("Alex Rivera", None, "+15105550172", "Partner")
MOM = Person("Mom", "linda.chen58@yahoo.com", "+16265550110", "Mother (Linda Chen)")
LILY = Person("Lily Chen", "lily.chen.bk@gmail.com", "+17185550134", "Sister, lives in Brooklyn")
NINA = Person("Nina Shah", "nina.shah.climbs@gmail.com", "+15105550195", "Friend, climbing partner")

CAST = [JORDAN, AISHA, BEN, ROSA, PRIYA, DANIEL, SAM, TOM, RUTH, GRACE, KAREN, MARCUS, ALEX, MOM, LILY, NINA]


def profile_facts() -> dict[str, str]:
    """Ground-truth form-fill facts for the persona (what infer_profile should find)."""
    return {
        "name": ME, "first_name": "Maya", "last_name": "Chen",
        "email": WORK, "work_email": WORK, "personal_email": PERSONAL,
        "phone": PHONE,
        "address": ADDRESS, "address_line1": "2741 Grand Ave", "address_line2": "Apt 4B",
        "city": "Oakland", "state": "CA", "zip": "94610", "country": "United States",
        "company": "Tessellate", "job_title": "Head of Product",
        "date_of_birth": "1991-03-14",
        "united_mileageplus": "XK482917",
        "southwest_rapid_rewards": "5520193874",
        "known_traveler_number": "TT7K29Q4M",
    }


# Where to cancel/manage each subscription in the dataset (also in the emails themselves).
manage_urls = {
    "Netflix": "https://www.netflix.com/YourAccount",
    "Adobe": "https://account.adobe.com/plans",
    "Calendly": "https://calendly.com/app/admin/billing",
    "Headspace": "https://www.headspace.com/subscriptions",
    "Ironworks Climbing": "https://ironworksclimbing.com/members/account",
    "1Password": "https://my.1password.com/billing",
}


class Builder:
    def __init__(self, now: float | None = None) -> None:
        self.now = config.now() if now is None else now
        self.today = D.to_date(self.now)
        self.rng = random.Random(SEED)
        self.items: list[store.Item] = []
        self._ids: set[str] = set()
        # timeline (day offsets from today)
        nm = 7 - self.today.weekday()          # next Monday (1..7 days away)
        self.OUT = nm + 1                       # NYC trip: Tuesday of next week
        self.RET = nm + 4                       # back Friday
        self.TOM = 1                            # tomorrow's meetings
        self.AUS_OUT, self.AUS_RET = -23, -21   # past business trip (Signal Summit, Austin)

    # ------------------------------------------------------------ time + formatting
    def day(self, off: int) -> date:
        return self.today + timedelta(days=off)

    def at(self, off: int, h: int, m: int = 0) -> float:
        d = self.day(off)
        return datetime(d.year, d.month, d.day, h, m).timestamp()

    def long(self, off: int) -> str:          # October 25, 2026
        d = self.day(off)
        return f"{d.strftime('%B')} {d.day}, {d.year}"

    def wlong(self, off: int) -> str:         # Tuesday, October 27, 2026
        return f"{self.day(off).strftime('%A')}, {self.long(off)}"

    def short(self, off: int) -> str:         # Tue, Oct 27
        d = self.day(off)
        return f"{d.strftime('%a, %b')} {d.day}"

    def shorty(self, off: int) -> str:        # Tue, Oct 27, 2026
        return f"{self.short(off)}, {self.day(off).year}"

    def md(self, off: int) -> str:            # Oct 27
        d = self.day(off)
        return f"{d.strftime('%b')} {d.day}"

    def wd(self, off: int) -> str:            # Tuesday
        return self.day(off).strftime("%A")

    def num(self, off: int, yy: bool = False) -> str:   # 10/27/2026 or 10/27/26
        d = self.day(off)
        return f"{d.month:02d}/{d.day:02d}/{d.year % 100 if yy else d.year}"

    def iso(self, off: int) -> str:
        return self.day(off).isoformat()

    # ------------------------------------------------------------ item factories
    def _add(self, item: store.Item) -> store.Item:
        assert item.ext_id not in self._ids, f"duplicate demo ext_id {item.ext_id}"
        self._ids.add(item.ext_id)
        self.items.append(item)
        return item

    def email(self, key: str, off: int, hm: tuple[int, int], frm: str, to: list[str] | str, subject: str,
              body: str, *, cc: list[str] | tuple = (), attachments: bool = False,
              account: str | None = None) -> store.Item:
        to = [to] if isinstance(to, str) else list(to)
        cc = list(cc)
        sender = parseaddr(frm)[1].lower()
        sent = sender in (WORK, PERSONAL)
        rcpt = [parseaddr(a)[1].lower() for a in to + cc]
        if account is None:
            if sent:
                account = sender
            else:
                account = next((a for a in rcpt if a in (WORK, PERSONAL)), PERSONAL)
        participants = list(dict.fromkeys(rcpt))
        if sender not in participants:
            participants.insert(0, sender)
        domain = sender.split("@")[-1]
        mid = f"demo.{key}@{domain}"
        meta = {"mailbox": "Sent" if sent else "INBOX", "to": to, "cc": cc, "message_id": mid,
                "has_attachments": attachments, "account": account, "from_me": sent}
        return self._add(store.Item(
            source="demo", ext_id=mid, kind="email", title=subject, body=body.strip("\n"),
            ts=self.at(off, *hm), author=frm, participants=participants,
            url=f"message://%3C{quote(mid, safe='@.!$&*+-_~')}%3E", meta=meta))

    def chat(self, person: Person, off: int, lines: list[tuple]) -> store.Item:
        """lines: [(h, m, who, text)] with who 'me' or 'them'."""
        guid = f"iMessage;-;{person.handle}"
        body, mine, stamps = [], 0, []
        for h, m, who, text in lines:
            if who == "me":
                body.append(f"Me: {text}")
                mine += 1
            else:
                body.append(f"{person.name}: {text}")
            stamps.append(self.at(off, h, m))
        return self._add(store.Item(
            source="demo", ext_id=f"{guid}:demo{off:+d}", kind="message", title=person.name,
            body="\n".join(body), ts=stamps[-1], author=f"{person.name} <{person.handle}>",
            participants=[person.handle], url=f"imessage:{person.handle}",
            meta={"chat": person.name, "chat_guid": guid, "chat_identifier": person.handle,
                  "service": "iMessage", "handles": [person.handle], "from_me": mine,
                  "date": self.iso(off), "group": False, "first_ts": stamps[0]}))

    def note(self, key: str, off: int, hm: tuple[int, int], title: str, body: str,
             folder: str = "Notes") -> store.Item:
        return self._add(store.Item(
            source="demo", ext_id=f"demo-note-{key}", kind="note", title=title, body=body.strip("\n"),
            ts=self.at(off, *hm), meta={"folder": folder}))

    def event(self, key: str, off: int, start: tuple[int, int], minutes: int, title: str, *,
              location: str = "", attendees: list[Person] | tuple = (), notes: str = "",
              calendar: str = WORK_CAL, all_day: bool = False, url: str | None = None,
              organizer: Person | None = None, days: int = 1, me: bool = True) -> store.Item:
        if all_day:
            s = self.at(off, 0)
            e = self.at(off + days, 0)
        else:
            s = self.at(off, *start)
            e = s + minutes * 60
        att = []
        if attendees:
            if me:
                att.append({"name": ME, "email": WORK if calendar == WORK_CAL else PERSONAL})
            att += [{"name": p.name, "email": p.email} for p in attendees if p.email]
        parts = [notes.strip()] if notes.strip() else []
        if location:
            parts.append(f"Location: {location}")
        if att:
            parts.append("Attendees: " + ", ".join(f"{a['name']} <{a['email']}>" for a in att))
        meta = {"end": e, "location": location, "calendar": calendar, "attendees": att,
                "notes": notes.strip(), "all_day": all_day, "url": url}
        author = None
        if organizer is not None:
            meta["organizer"] = {"name": organizer.name, "email": organizer.email}
            author = organizer.addr
        elif att:
            meta["organizer"] = {"name": ME, "email": att[0]["email"]}
            author = f"{ME} <{att[0]['email']}>"
        return self._add(store.Item(
            source="demo", ext_id=f"demo-ev-{key}", kind="event", title=title, body="\n".join(parts),
            ts=s, author=author, participants=[a["email"].lower() for a in att], url=url, meta=meta))

    def file(self, key: str, off: int, hm: tuple[int, int], path: str, body: str) -> store.Item:
        name = path.rsplit("/", 1)[-1]
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        size = len(body.encode()) * (9 if ext == ".pdf" else 1)
        return self._add(store.Item(
            source="demo", ext_id=f"demo-file-{key}", kind="file", title=name, body=body.strip("\n"),
            ts=self.at(off, *hm), url=path, meta={"ext": ext, "size": size}))

    def screenshot(self, key: str, off: int, hm: tuple[int, int], body: str,
                   size: tuple[int, int] = (1170, 2532)) -> store.Item:
        d = self.day(off)
        h, m = hm
        h12 = h % 12 or 12
        name = f"Screenshot {d.isoformat()} at {h12}.{m:02d}.{(h * 7 + m) % 60:02d} {'PM' if h >= 12 else 'AM'}.png"
        return self._add(store.Item(
            source="demo", ext_id=f"demo-shot-{key}", kind="screenshot", title=name, body=body.strip("\n"),
            ts=self.at(off, *hm), url=f"/Users/maya/Desktop/{name}", meta={"width": size[0], "height": size[1]}))


def build(now: float | None = None) -> list[store.Item]:
    from . import chats, life, mail
    b = Builder(now)
    mail.build(b)
    chats.build(b)
    life.build(b)
    return b.items
