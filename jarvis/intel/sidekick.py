"""Sidekick: detectors that turn the knowledge base into cards worth your attention.

    run_detectors(progress=None, llm=True) -> [card ids created/refreshed]

Card kinds: subscription, meeting_prep, travel, expense, task, digest (see docs/DESIGN.md), and
reply — someone is waiting on an answer from you in Messages (body_md carries a suggested reply in
your voice, drafted overnight by draft_replies(); actions: "Reply in Messages" → sms:<handle>, "Got it").
Dedupe keys are stable across runs, so re-running refreshes cards instead of duplicating
them, and a card the user dismissed stays dismissed (store.upsert_card keeps the status).
Cards whose underlying thing is over (renewal passed, meeting held, trip done, report
filed) — or that a detector no longer produces — are marked done.
"""
from __future__ import annotations

import hashlib
import re
import traceback
from datetime import date, timedelta
from typing import Callable
from urllib.parse import quote_plus

from .. import config, store
from . import conversations, dates, prep, schedule

DAY = 86400
MEETING_HORIZON_H = 36
SUB_WINDOW_DAYS = 14
UNUSED_DAYS = 60
TASK_SOON_DAYS = 3
TASK_OVERDUE_DAYS = 14


def _h(text: str) -> str:
    return hashlib.sha1(text.strip().lower().encode()).hexdigest()[:10]


def _norm_service(s: str) -> str:
    s = re.sub(r"\b(inc|llc|ltd|plus|premium|subscription|membership)\b\.?", "", (s or "").lower())
    return re.sub(r"[^a-z0-9]+", "", s) or (s or "").lower()


def _amount(v) -> float | None:
    try:
        return float(str(v).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


PERIOD_ABBR = {"monthly": "/mo", "yearly": "/yr", "annual": "/yr", "annually": "/yr", "weekly": "/wk"}


# ---------------------------------------------------------------- subscriptions

def _mentions_elsewhere(service: str, exclude_items: set[int], since: float) -> int:
    """Items in the last ~60 days that mention the service, apart from its own billing/marketing mail."""
    from .search import fts_query
    expr = fts_query(service)
    if not expr:
        return 0
    token = re.sub(r"[^a-z0-9]", "", service.lower())
    try:
        rows = store.rows("SELECT i.id, i.author, i.kind FROM items_fts JOIN items i ON i.id=items_fts.rowid"
                          " WHERE items_fts MATCH ? AND i.ts>=?", (expr, since))
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for r in rows:
        if r["id"] in exclude_items:
            continue
        if r["kind"] == "email" and token and token in re.sub(r"[^a-z0-9]", "", (r.get("author") or "").lower()):
            continue  # the service writing to you isn't you using it
        n += 1
    return n


def detect_subscriptions() -> list[dict]:
    today = dates.today()
    t0 = dates.day_start(today)
    all_subs = store.extractions("subscription")
    by_service: dict[str, list[dict]] = {}
    for x in all_subs:
        d = x["data"] if isinstance(x["data"], dict) else {}
        if not d.get("service"):
            continue
        by_service.setdefault(_norm_service(d["service"]), []).append(x)
    out = []
    for key, xs in by_service.items():
        items = {x["item_id"]: store.get_item(x["item_id"]) for x in xs}
        def item_ts(x):
            it = items.get(x["item_id"])
            return it["ts"] if it else (x["ts"] or 0)
        upcoming = [x for x in xs if (rd := dates.parse_date(x["data"].get("renews_on")))
                    and 0 <= (rd - today).days <= SUB_WINDOW_DAYS]
        if not upcoming:
            continue
        cur = max(upcoming, key=lambda x: (item_ts(x), x["id"]))  # the most recent notice wins
        d = dict(cur["data"])
        for x in sorted(xs, key=item_ts):   # fill missing fields from other notices
            for f, v in x["data"].items():
                if d.get(f) in (None, "") and v not in (None, ""):
                    d[f] = v
        renews = dates.parse_date(d["renews_on"])
        amount = _amount(d.get("amount"))
        # price went up versus an earlier notice (or the extractor recorded the old price)
        prev = _amount(d.get("previous_amount") or d.get("old_amount") or d.get("prior_amount"))
        if prev is None:
            earlier = [_amount(x["data"].get("amount")) for x in xs
                       if item_ts(x) < item_ts(cur) and _amount(x["data"].get("amount")) is not None]
            earlier = [e for e in earlier if e is not None and amount is not None and abs(e - amount) > 0.004]
            prev = earlier[-1] if earlier else None
        increased = amount is not None and prev is not None and amount > prev + 0.004
        # looks unused: no other mention in ~60 days (or the extractor saw an old last_used)
        last_used = dates.parse_date(d.get("last_used"))
        if last_used:
            unused = (today - last_used).days >= UNUSED_DAYS
        else:
            unused = _mentions_elsewhere(d["service"], set(items), t0 - UNUSED_DAYS * DAY) == 0
        days = (renews - today).days
        price = prep.money(amount, d.get("currency")) + PERIOD_ABBR.get(str(d.get("period") or "").lower(), "") \
            if amount is not None else ""
        when = dates.fmt_day(renews)
        title = f"{d['service']} renews {when}" + (f" — {price}" if price else "")
        why = []
        if increased:
            why.append(f"price going up from {prep.money(prev, d.get('currency'))}")
        if unused:
            why.append("you don't seem to use it" + (f" (last used {dates.short_date(last_used)})" if last_used else
                                                     " — no sign of it in the last 60 days"))
        summary = f"Renews {when}" + (f" ({dates.short_date(renews)})" if when != dates.short_date(renews) else "") \
            + (f" for {price}" if price else "") + "."
        if why:
            summary += " " + "; ".join(w[0].upper() + w[1:] for w in why) + "."
        body = [f"**{d['service']}**" + (f" — {price}" if price else ""),
                f"- Renews: {dates.short_date(renews)} ({when})"]
        if increased:
            body.append(f"- Price change: {prep.money(prev, d.get('currency'))} → {prep.money(amount, d.get('currency'))}")
        if unused:
            body.append("- Usage: " + ("last used " + dates.short_date(last_used) if last_used
                                       else "no other mention in your mail, messages or notes in 60 days"))
        if d.get("manage_url"):
            body.append(f"- Manage: {d['manage_url']}")
        params = {"service": d["service"], "manage_url": d.get("manage_url")}
        actions = [{"label": "Cancel for me", "type": "task",
                    "task": {"kind": "cancel_subscription", "title": f"Cancel {d['service']}",
                             "params": {k: v for k, v in params.items() if v}}},
                   {"label": "Keep", "type": "dismiss"}]
        out.append({"kind": "subscription", "dedupe_key": f"sub:{key}:{renews.isoformat()}", "title": title,
                    "summary": summary, "body_md": "\n".join(body), "actions": actions,
                    "sources": sorted(items), "due_ts": dates.day_start(renews),
                    "priority": 1 if (days <= 3 or increased or unused) else 2})
    return out


# ---------------------------------------------------------------- meeting prep

def detect_meetings(llm: bool = True) -> list[dict]:
    now = config.now()
    mine = prep.my_addresses()
    doms = prep.my_domains(mine)
    out = []
    for ev in store.items_between(now, now + MEETING_HORIZON_H * 3600, ["event"]):
        meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
        if meta.get("all_day"):
            continue
        people = [p for p in prep.attendees(ev) if not (p.get("email") and p["email"] in mine)]
        external = [p for p in people if prep.is_external(p.get("email"), mine, doms)]
        names = [p.get("name") or "" for p in prep.attendees(ev)] + [store.profile().get("name") or ""]
        named = [] if people else [{"name": e["name"], "email": None} for e in schedule.people_in_title(ev)]
        if not external and not named and (prep.is_trivial_topic(ev["title"], names) or not people):
            continue
        people = people or named
        md = prep.prepare_meeting(ev["id"], llm=llm)
        path = prep.write_brief(ev, md)
        start = dates.to_dt(ev["ts"])
        when = f"{dates.fmt_day(start.date())} {dates.fmt_time(start)}"
        names = [p["name"] for p in (external or people)][:3]
        orgs = sorted({p["email"].split("@")[1].split(".")[0].title() for p in external if p.get("email")
                       and p["email"].split("@")[1] not in prep.PUBLIC_DOMAINS})
        with_txt = ", ".join(names) + (f" ({', '.join(orgs)})" if orgs else "")
        summary = when[:1].upper() + when[1:] + (f" with {with_txt}" if with_txt else "") + \
            (f" · {meta['location']}" if meta.get("location") else "") + ". Brief ready."
        out.append({"kind": "meeting_prep", "dedupe_key": f"meeting:{ev['id']}",
                    "title": f"Prep: {ev['title']} ({when})", "summary": summary, "body_md": md,
                    "actions": [{"label": "Open brief", "type": "open", "url": str(path)},
                                {"label": "Ask about it", "type": "ask",
                                 "question": f"What should I know before “{ev['title']}”"
                                             + (f" with {', '.join(names)}" if names else "") + "?"}],
                    "sources": [ev["id"]], "due_ts": ev["ts"],
                    "priority": 1 if external and ev["ts"] - now <= 30 * 3600 else 2})
    return out


# ---------------------------------------------------------------- travel

def detect_travel() -> list[dict]:
    now = config.now()
    out = []
    for t in prep.trips():
        if t["end"].timestamp() < now or t["start"].timestamp() > now + 60 * DAY:
            continue
        it = prep.build_itinerary(t["key"])
        days_out = (t["start"].date() - dates.today()).days
        title = prep.trip_title(t)
        bits = []
        if t["flights"]:
            f = t["flights"][0]
            bits.append(f"{(f['data'].get('airline') or '').strip()} {f['data'].get('flight_number') or ''}".strip()
                        + f" departs {dates.fmt_day(f['start'].date())} {dates.fmt_time(f['start'])}")
        if t["hotels"]:
            bits.append(f"{t['hotels'][0]['data'].get('name') or 'hotel'} booked")
        summary = ("; ".join(bits) + ". " if bits else "") + (
            f"Missing: {'; '.join(g[0].lower() + g[1:] for g in t['gaps'])}." if t["gaps"] else "Everything's booked.")
        actions = [{"label": "Build itinerary", "type": "open", "url": it["path"]}]
        for a, b in t["missing_nights"][:1]:
            check_out = b + timedelta(days=1)
            dest = t["dest_label"]
            near = ""
            evs = [e for e in prep.trip_events(t) if isinstance(e.get("meta"), dict) and e["meta"].get("location")]
            if evs:
                near = f" Prefer somewhere near {evs[0]['meta']['location']}."
            notes = (f"Trip to {dest} ({title.split(', ', 1)[-1]}); the existing booking doesn't cover "
                     f"{dates.short_date(a)}{' – ' + dates.short_date(b) if b != a else ''}.{near}")
            actions.append({"label": "Find a hotel", "type": "task",
                            "task": {"kind": "book_travel", "title": f"Book a hotel in {dest}",
                                     "params": {"destination": dest, "check_in": a.isoformat(),
                                                "check_out": check_out.isoformat(),
                                                "url": ("https://www.booking.com/searchresults.html?ss="
                                                        f"{quote_plus(dest)}&checkin={a.isoformat()}"
                                                        f"&checkout={check_out.isoformat()}&group_adults=1"),
                                                "notes": notes}}})
        if any("ride" in g for g in t["gaps"]):
            actions.append({"label": "How do I get from the airport?", "type": "ask",
                            "question": f"How am I getting from the airport to my hotel in {t['dest_label']}?"})
        body = it["md"]
        out.append({"kind": "travel", "dedupe_key": t["key"], "title": title, "summary": summary, "body_md": body,
                    "actions": actions, "sources": t["item_ids"], "due_ts": t["end"].timestamp(),
                    "priority": 1 if (days_out <= 3 or (t["gaps"] and days_out <= 7)) else 2})
    return out


# ---------------------------------------------------------------- expenses

def detect_expenses() -> list[dict]:
    today = dates.today()
    pending = [r for r in prep.unreported_receipts(today - timedelta(days=120), today)]
    groups: dict[str, list[dict]] = {}
    for r in pending:
        groups.setdefault(r["data"].get("trip_key") or "", []).append(r)
    # receipts with no trip (a conference pass bought weeks ahead) go with a trip they lead up to
    loose = groups.pop("", [])
    for r in loose:
        home = None
        for key, rs in groups.items():
            lo, hi = rs[0]["rdate"] - timedelta(days=45), rs[-1]["rdate"] + timedelta(days=7)
            if lo <= r["rdate"] <= hi:
                home = key
                break
        groups.setdefault(home or "", []).append(r)
    for rs in groups.values():
        rs.sort(key=lambda r: r["rdate"])
    # one report per trip (receipts carry trip_key), plus one for everything else; a group whose
    # receipts were swept into an earlier, overlapping report simply has nothing left to compile
    for key, rs in sorted(groups.items(), key=lambda kv: kv[1][0]["rdate"]):
        if key:
            trip = prep.find_trip(key)
            if trip and trip["end"].timestamp() > config.now():
                continue  # still travelling: wait until the trip is over to compile it
        try:
            prep.build_expense_report(rs[0]["rdate"], rs[-1]["rdate"])
        except ValueError:
            pass
    out = []
    for t in store.rows("SELECT * FROM tasks WHERE kind='expense_report' AND status IN ('draft','awaiting_approval')"
                        " ORDER BY created_at"):
        p = t["params"] if isinstance(t["params"], dict) else {}
        if not p.get("receipt_ids") and not p.get("receipt_keys"):
            continue
        n = len(p.get("receipt_ids") or p.get("receipt_keys") or [])
        a, b = dates.parse_date(p.get("start")), dates.parse_date(p.get("end"))
        span = prep.date_span(a, b) if a and b else ""
        total = prep.money(p.get("total"), p.get("currency"))
        html_path = p.get("report_html") or next((x["path"] for x in t.get("artifacts") or []
                                                  if str(x.get("path", "")).endswith(".html")), None)
        actions = []
        if html_path:
            actions.append({"label": "Review report", "type": "open", "url": html_path, "task_id": t["id"]})
        actions.append({"label": "Not now", "type": "dismiss"})
        out.append({"kind": "expense", "dedupe_key": f"expense:task:{t['id']}",
                    "title": f"Expense report ready: {total} ({n} receipt{'s' * (n != 1)}{', ' + span if span else ''})",
                    "summary": (f"I compiled {n} business receipt{'s' * (n != 1)}{' from ' + span if span else ''} "
                                f"into a report ({total}). It's waiting for your approval in Tasks"
                                + (" — approving submits it." if p.get("submit_url") else
                                   "; no submit URL is set, so approving just files it as done.")),
                    "body_md": t.get("result") or "", "actions": actions,
                    "sources": sorted({int(k[0]) for k in p.get("receipt_keys") or []}),
                    "due_ts": None, "priority": 2})
    return out


# ---------------------------------------------------------------- commitments

TASK_MIN_CONFIDENCE = 0.35      # rule hits the model looked at and rejected sit at 0.3
TASK_MESSAGE_DAYS = 21          # promises made in texts older than this are stale
TASK_UNDATED_DAYS = 7           # an undated promise in a text stays up for a week
TASK_UNDATED_MAX = 5
TASK_TEXT_OVERDUE_DAYS = 2      # a casual promise in a text ("i'll bring it tmrw") goes stale fast


def detect_tasks() -> list[dict]:
    today = dates.today()
    now = config.now()
    out = []
    lo = dates.day_start(today - timedelta(days=TASK_OVERDUE_DAYS))
    hi = dates.day_start(today + timedelta(days=TASK_SOON_DAYS + 1))
    seen: set[str] = set()
    undated = 0
    rows = store.rows("SELECT x.*, i.ts its, i.kind ikind FROM extractions x JOIN items i ON i.id=x.item_id "
                      "WHERE x.kind='task' ORDER BY x.ts, i.ts DESC")
    rows.sort(key=lambda x: (x["ts"] is None, x["ts"] or 0, -(x["its"] or 0)))
    for x in rows:
        d = x["data"] if isinstance(x["data"], dict) else {}
        text = str(d.get("text") or "").strip()
        due = dates.parse_date(d.get("due")) or (dates.to_date(x["ts"]) if x.get("ts") else None)
        if not text or d.get("done") or str(d.get("owner", "me")).lower() not in ("me", "user", "i", ""):
            continue
        if float(x.get("confidence") or 0.5) < TASK_MIN_CONFIDENCE:
            continue
        texted = x.get("ikind") == "message"
        if texted and not (-3600 <= now - float(x["its"] or 0) <= TASK_MESSAGE_DAYS * DAY):
            continue
        if due is None:
            # a promise in a recent text with no date: still worth a nudge, for a week
            if not texted or now - float(x["its"] or 0) > TASK_UNDATED_DAYS * DAY or undated >= TASK_UNDATED_MAX:
                continue
            undated += 1
            ts = None
        else:
            ts = dates.day_start(due)
            if not (lo <= ts < hi):
                continue
            if texted and (today - due).days > TASK_TEXT_OVERDUE_DAYS:
                continue
        key = f"task:{x['item_id']}:{_h(text)}"
        if key in seen:
            continue
        seen.add(key)
        it = store.get_item(x["item_id"]) or {}
        days = (due - today).days if due else None
        if due is None:
            when = f"no date — you said it {dates.fmt_day(dates.to_date(x['its']))}"
        else:
            when = (f"overdue since {dates.fmt_day(due)}" if days < 0 else f"due {dates.fmt_day(due)}")
        to = d.get("from") or d.get("to") or ""
        if not to and it:
            to = prep.person_name(it.get("author")) if it.get("kind") == "email" and not (it.get("meta") or {}).get("from_me") \
                else (it.get("title") or "")
        summary = f"You said: “{text[:160]}”" + (f" — to {to}" if to else "") + f". {when[0].upper() + when[1:]}."
        actions = [{"label": "Remind me what I promised", "type": "ask",
                    "question": f"What exactly did I promise about “{text[:100]}”, to whom, and by when?"}]
        if it.get("url"):
            actions.append({"label": "Open the conversation", "type": "open", "url": it["url"]})
        actions.append({"label": "Done", "type": "dismiss"})
        out.append({"kind": "task", "dedupe_key": key, "title": text[:1].upper() + text[1:120],
                    "summary": summary, "body_md": f"- **{text}**\n- {when.capitalize()}\n"
                    + (f"- To: {to}\n" if to else "") + (f"- From: {it.get('title')}\n" if it.get("title") else ""),
                    "actions": actions, "sources": [x["item_id"]], "due_ts": ts,
                    "priority": 1 if days is not None and days <= 1 else 2})
    return out


# ---------------------------------------------------------------- digest

BILL_RX = re.compile(r"\b(payment (is )?due|amount due|balance due|minimum payment|bill is (ready|due)|statement is"
                     r" (ready|available)|autopay|invoice (is )?due|due date)\b", re.I)
DELIVERY_RX = re.compile(r"\b(out for delivery|has shipped|have shipped|shipped|on its way|arriving (today|tomorrow|"
                         r"on)|delivered|tracking (number|#)|delivery (date|window|scheduled))\b", re.I)
SIGN_RX = re.compile(r"\b(docusign|please (review and )?sign|signature (requested|required|needed)|awaiting your"
                     r" signature|ready for (your )?signature|review and sign|e-?sign|sign the (attached|document|"
                     r"contract|lease|agreement))\b", re.I)
SIGN_SENDER_RX = re.compile(r"docusign|hellosign|dropboxsign|adobesign|echosign|pandadoc|signnow|esign", re.I)
AUTOMATED_RX = re.compile(r"no-?reply|notices?|notifications?|ship|orders?|tracking|auto-?confirm|updates?@|"
                          r"info@|support@|store", re.I)
ORDER_RX = re.compile(r"\b(order|package|parcel|shipment|tracking)\b", re.I)
MONEY_RX = re.compile(r"(?:[$€£]\s?\d[\d,]*(?:\.\d{2})?|\b\d[\d,]*\.\d{2}\s?(?:USD|EUR|GBP)\b)")


def _digest_entries() -> list[dict]:
    now = config.now()
    today = dates.today()
    entries: list[dict] = []
    seen_items: set[int] = set()
    # structured extractions from intel/extract.py (bill / delivery / signature)
    rows = store.rows("SELECT x.*, i.ts its FROM extractions x JOIN items i ON i.id=x.item_id WHERE x.kind IN"
                      " ('bill','delivery','package','signature') AND (i.ts>=? OR x.ts>=?) ORDER BY i.ts DESC",
                      (now - 14 * DAY, now - 2 * DAY))
    have_extractor = bool(rows) or bool(store.one(
        "SELECT 1 x FROM extractions WHERE kind IN ('bill','delivery','signature') LIMIT 1"))
    done_docs: set[str] = set()
    for x in rows:
        d = x["data"] if isinstance(x["data"], dict) else {}
        it = store.get_item(x["item_id"]) or {}
        if it.get("meta", {}).get("from_me") if isinstance(it.get("meta"), dict) else False:
            continue
        age = (now - x["its"]) / DAY
        if x["kind"] == "bill":
            due = dates.parse_date(d.get("due"))
            if not due or due < today or (due - today).days > 10:
                continue
            amt = prep.money(d.get("amount"), d.get("currency")) if d.get("amount") is not None else "bill"
            text = f"{d.get('payee') or prep.person_name(it.get('author')) or 'Bill'}: {amt} due {dates.fmt_day(due)}"
            if d.get("autopay"):
                text += " (autopay)"
            entries.append({"kind": "bill", "item_id": x["item_id"], "due": due, "text": text})
        elif x["kind"] in ("delivery", "package"):
            eta = dates.parse_date(d.get("eta"))
            status = str(d.get("status") or "shipped")
            if status == "delivered" and (age > 1.5 or (eta and (today - eta).days > 1)):
                continue
            if status != "delivered" and (age > 7 or (eta and eta < today - timedelta(days=1))):
                continue
            label = {"out_for_delivery": "out for delivery", "delivered": "delivered"}.get(
                status, f"arriving {dates.fmt_day(eta)}" if eta and eta >= today else "on its way")
            if status == "out_for_delivery" and eta and eta > today:
                label = f"arriving {dates.fmt_day(eta)}"
            text = f"{d.get('merchant') or prep.person_name(it.get('author')) or 'A package'} — {label}"
            entries.append({"kind": "delivery", "item_id": x["item_id"], "due": eta if eta and eta >= today else None,
                            "text": text})
        else:
            if age > 14:
                continue
            doc = str(d.get("document") or it.get("title") or "A document")
            if doc.lower() in done_docs:
                continue
            done_docs.add(doc.lower())
            due = dates.parse_date(d.get("due"))
            text = f"“{doc[:70]}”" + (f" from {d['from']}" if d.get("from") else "") + " is waiting for your signature" \
                + (f" (by {dates.fmt_day(due)})" if due else "")
            entries.append({"kind": "signature", "item_id": x["item_id"], "due": due, "text": text})
        seen_items.add(x["item_id"])
    if have_extractor:
        return entries
    # no extractor output: fall back to keyword rules over recent mail
    signed_subjects: set[str] = set()
    recent = store.rows("SELECT * FROM items WHERE kind='email' AND ts>=? AND ts<=? ORDER BY ts DESC",
                        (now - 14 * DAY, now + 3600))
    for it in recent:
        if it["id"] in seen_items or (it.get("meta") or {}).get("from_me"):
            continue
        text = f"{it['title']}\n{it.get('body') or ''}"[:6000]
        age = (now - it["ts"]) / DAY
        author = (it.get("author") or "").lower()
        if (SIGN_RX.search(it["title"]) or (SIGN_SENDER_RX.search(author) and SIGN_RX.search(text))) and age <= 14 \
                and not re.search(r"\b(completed|has been signed|all parties)\b", text, re.I):
            subject = re.sub(r"^((re|fwd?|reminder)\s*:\s*)+", "", it["title"], flags=re.I).strip()
            subject = re.sub(r"^please (docusign|sign)\s*:?\s*", "", subject, flags=re.I).strip() or subject
            if subject.lower() not in signed_subjects:
                signed_subjects.add(subject.lower())
                entries.append({"kind": "signature", "item_id": it["id"], "due": None,
                                "text": f"“{subject[:70]}” is waiting for your signature"})
            continue
        if BILL_RX.search(text) and age <= 10:
            if re.search(r"\b(subscription|renew)", text, re.I) and store.one(
                    "SELECT 1 x FROM extractions WHERE item_id=? AND kind='subscription'", (it["id"],)):
                continue
            dm = dates.date_near(text, r"\bdue\b|\bby\b|\bon\b", dates.to_date(it["ts"]), window=60)
            due = dm.date if dm else None
            if due and (due < today or (due - today).days > 10):
                continue
            m = MONEY_RX.search(text)
            who = prep.person_name(it.get("author")) or it["title"]
            entries.append({"kind": "bill", "item_id": it["id"], "due": due,
                            "text": f"{who}: {m.group(0) if m else 'bill'}" + (f" due {dates.fmt_day(due)}" if due else "")})
            continue
        if DELIVERY_RX.search(text) and age <= 4 and (AUTOMATED_RX.search(author) or ORDER_RX.search(text)):
            if re.search(r"\bdelivered\b", text, re.I) and age > 1:
                continue
            dm = dates.date_near(text, r"arriv|deliver|expected|eta", dates.to_date(it["ts"]), window=60)
            due = dm.date if dm and dm.date >= today else None
            who = prep.person_name(it.get("author")) or "A package"
            status = "delivered" if re.search(r"\bdelivered\b", text, re.I) and not re.search(r"out for delivery|will be delivered", text, re.I) \
                else (f"arriving {dates.fmt_day(due)}" if due else "on its way")
            entries.append({"kind": "delivery", "item_id": it["id"], "due": due,
                            "text": f"{who} — {it['title'][:60]} ({status})"})
    return entries


def _day_word(d: date) -> str:
    return dates.fmt_day(d)


def _schedule_entries() -> list[dict]:
    """Calendar problems worth a heads-up: overlaps (next ~2 days), an early start tomorrow, and
    back-to-back events at two different places."""
    now = config.now()
    today = dates.today()
    horizon = dates.day_start(today + timedelta(days=2)) + DAY
    out: list[dict] = []
    for a, b in schedule.conflicts(now, horizon):
        d = dates.to_date(a["ts"])
        out.append({"kind": "schedule", "item_id": a["id"], "due": d, "sources": [a["id"], b["id"]],
                    "text": f"Overlap {_day_word(d)}: {schedule.fmt_event(a, True)} and {schedule.fmt_event(b, True)}"})
    tomorrow = today + timedelta(days=1)
    ev = schedule.early_start(tomorrow)
    if ev:
        out.append({"kind": "schedule", "item_id": ev["id"], "due": tomorrow, "sources": [ev["id"]],
                    "text": f"Early start tomorrow: {schedule.fmt_event(ev)}"})
    for a, b in schedule.tight(now, horizon):
        d = dates.to_date(a["ts"])
        pa = (a.get("meta") or {}).get("location") or ""
        pb = (b.get("meta") or {}).get("location") or ""
        out.append({"kind": "schedule", "item_id": b["id"], "due": d, "sources": [a["id"], b["id"]],
                    "text": f"No gap to get from {pa} to {pb} {_day_word(d)}: {a['title']} ends "
                            f"{dates.fmt_time(dates.to_dt(schedule._end(a)))}, {b['title']} starts "
                            f"{dates.fmt_time(dates.to_dt(b['ts']))}"})
    return out


def detect_digest() -> list[dict]:
    entries = _digest_entries()
    try:
        entries += _schedule_entries()
    except Exception:  # noqa: BLE001 — calendar oddities never sink the digest
        traceback.print_exc()
    if not entries:
        return []
    today = dates.today()
    order = {"schedule": 0, "signature": 1, "bill": 2, "delivery": 3}
    entries.sort(key=lambda e: (order.get(e["kind"], 4), e["due"] or date.max))
    labels = {"schedule": "Your schedule", "signature": "To sign", "bill": "Bills due", "delivery": "Deliveries"}
    body = []
    for kind in ("schedule", "signature", "bill", "delivery"):
        es = [e for e in entries if e["kind"] == kind]
        if es:
            body.append(f"## {labels[kind]}")
            body += [f"- {e['text']}" for e in es]
            body.append("")
    counts = {k: sum(e["kind"] == k for e in entries) for k in labels}
    parts = []
    overlaps = sum(1 for e in entries if e["kind"] == "schedule" and e["text"].startswith("Overlap"))
    if overlaps:
        parts.append(f"{overlaps} calendar overlap{'s' * (overlaps != 1)}")
    if any(e["kind"] == "schedule" and e["text"].startswith("Early start") for e in entries):
        parts.append("an early start tomorrow")
    tights = sum(1 for e in entries if e["kind"] == "schedule" and e["text"].startswith("No gap"))
    if tights:
        parts.append(f"{tights} tight change-over{'s' * (tights != 1)}")
    if counts["signature"]:
        parts.append(f"{counts['signature']} to sign")
    if counts["bill"]:
        parts.append(f"{counts['bill']} bill{'s' * (counts['bill'] != 1)} due")
    if counts["delivery"]:
        parts.append(f"{counts['delivery']} deliver{'ies' if counts['delivery'] != 1 else 'y'}")
    urgent = any(e["kind"] == "bill" and e["due"] and (e["due"] - today).days <= 2 for e in entries) or counts["signature"] \
        or any(e["kind"] == "schedule" and e["due"] and (e["due"] - today).days <= 1 and not e["text"].startswith("Early")
               for e in entries)
    actions = []
    for e in entries[:3]:
        it = store.get_item(e["item_id"])
        if it and it.get("url") and e["kind"] != "schedule":
            actions.append({"label": f"Open: {it['title'][:40]}", "type": "open", "url": it["url"]})
    actions.append({"label": "Got it", "type": "dismiss"})
    dues = [dates.day_start(e["due"]) for e in entries if e["due"]]
    return [{"kind": "digest", "dedupe_key": f"digest:{today.isoformat()}",
             "title": "Also worth a look: " + ", ".join(parts), "summary": " · ".join(e["text"] for e in entries[:4]),
             "body_md": "\n".join(body).strip() + "\n", "actions": actions,
             "sources": sorted({i for e in entries for i in (e.get("sources") or [e["item_id"]])}),
             "due_ts": min(dues) if dues else dates.day_start(today) + DAY - 1, "priority": 1 if urgent else 2}]


# ---------------------------------------------------------------- replies (waiting on you)

REPLY_MAX_CARDS = 8
REPLY_DRAFTS = 5
DRAFT_HEADING = "**Suggested reply**"


def _existing_draft(dedupe_key: str) -> str | None:
    c = store.one("SELECT body_md FROM cards WHERE kind='reply' AND dedupe_key=?", (dedupe_key,))
    return extract_draft((c or {}).get("body_md") or "")


def extract_draft(body_md: str) -> str | None:
    """The suggested reply stored in a reply card's body (the lines after the heading, '> ' stripped)."""
    if DRAFT_HEADING not in (body_md or ""):
        return None
    tail = body_md.split(DRAFT_HEADING, 1)[1].split("\n", 1)[-1]
    lines = []
    for ln in tail.splitlines():
        if ln.startswith(">"):
            lines.append(ln[1:].strip())
        elif lines:
            break
    return "\n".join(lines).strip() or None


def _reply_body(r: dict, draft: str | None) -> str:
    who = r["name"] if not r["group"] else f"{r['asked_by']} (in {r['title']})"
    md = [f"**{who}** asked {r['ago']}:", f"> {conversations.quote(r['ask'], 280)}", ""]
    if draft:
        md += [DRAFT_HEADING + " — in your voice, not sent:", *[f"> {ln}" for ln in draft.splitlines() if ln.strip()], ""]
    n = r["importance"]
    md.append(f"- You and {r['asked_by'] if r['group'] else r['name']} texted back and forth on {n} day"
              f"{'s' * (n != 1)} in the last 90")
    return "\n".join(md).strip() + "\n"


def detect_replies() -> list[dict]:
    out = []
    for r in conversations.waiting_on_me()[:REPLY_MAX_CARDS]:
        key = f"reply:{r['key']}:{_h(r['last_line'] + str(int(r['ts'])))}"
        draft = _existing_draft(key)
        url = f"sms:{r['handle']}" if r["handle"] else "sms:"
        title = f"{r['name']} is waiting on a reply" if not r["group"] else f"{r['asked_by']} asked you in {r['title']}"
        out.append({"kind": "reply", "dedupe_key": key, "title": title[:120],
                    "summary": f"“{conversations.quote(r['ask'], 120)}” — {r['ago']}.",
                    "body_md": _reply_body(r, draft),
                    "actions": [{"label": "Reply in Messages", "type": "open", "url": url},
                                {"label": "Got it", "type": "dismiss"}],
                    "sources": [r["item_id"]], "due_ts": None,
                    "priority": 1 if r["importance"] >= 8 and (config.now() - r["ts"]) <= 3 * DAY else 2,
                    "_r": r})
    return out


def draft_replies(limit: int = REPLY_DRAFTS, should_stop: Callable[[], bool] | None = None,
                  progress: Callable[[str], None] | None = None) -> int:
    """Overnight: a suggested reply in your voice (Double Tap) for the top open reply cards that don't
    have one yet. Never sends anything. Returns how many were drafted."""
    try:
        from ..doubletap.draft import draft_reply
    except Exception:  # noqa: BLE001
        return 0
    specs = {c["dedupe_key"]: c for c in detect_replies()}
    open_cards = [c for c in store.cards() if c["kind"] == "reply" and c["dedupe_key"] in specs]
    open_cards.sort(key=lambda c: -specs[c["dedupe_key"]]["_r"]["score"])
    n = 0
    for c in open_cards[:limit]:
        if should_stop and should_stop():
            break
        if extract_draft(c.get("body_md") or ""):
            continue
        r = specs[c["dedupe_key"]]["_r"]
        ctx = {"thread": "\n".join(r["thread_lines"]), "recipient": r["name"] if not r["group"] else r["asked_by"],
               "kind": "message"}
        try:
            res = draft_reply(ctx, instructions=f"Reply to their last message: “{conversations.quote(r['ask'], 160)}”")
        except Exception as e:  # noqa: BLE001 — model off: cards keep working without a draft
            if progress:
                progress(f"reply drafts skipped: {e}")
            break
        text = str((res or {}).get("text") or "").strip()
        if not text:
            continue
        store.upsert_card("reply", c["dedupe_key"], c["title"], c["summary"], _reply_body(r, text), c.get("actions"),
                          c.get("sources"), c.get("due_ts"), c["priority"])
        n += 1
    if progress and n:
        progress(f"drafted {n} repl{'ies' if n != 1 else 'y'} in your voice")
    return n


# ---------------------------------------------------------------- driver

DETECTORS: dict[str, Callable[..., list[dict]]] = {
    "subscription": detect_subscriptions,
    "meeting_prep": detect_meetings,
    "travel": detect_travel,
    "expense": detect_expenses,
    "task": detect_tasks,
    "digest": detect_digest,
    "reply": detect_replies,
}


def run_detectors(progress: Callable[[str], None] | None = None, llm: bool = True,
                  errors: list | None = None) -> list[int]:
    """Run every detector; upsert its cards; mark cards that are over (or no longer produced) done.
    One failing detector never stops the others (its error is appended to `errors`, if given)."""
    ids: list[int] = []
    for kind, fn in DETECTORS.items():
        try:
            specs = fn(llm=llm) if kind == "meeting_prep" else fn()
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            if errors is not None:
                errors.append(f"{kind}: {type(e).__name__}: {e}")
            if progress:
                progress(f"{kind} detector failed: {e}")
            continue
        produced = set()
        for c in specs:
            cid = store.upsert_card(c["kind"], c["dedupe_key"], c["title"], c.get("summary", ""), c.get("body_md", ""),
                                    c.get("actions"), c.get("sources"), c.get("due_ts"), c.get("priority", 2))
            ids.append(cid)
            produced.add(c["dedupe_key"])
        # resolve this kind's open cards that the detector no longer produces (past, filed, cancelled)
        for old in store.rows("SELECT id, dedupe_key FROM cards WHERE kind=? AND status IN ('new','seen')", (kind,)):
            if old["dedupe_key"] not in produced:
                store.set_card_status(old["id"], "done")
        if progress:
            progress(f"{kind}: {len(specs)} card{'s' * (len(specs) != 1)}")
    return ids
