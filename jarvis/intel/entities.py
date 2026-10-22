"""People (and their organisations) in your life, and the facts about *you* used to fill forms.

    update_entities() -> int     rebuild person/org entities + mentions from the whole KB
    infer_profile() -> dict      store.set_profile(k, v, source="inferred") for what it can tell;
                                 user-entered values always win (store enforces it). Returns what it inferred.

People come from email authors/recipients ("Name <addr>"), calendar attendees and Messages chats
(title + handles, "Name:" lines). Identifiers that co-occur are merged (a name with an address, a
chat name with its phone handle), so "Nina Shah" on Messages and nina@… in Mail are one person.
Entity key: the most-used email address (lowercased), else the normalised name, else the handle.

Person meta: {emails, handles, names, count, channels: {email, message, event, ...}, from_count
(items they wrote), to_count (your mail/messages to them), first_seen, last_item_id, last_item_title,
title?, org?, next_event?: {item_id, title, ts}}. `last_seen` = latest item at or before now.
Automated senders (no-reply@, receipts@, newsletters you never wrote to) are not people.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from email.utils import parseaddr

from .. import config, db, store
from . import dates as D

CONSUMER = {"gmail.com", "googlemail.com", "icloud.com", "me.com", "mac.com", "yahoo.com", "outlook.com",
            "hotmail.com", "live.com", "aol.com", "proton.me", "protonmail.com", "fastmail.com", "hey.com"}
AUTOMATED_LOCAL = re.compile(
    r"no-?reply|do-?not-?reply|noreply|notification|notify|alert|mailer|bounce|digest|newsletter|^news$|marketing|promo"
    r"|receipt|billing|^support$|^help$|^info$|^hello$|^hi$|^team$|auto-?confirm|^updates?$|^accounts?$|^members?$"
    r"|tickets|reservations|frontdesk|customerservice|^service$|^orders?$|shipment|confirm|^discover$|automated"
    r"|^messages|^reply$|^dse|^sales$|^contact$|^admin$|^postmaster$|^feedback$|^brief$|^mail$", re.I)
BULK_DOMAINS = re.compile(r"substack\.com|mailchimp|sendgrid|mcsv\.net|list-manage|hubspot|klaviyo|beehiiv|"
                          r"docusign\.net|amazonses|mandrillapp|resource\.calendar\.google\.com|group\.calendar\.google"
                          r"|calendar-notification|@(?:[\w-]+\.)*(?:news|email|mail|notices|notifications|e|t|em|info)\.[\w-]+\.\w+$", re.I)
ORG_WORDS = re.compile(r"\b(?:inc|llc|ltd|team|airlines?|air lines|hotel|bank|podcast|newsletter|daily|weekly|digest|"
                       r"news|support|billing|receipts?|store|shop|co-?op|club|climbing|summit|the|via|app|hq|"
                       r"official|notifications?|alerts?|service|services|group|labs|media|studio)\b", re.I)


def _norm_name(n: str) -> str:
    n = re.sub(r"\s+", " ", re.sub(r"[^\w\s'.-]", " ", n or "")).strip().lower()
    return n.strip(" .'-")


def looks_like_person(name: str) -> bool:
    n = (name or "").strip()
    if not n or "@" in n or ORG_WORDS.search(n) or re.search(r"\d", n):
        return False
    toks = n.split()
    return 1 <= len(toks) <= 4 and all(re.fullmatch(r"[A-ZÀ-Ý][\w'’.-]*", t) for t in toks)


def _split_addr(a: str) -> tuple[str, str]:
    name, email = parseaddr(a or "")
    name = (name or "").strip().strip('"')
    via = re.split(r"\s+via\s+", name, flags=re.I)
    if len(via) > 1:            # "Karen Liu via Docusign <dse@docusign.net>": the person, not the address
        return via[0].strip(), ""
    return name, (email or "").strip().lower()


def _me() -> tuple[set[str], set[str]]:
    addrs: set[str] = set()
    names: Counter = Counter()
    for r in store.rows("SELECT author, meta FROM items WHERE kind='email' AND json_extract(meta,'$.from_me')=1"):
        n, a = _split_addr(r["author"])
        if a:
            addrs.add(a)
        if n:
            names[_norm_name(n)] += 1
        acct = (r.get("meta") or {}).get("account")
        if acct and "@" in str(acct):
            addrs.add(str(acct).lower())
    for r in store.rows("SELECT DISTINCT json_extract(meta,'$.account') a FROM items WHERE kind='email'"):
        if r["a"] and "@" in str(r["a"]):       # the mailbox account a message arrived in is ours
            addrs.add(str(r["a"]).lower())
    for k, v in store.profile().items():
        if "email" in k and "@" in (v or ""):
            addrs.add(v.lower().strip())
        if k == "name" and v:
            names[_norm_name(v)] += 100
    return addrs, ({n for n, _ in names.most_common(2)} | {"me"})


class _UF:
    def __init__(self) -> None:
        self.p: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _signature_title(body: str, name: str) -> str | None:
    """The line under someone's name in their own sign-off: 'VP Operations, Northwind Health'."""
    if not name or " " not in name:
        return None
    lines = [ln.strip() for ln in (body or "").splitlines()]
    for i, ln in enumerate(lines):
        if ln.lower() == name.lower() and i + 1 < len(lines):
            nxt = lines[i + 1]
            if nxt and len(nxt) <= 70 and not re.search(r"@|https?://|\d{3}.\d{3}.\d{4}", nxt) and not nxt.startswith(">"):
                return nxt
    return None


def update_entities() -> int:
    my_addrs, my_names = _me()
    uf = _UF()
    obs: list[tuple[int, float, str, str, str]] = []   # (item_id, ts, kind, node, role)
    names_of: dict[str, Counter] = defaultdict(Counter)
    addr_stats: dict[str, Counter] = defaultdict(Counter)
    titles: dict[str, str] = {}
    items = store.rows("SELECT id, kind, title, body, author, participants, ts, meta FROM items")
    by_id = {it["id"]: it for it in items}

    raw: list[tuple[dict, str, str, str, str]] = []
    addr_names: dict[str, Counter] = defaultdict(Counter)

    def add(it, name: str, email: str, role: str, handle: str = "") -> None:
        raw.append((it, name or "", email or "", role, handle or ""))
        if email and name:
            addr_names[email][name.strip()] += 1

    def resolve(it, name: str, email: str, role: str, handle: str) -> None:
        """Turn one sighting (some mix of name / address / handle) into merged identity nodes."""
        if email and email in my_addrs:
            return
        if email and not person_addr(email):
            return
        nn = _norm_name(name)
        if nn in my_names:
            if not email and not handle:
                return
            name, nn = "", ""
        nodes = []
        if email:
            nodes.append("e:" + email)
        if handle:
            nodes.append("h:" + handle)
        # names merge identities only when they are full names (or a Messages contact name)
        if nn and ((role == "chat" and name.strip()) or (" " in nn and looks_like_person(name))):
            nodes.append("n:" + nn)
        if not nodes:
            return
        for n in nodes[1:]:
            uf.union(nodes[0], n)
        if name:
            for n in nodes:
                names_of[n][name.strip()] += 1
        obs.append((it["id"], it["ts"], it["kind"], nodes[0], role))

    for it in items:
        meta = it.get("meta") or {}
        kind = it["kind"]
        if kind == "email":
            from_me = bool(meta.get("from_me"))
            body = it.get("body") or ""
            bulk = bool(re.search(r"unsubscribe", body, re.I))
            an, aa = _split_addr(it.get("author"))
            if aa:
                addr_stats[aa]["from"] += 1
                addr_stats[aa]["bulk"] += bulk
                if BULK_DOMAINS.search(aa):
                    addr_stats[aa]["bulk"] += 1
                if an and aa not in titles:
                    t = _signature_title(body, an)
                    if t:
                        titles[aa] = t
            if not from_me:
                add(it, an, aa, "author")
            for a in (meta.get("to") or []) + (meta.get("cc") or []):
                n, e = _split_addr(a)
                if e and from_me:
                    addr_stats[e]["to_from_me"] += 1
                add(it, n, e, "to_me" if from_me else "recipient")
        elif kind == "event":
            for a in meta.get("attendees") or []:
                if not isinstance(a, dict):
                    continue
                e = (a.get("email") or "").lower().strip()
                if e:
                    addr_stats[e]["attendee"] += 1
                add(it, a.get("name") or "", e, "attendee")
        elif kind == "message":
            handles = meta.get("handles") or it.get("participants") or []
            title = it.get("title") or meta.get("chat") or ""
            group = meta.get("group") or len(handles) > 1
            if not group and handles:
                add(it, title, "", "chat", handle=str(handles[0]))
            else:
                speakers = {ln.split(":", 1)[0].strip() for ln in (it.get("body") or "").splitlines() if ":" in ln}
                for sp in speakers - {"Me"}:
                    if looks_like_person(sp):
                        add(it, sp, "", "chat")

    # which addresses are real people
    def person_addr(e: str) -> bool:
        st = addr_stats.get(e, Counter())
        nm = addr_names.get(e)
        best = nm.most_common(1)[0][0] if nm else ""
        full_name = " " in best.strip() and looks_like_person(best)
        if AUTOMATED_LOCAL.search(e.split("@")[0]) or BULK_DOMAINS.search(e):
            return bool(st["to_from_me"] and full_name)
        if st["to_from_me"] or st["attendee"]:
            return not best or looks_like_person(best)
        return full_name and st["bulk"] < max(1, st["from"])

    for args in raw:
        resolve(*args)
    comp_items: dict[str, dict[int, set]] = defaultdict(lambda: defaultdict(set))
    for item_id, _ts, _kind, node, role in obs:
        comp_items[uf.find(node)][item_id].add(role)

    groups: dict[str, list[str]] = defaultdict(list)
    for n in list(uf.p):
        groups[uf.find(n)].append(n)

    now = config.now()
    out: dict[str, dict] = {}
    for root, members in groups.items():
        its = comp_items.get(root)
        if not its:
            continue
        emails = [m[2:] for m in members if m.startswith("e:")]
        handles = [m[2:] for m in members if m.startswith("h:")]
        names = Counter()
        for m in members:
            names.update(names_of.get(m, Counter()))
        email_rank = sorted(emails, key=lambda e: -(addr_stats[e]["from"] + addr_stats[e]["to_from_me"] + addr_stats[e]["attendee"]))
        name_rank = sorted(names.items(), key=lambda kv: (-(" " in kv[0]), -kv[1], -len(kv[0])))
        name = name_rank[0][0] if name_rank else (email_rank[0] if email_rank else handles[0] if handles else "")
        if not name:
            continue
        key = email_rank[0] if email_rank else (_norm_name(name) if any(m.startswith("n:") for m in members) else
                                                 (handles[0] if handles else _norm_name(name)))
        ids = sorted(its)
        rows = [by_id[i] for i in ids]
        past = [r for r in rows if r["ts"] <= now]
        last = max(past, key=lambda r: r["ts"]) if past else min(rows, key=lambda r: r["ts"])
        future_events = sorted((r for r in rows if r["kind"] == "event" and r["ts"] > now), key=lambda r: r["ts"])
        channels = Counter(r["kind"] for r in rows)
        meta = {"emails": email_rank, "handles": handles, "names": [n for n, _ in name_rank[:4]],
                "count": len(ids), "channels": dict(channels),
                "from_count": sum(1 for i in ids if "author" in its[i] or "chat" in its[i]),
                "to_count": sum(1 for i in ids if "to_me" in its[i] or
                                ("chat" in its[i] and (by_id[i].get("meta") or {}).get("from_me"))),
                "first_seen": min(r["ts"] for r in rows), "last_item_id": last["id"], "last_item_title": last["title"]}
        for e in email_rank:
            if e in titles:
                meta["title"] = titles[e]
                if "," in titles[e]:
                    meta["org"] = titles[e].rsplit(",", 1)[1].strip()
                elif not re.search(r"\b(?:VP|Director|Head|Manager|Lead|Partner|Engineer|CEO|CTO|Founder)\b", titles[e]):
                    meta["org"] = titles[e]
                break
        if "org" not in meta:
            dom = next((e.split("@")[-1] for e in email_rank if e.split("@")[-1] not in CONSUMER), None)
            if dom:
                meta["org_domain"] = dom
        if future_events:
            ev = future_events[0]
            meta["next_event"] = {"item_id": ev["id"], "title": ev["title"], "ts": ev["ts"]}
        out[key] = {"kind": "person", "name": name, "meta": meta, "last_seen": last["ts"], "items": set(ids)}

    # body mentions of full names ("Sam Whitfield" in a note) via FTS
    for ent in out.values():
        nm = ent["name"]
        if " " not in nm or not looks_like_person(nm):
            continue
        try:
            hits = store.rows("SELECT rowid AS id FROM items_fts WHERE items_fts MATCH ?", ('"' + nm.replace('"', "") + '"',))
        except Exception:  # noqa: BLE001
            hits = []
        extra = {h["id"] for h in hits} - ent["items"]
        if extra:
            ent["items"] |= extra
            ent["meta"]["mentioned_in"] = len(extra)

    # organisations from signatures / work domains
    orgs: dict[str, dict] = {}
    for ent in out.values():
        org = ent["meta"].get("org")
        if org:
            ok = "org:" + _norm_name(org)
            o = orgs.setdefault(ok, {"kind": "org", "name": org, "meta": {"people": [], "domains": []},
                                     "last_seen": ent["last_seen"], "items": set()})
            o["meta"]["people"].append(ent["name"])
            for e in ent["meta"]["emails"]:
                d = e.split("@")[-1]
                if d not in CONSUMER and d not in o["meta"]["domains"]:
                    o["meta"]["domains"].append(d)
            o["items"] |= ent["items"]
            o["last_seen"] = max(o["last_seen"], ent["last_seen"])
    out.update(orgs)
    return _write(out)


def _write(ents: dict[str, dict]) -> int:
    conn = db.get()
    existing = {r["key"]: r["id"] for r in store.rows("SELECT id, key FROM entities WHERE kind IN ('person','org')")}
    for stale in set(existing) - set(ents):
        conn.execute("DELETE FROM entities WHERE id=?", (existing[stale],))
    valid = {r["id"] for r in store.rows("SELECT id FROM items")}
    for key, e in ents.items():
        meta = json.dumps(e["meta"], default=str)
        if key in existing:
            eid = existing[key]
            conn.execute("UPDATE entities SET kind=?, name=?, meta=?, last_seen=? WHERE id=?",
                         (e["kind"], e["name"], meta, e["last_seen"], eid))
            conn.execute("DELETE FROM mentions WHERE entity_id=?", (eid,))
        else:
            row = conn.execute("SELECT id FROM entities WHERE key=?", (key,)).fetchone()
            if row:  # same key under another kind (project/place written elsewhere): leave it alone
                continue
            eid = conn.execute("INSERT INTO entities(kind, name, key, meta, last_seen) VALUES(?,?,?,?,?)",
                               (e["kind"], e["name"], key, meta, e["last_seen"])).lastrowid
        conn.executemany("INSERT OR IGNORE INTO mentions(entity_id, item_id) VALUES(?,?)",
                         [(eid, i) for i in e["items"] if i in valid])
    conn.commit()
    return len(ents)


# ---------------------------------------------------------------- profile

US_STATES = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND "
                "OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())
RE_ADDRESS = re.compile(
    r"(?P<l1>\d{1,6}\s+[A-Za-z0-9 .'’-]+?\b(?:St|Street|Ave|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Way|Pl|Place"
    r"|Ct|Court|Broadway|Pkwy|Parkway|Ter|Terrace|Cir|Circle|Hwy)\b\.?)"
    r"(?:,?\s*(?P<l2>(?:Apt|Apartment|Unit|Suite|Ste|Fl|Floor|#)\.?\s*[\w-]+))?"
    r",\s*(?P<city>[A-Za-z][A-Za-z .'-]+?),\s*(?P<state>[A-Z]{2})\s+(?P<zip>\d{5}(?:-\d{4})?)")
RE_PHONE = re.compile(r"(?<![\d+])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}(?!\d)")
SENSITIVE = re.compile(r"passport (?:no|number|#)|ssn|social security|password|\bpin\b|card|cvv|account (?:no|number|#)"
                       r"|routing|wi-?fi|security code|login", re.I)
LABELS = [
    (r"(?:home |mailing |street |my )?address", "address"),
    (r"cell(?: phone)?|mobile(?: phone)?|phone(?: number)?|tel", "phone"),
    (r"dob|date of birth|birth ?date|birthday", "date_of_birth"),
    (r"(?:united )?mileage ?plus(?: #| number| no\.?)?", "united_mileageplus"),
    (r"(?:southwest )?rapid rewards(?: #| number| no\.?)?", "southwest_rapid_rewards"),
    (r"(?:delta )?sky ?miles(?: #| number)?", "delta_skymiles"),
    (r"(?:american )?aadvantage(?: #| number)?", "american_aadvantage"),
    (r"(?:alaska )?mileage plan(?: #| number)?", "alaska_mileage_plan"),
    (r"known traveler(?:'s)?(?: number| #| no\.?)?|ktn|global entry(?: #| number)?|tsa pre-?check(?: #| number)?",
     "known_traveler_number"),
    (r"passport (?:expires|expiry|expiration)(?: date)?", "passport_expiry"),
    (r"emergency contact", "emergency_contact"),
    (r"t-?shirt size|shirt size", "shirt_size"),
    (r"dietary(?: restrictions)?|diet", "dietary"),
]


def _parse_address(s: str) -> dict | None:
    m = RE_ADDRESS.search(s or "")
    if not m:
        return None
    parts = {"address_line1": m.group("l1").strip(), "city": m.group("city").strip(), "state": m.group("state"),
             "zip": m.group("zip")}
    if m.group("l2"):
        parts["address_line2"] = m.group("l2").strip()
    parts["address"] = ", ".join(p for p in (parts["address_line1"], parts.get("address_line2"), parts["city"]) if p) \
        + f", {parts['state']} {parts['zip']}"
    if parts["state"] in US_STATES:
        parts["country"] = "United States"
    return parts


def _label_facts(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in (text or "").splitlines():
        m = re.match(r"^\s*[-•*]?\s*([A-Za-z][A-Za-z0-9 '#./()-]{1,40}?)\s*[:=–—]\s*(.+?)\s*$", ln)
        if not m:
            continue
        label, value = m.group(1).strip(), m.group(2).strip()
        if SENSITIVE.search(label):
            continue
        for rx, key in LABELS:
            if re.fullmatch(rx, label, re.I):
                if key == "date_of_birth":
                    ds = [d for d in D.find_dates(value, relative=False) if d.explicit_year]
                    value = ds[0].date.isoformat() if ds else value
                out.setdefault(key, value)
                break
    return out


def _uses_real_messages() -> bool:
    """Contacts is read alongside the Messages connector (never for the demo persona or tests)."""
    return bool(store.one("SELECT 1 x FROM items WHERE source='messages' LIMIT 1"))


def me_card_facts(addressbook_dir=None) -> dict[str, str]:
    """Profile facts from the macOS Contacts "My Card" (read-only)."""
    from ..connectors.messages import me_card
    try:
        c = me_card(addressbook_dir)
    except Exception:  # noqa: BLE001
        c = None
    if not c:
        return {}
    f: dict[str, str] = {}
    if c.get("first_name"):
        f["first_name"] = c["first_name"]
    if c.get("last_name"):
        f["last_name"] = c["last_name"]
    if c.get("first_name") and c.get("last_name"):
        f["name"] = c.get("name") or f"{c['first_name']} {c['last_name']}"
    if c.get("nickname"):
        f["nickname"] = c["nickname"]
    if c.get("organization"):
        f["company"] = c["organization"]
    if c.get("job_title"):
        f["job_title"] = c["job_title"]
    if c.get("phones"):
        f["phone"] = c["phones"][0]
    if c.get("emails"):
        f["email"] = c["emails"][0]
        pers = [e for e in c["emails"] if e.split("@")[-1] in CONSUMER]
        work = [e for e in c["emails"] if e.split("@")[-1] not in CONSUMER]
        if pers:
            f["personal_email"] = pers[0]
        if work:
            f["work_email"] = work[0]
    a = c.get("address") or {}
    if a.get("street") and a.get("city"):
        street = re.sub(r"\s*\n\s*", ", ", a["street"])
        f["address_line1"] = street.split(", ")[0]
        if ", " in street:
            f["address_line2"] = street.split(", ", 1)[1]
        f["city"] = a["city"]
        if a.get("state"):
            f["state"] = a["state"]
        if a.get("zip"):
            f["zip"] = a["zip"]
        if a.get("country"):
            f["country"] = a["country"]
        f["address"] = ", ".join(x for x in (street, a["city"]) if x) + \
            (f", {a['state']}" if a.get("state") else "") + (f" {a['zip']}" if a.get("zip") else "")
    if c.get("birthday"):
        f["date_of_birth"] = c["birthday"]
    return f


_ADDRESS_RX = re.compile(r"^(?:hey|hi|hello|hiya|yo|ok|okay|thanks|thank you|ty|thx|bye|morning|good morning|night|"
                         r"goodnight|good night|happy birthday|hbd|congrats|love you|miss you|sorry)[\s,!]+"
                         r"([A-Za-z][a-z]{1,15})\b(?=\s*[!.,?]*\s*(?:$|[,!.]))", re.I)
_NOT_NAMES = {"bro", "bruh", "man", "dude", "guys", "girl", "babe", "baby", "boo", "love", "mom", "dad", "mum", "sis",
              "bestie", "king", "queen", "sir", "fam", "all", "everyone", "there", "again", "so", "too", "lol", "u",
              "you", "ya", "y'all", "yall", "for", "a", "the", "and", "much", "lots", "man", "g", "homie", "buddy",
              "pal", "mate", "chief", "boss", "son", "kid", "honey", "sweetie", "darling", "jk", "gang", "ok", "okay"}


def messages_name_facts(first_hint: str | None = None) -> dict[str, str]:
    """Your name from Messages: the contact name on a chat with yourself, else how several different
    people greet you ("hey Sam", "thanks Sam") — only when it's unambiguous."""
    from . import conversations as C
    f: dict[str, str] = {}
    hs, names = C.self_chat_handles()
    phones = [h for h in hs if "@" not in h and len(re.sub(r"\D", "", h)) >= 10]
    emails = [h.lower() for h in hs if "@" in h]
    if phones:
        f["phone"] = sorted(phones)[0]
    if emails:
        f["email"] = sorted(emails)[0]
    full = [n for n in names if looks_like_person(n) and " " in n]
    if full:
        best = Counter(full).most_common(1)[0][0]
        if not first_hint or best.split()[0].lower() == first_hint.lower():
            f["name"] = best
            f["first_name"], f["last_name"] = best.split()[0], best.split()[-1]
            return f
    if first_hint:
        return f
    by_name: dict[str, set] = defaultdict(set)
    contacts = set()
    for t in C.threads(days=365).values():
        contacts |= {w.lower() for w in re.findall(r"[A-Za-z]+", t.title or "")}
        if t.group:
            continue
        for ln in t.other_lines():
            m = _ADDRESS_RX.match(ln.text.strip())
            if m:
                w = m.group(1).lower()
                if w not in _NOT_NAMES and len(w) >= 2:
                    by_name[w].add(t.key)
    ranked = sorted(((len(v), k) for k, v in by_name.items() if k not in contacts), reverse=True)
    if ranked and ranked[0][0] >= 3 and (len(ranked) == 1 or ranked[0][0] >= 2 * ranked[1][0]):
        f["first_name"] = ranked[0][1].capitalize()
    return f


def infer_profile(addressbook_dir=None) -> dict:
    sent = store.rows("SELECT author, body, meta, participants FROM items WHERE kind='email' "
                      "AND json_extract(meta,'$.from_me')=1")
    facts: dict[str, str] = {}
    addr_count: Counter = Counter()
    name_count: Counter = Counter()
    phones: Counter = Counter()
    sig_lines: Counter = Counter()
    for r in sent:
        n, a = _split_addr(r["author"])
        if a:
            addr_count[a] += 1
        if n and looks_like_person(n):
            name_count[n] += 1
    name = name_count.most_common(1)[0][0] if name_count else None
    if not name:  # calendar owner: the attendee whose address is one of ours
        mine = set(addr_count)
        for r in store.rows("SELECT meta FROM items WHERE kind='event' LIMIT 500"):
            for a in (r.get("meta") or {}).get("attendees") or []:
                if isinstance(a, dict) and (a.get("email") or "").lower() in mine and looks_like_person(a.get("name") or ""):
                    name_count[a["name"]] += 1
        name = name_count.most_common(1)[0][0] if name_count else None
    if name:
        facts["name"] = name
        toks = name.split()
        if len(toks) >= 2:
            facts["first_name"], facts["last_name"] = toks[0], toks[-1]
    if addr_count:
        facts["email"] = addr_count.most_common(1)[0][0]
        work = [a for a, _ in addr_count.most_common() if a.split("@")[-1] not in CONSUMER]
        pers = [a for a, _ in addr_count.most_common() if a.split("@")[-1] in CONSUMER]
        if work:
            facts["work_email"] = work[0]
        if pers:
            facts["personal_email"] = pers[0]
    else:  # no sent mail: the calendar's account name
        cals = Counter(str((r.get("meta") or {}).get("calendar") or "") for r in
                       store.rows("SELECT meta FROM items WHERE kind='event' LIMIT 500"))
        for c, _ in cals.most_common():
            if "@" in c:
                facts["email"] = c.lower()
                break

    # signature blocks in sent mail: "Maya Chen | Head of Product, Tessellate" / phone
    for r in sent:
        body = r.get("body") or ""
        own = re.split(r"\n\s*On .{6,120}wrote:\s*\n", body)[0]
        tail = "\n".join(own.strip().splitlines()[-6:])
        for p in RE_PHONE.findall(tail):
            phones[p.strip()] += 1
        if name:
            for ln in tail.splitlines():
                ln = ln.strip()
                if ln.lower().startswith(name.lower()) and len(ln) > len(name) + 3:
                    sig_lines[ln[len(name):].strip(" |·,–—-")] += 1
    if sig_lines:
        line = sig_lines.most_common(1)[0][0]
        line = re.split(r"\s+[|·]\s+", line)[0]
        if "," in line:
            title, company = line.rsplit(",", 1)
            facts["job_title"], facts["company"] = title.strip(), company.strip()
        elif re.search(r"\bat\b", line):
            title, company = re.split(r"\s+at\s+", line, maxsplit=1)
            facts["job_title"], facts["company"] = title.strip(), company.strip()

    # labelled facts in personal notes ("Address: …", "Cell: …", "MileagePlus: …")
    labelled: dict[str, str] = {}
    for r in store.rows("SELECT title, body FROM items WHERE kind='note' ORDER BY ts DESC"):
        lf = _label_facts(r.get("body") or "")
        personal = re.search(r"personal|my info|about me|\bme\b|my details|\bids?\b|numbers|info", r.get("title") or "", re.I)
        if personal or len(lf) >= 3:
            for k, v in lf.items():
                labelled.setdefault(k, v)
    if "phone" in labelled:
        facts["phone"] = labelled.pop("phone")
    elif phones:
        facts["phone"] = phones.most_common(1)[0][0]
    addr = _parse_address(labelled.pop("address", "") or "")
    if not addr and name:
        # "Ship to: Maya Chen, 2741 Grand Ave …" in order confirmations
        for r in store.rows("SELECT body FROM items WHERE kind='email' AND body LIKE ? LIMIT 50", (f"%{name}%",)):
            m = re.search(rf"(?:ship(?:ping)? to|deliver(?:y|ing)? to|billing address)\s*:?\s*{re.escape(name)},?\s*([^\n]+)",
                          r["body"], re.I)
            if m:
                addr = _parse_address(m.group(1))
                if addr:
                    break
    if addr:
        facts.update(addr)
    facts.update({k: v for k, v in labelled.items() if v})

    # Contacts "My Card" and Messages — for people who text more than they email
    card = me_card_facts(addressbook_dir) if (addressbook_dir is not None or _uses_real_messages()) else {}
    if card:
        if card.get("name") or not facts.get("name"):
            for k in ("name", "first_name", "last_name"):
                if card.get(k):
                    facts[k] = card[k]
        if facts.get("name") and card.get("first_name") and not card.get("last_name") \
                and facts["name"].split()[0].lower() != card["first_name"].lower():
            facts.pop("name", None)
            facts.pop("last_name", None)
        for k, v in card.items():
            if k in ("name", "first_name", "last_name"):
                continue
            if k == "email" and facts.get("email"):
                continue    # the address you actually send from wins
            if k.startswith("address") or k in ("city", "state", "zip", "country"):
                facts[k] = v       # your own card beats an address seen in an order confirmation
                continue
            facts.setdefault(k, v)
    if _uses_real_messages() or addressbook_dir is not None:
        try:
            mf = messages_name_facts(facts.get("first_name"))
        except Exception:  # noqa: BLE001
            mf = {}
        for k, v in mf.items():
            if k in ("name", "last_name") and facts.get("name"):
                continue
            facts.setdefault(k, v)
    if facts.get("name") and not facts.get("first_name"):
        facts["first_name"] = facts["name"].split()[0]

    for k, v in facts.items():
        if v:
            store.set_profile(k, str(v), source="inferred")
    return facts
