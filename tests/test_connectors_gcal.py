"""Google Calendar via its secret iCal address (synthetic feed, no network)."""
from datetime import datetime, timedelta

from jarvis import config, store
from jarvis.connectors import ingest
from jarvis.connectors import gcal


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%S")


def feed(now: datetime) -> str:
    d0 = (now + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    weekly = (now - timedelta(days=7)).replace(hour=9, minute=0, second=0, microsecond=0)
    skip = weekly + timedelta(days=14)
    moved_from = weekly + timedelta(days=21)
    cancel = weekly + timedelta(days=28)
    allday = (now + timedelta(days=2)).strftime("%Y%m%d")
    allday_end = (now + timedelta(days=3)).strftime("%Y%m%d")
    return "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "X-WR-CALNAME:Personal",
        "BEGIN:VEVENT", "UID:one@google.com", f"DTSTART;TZID=Europe/London:{_fmt(d0)}",
        f"DTEND;TZID=Europe/London:{_fmt(d0 + timedelta(hours=1))}",
        "SUMMARY:Dentist\\, check-up", "LOCATION:12 High St", "DESCRIPTION:Bring the forms\\nand ID",
        "ATTENDEE;CN=\"Dr. Patel\";PARTSTAT=ACCEPTED:mailto:patel@example.com",
        "ORGANIZER;CN=Me:mailto:me@example.com",
        "BEGIN:VALARM", "TRIGGER:-PT10M", "DESCRIPTION:reminder that must not leak", "END:VALARM",
        "END:VEVENT",
        "BEGIN:VEVENT", "UID:weekly@google.com", f"DTSTART;TZID=America/New_York:{_fmt(weekly)}",
        f"DTEND;TZID=America/New_York:{_fmt(weekly + timedelta(minutes=30))}", "RRULE:FREQ=WEEKLY;COUNT=8",
        f"EXDATE;TZID=America/New_York:{_fmt(skip)}", "SUMMARY:Gym with a very long title that is fol",
        " ded across two lines", "END:VEVENT",
        "BEGIN:VEVENT", "UID:weekly@google.com", f"RECURRENCE-ID;TZID=America/New_York:{_fmt(moved_from)}",
        f"DTSTART;TZID=America/New_York:{_fmt(moved_from + timedelta(hours=8))}",
        f"DTEND;TZID=America/New_York:{_fmt(moved_from + timedelta(hours=9))}", "SUMMARY:Gym (evening)", "END:VEVENT",
        "BEGIN:VEVENT", "UID:weekly@google.com", f"RECURRENCE-ID;TZID=America/New_York:{_fmt(cancel)}",
        f"DTSTART;TZID=America/New_York:{_fmt(cancel)}", "STATUS:CANCELLED", "SUMMARY:Gym", "END:VEVENT",
        "BEGIN:VEVENT", "UID:allday@google.com", f"DTSTART;VALUE=DATE:{allday}", f"DTEND;VALUE=DATE:{allday_end}",
        "SUMMARY:Mum's birthday", "END:VEVENT",
        "BEGIN:VEVENT", "UID:gone@google.com", f"DTSTART:{_fmt(d0)}Z", "STATUS:CANCELLED", "SUMMARY:Nope",
        "END:VEVENT",
        "END:VCALENDAR", ""])


URL = "https://calendar.google.com/calendar/ical/me%40example.com/private-abc123/basic.ics"


def test_expand_and_items():
    now = datetime.now()
    c = gcal.GoogleCalendarConnector(urls=[URL], fetch=lambda u: feed(now))
    assert c.check() == (True, "ok")
    items = list(c.fetch(None, 0))
    titles = [i.title for i in items]
    assert "Dentist, check-up" in titles
    dentist = next(i for i in items if i.title.startswith("Dentist"))
    assert dentist.meta["location"] == "12 High St" and dentist.meta["calendar"] == "Personal"
    assert dentist.meta["attendees"] == [{"name": "Dr. Patel", "email": "patel@example.com"}]
    assert "Bring the forms\nand ID" in dentist.body and "reminder" not in dentist.body
    assert dentist.meta["end"] - dentist.ts == 3600
    gyms = [i for i in items if i.title.startswith("Gym")]
    assert all("folded across two lines" in g.title for g in gyms if g.title != "Gym (evening)")
    assert len(gyms) == 8 - 2          # 8 weekly, one EXDATE, one cancelled; the moved one is still there
    assert any(g.title == "Gym (evening)" for g in gyms)
    bday = next(i for i in items if i.title == "Mum's birthday")
    assert bday.meta["all_day"] is True
    assert "Nope" not in titles


def test_ingest_and_deleted_events_disappear():
    now = datetime.now()
    config.save_settings({"sources": {k: k == "google_calendar" for k in config.DEFAULTS["sources"]},
                          "google_calendar": {"ics_urls": [URL]}})
    text = {"v": feed(now)}
    orig = gcal.GoogleCalendarConnector._http
    gcal.GoogleCalendarConnector._http = staticmethod(lambda u: text["v"])
    try:
        rep = ingest(["google_calendar"])
        assert rep["google_calendar"]["status"] == "ok" and rep["google_calendar"]["new"] >= 8
        n = store.counts_by_source()["google_calendar"]
        # the dentist appointment is deleted in Google
        lines = text["v"].split("\r\n")
        a = lines.index("UID:one@google.com") - 1
        b = lines.index("END:VEVENT", a) + 1
        text["v"] = "\r\n".join(lines[:a] + lines[b:])
        ingest(["google_calendar"])
        assert store.counts_by_source()["google_calendar"] == n - 1
        assert not store.rows("SELECT 1 FROM items WHERE title LIKE 'Dentist%'")
    finally:
        gcal.GoogleCalendarConnector._http = orig


def test_check_without_or_with_bad_address():
    assert gcal.GoogleCalendarConnector(urls=[]).check()[0] is False
    ok, why = gcal.GoogleCalendarConnector(urls=["http://example.com/cal"]).check()
    assert not ok and "iCal" in why
    assert gcal.valid_url(URL) and not gcal.valid_url("file:///etc/passwd")


def test_settings_api_rejects_non_ical_addresses():
    from fastapi.testclient import TestClient
    from jarvis.server.app import create_app
    c = TestClient(create_app(8777), base_url="http://127.0.0.1:8777")
    h = {"X-Jarvis": "1"}
    assert c.patch("/api/settings", json={"google_calendar": {"ics_urls": ["http://evil/x"]}}, headers=h).status_code == 400
    assert c.patch("/api/settings", json={"google_calendar": {"ics_urls": [URL]}}, headers=h).status_code == 200


def test_only_google_calendar_hosts_and_no_secret_in_errors():
    assert not gcal.valid_url("https://evil.example.com/calendar/ical/x/basic.ics")
    assert not gcal.valid_url("https://calendar.google.com.evil.com/calendar/ical/x/basic.ics")
    assert not gcal.valid_url("https://user:pw@calendar.google.com/calendar/ical/x/basic.ics")
    assert not gcal.valid_url("https://calendar.google.com:8443/calendar/ical/x/basic.ics")
    import httpx
    orig = httpx.get

    def boom(url, **kw):
        raise httpx.ConnectError(f"failed to connect to {url}")
    httpx.get = boom
    try:
        try:
            gcal.GoogleCalendarConnector._http(URL)
        except RuntimeError as e:
            assert "private-abc123" not in str(e) and "calendar/ical" not in str(e)
        else:
            raise AssertionError("expected an error")
    finally:
        httpx.get = orig


def test_hostile_rrule_is_capped():
    import time
    now = datetime.now()
    text = "\r\n".join(["BEGIN:VCALENDAR", "BEGIN:VEVENT", "UID:x@google.com",
                         f"DTSTART:{_fmt(now - timedelta(days=1))}Z", "RRULE:FREQ=SECONDLY", "SUMMARY:spam",
                         "END:VEVENT", "END:VCALENDAR", ""])
    t0 = time.monotonic()
    evs, _ = gcal.components(gcal.unfold(text))
    out = gcal.expand(evs, (now - timedelta(days=30)).astimezone(), (now + timedelta(days=120)).astimezone())
    assert len(out) <= gcal.MAX_INSTANCES and time.monotonic() - t0 < 5


def test_impossible_rules():
    assert gcal.impossible_rule("FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30")
    assert gcal.impossible_rule("FREQ=YEARLY;BYYEARDAY=100")
    assert not gcal.impossible_rule("FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29")
    assert not gcal.impossible_rule("FREQ=MONTHLY;BYMONTHDAY=31")
    assert not gcal.impossible_rule("FREQ=MONTHLY;BYMONTHDAY=-1")
    assert not gcal.impossible_rule("FREQ=WEEKLY;BYDAY=MO,WE")


def test_rules_are_clamped_and_truncation_is_per_event():
    import time
    now = datetime.now()
    lo, hi = (now - timedelta(days=30)).astimezone(), (now + timedelta(days=120)).astimezone()
    impossible = "\r\n".join(f"BEGIN:VEVENT\r\nUID:imp{i}@google.com\r\nDTSTART:20000101T000000Z\r\n"
                              f"RRULE:FREQ=HOURLY;BYMONTH=2;BYMONTHDAY=30\r\nSUMMARY:never\r\nEND:VEVENT"
                              for i in range(20))
    t0 = time.monotonic()
    evs, _ = gcal.components(gcal.unfold(f"BEGIN:VCALENDAR\r\n{impossible}\r\nEND:VCALENDAR\r\n"))
    info = {}
    assert gcal.expand(evs, lo, hi, info) == []
    assert time.monotonic() - t0 < 5 and not info.get("truncated")

    # a per-second rule is just dropped; it doesn't stop deletions of other events
    spam = ("BEGIN:VEVENT\r\nUID:spam@google.com\r\nDTSTART:20200101T000000Z\r\nRRULE:FREQ=SECONDLY\r\n"
            "SUMMARY:spam\r\nEND:VEVENT")
    good = feed(now)
    c = gcal.GoogleCalendarConnector(urls=[URL], fetch=lambda u: good)
    for it in c.fetch(None, 0):
        store.upsert_item(it)
    n = store.counts_by_source()["google_calendar"]
    lines = good.split("\r\n")
    a = lines.index("UID:one@google.com") - 1
    b = lines.index("END:VEVENT", a) + 1
    without_dentist = "\r\n".join(lines[:a] + lines[b:]).replace("END:VCALENDAR", spam + "\r\nEND:VCALENDAR")
    c2 = gcal.GoogleCalendarConnector(urls=[URL], fetch=lambda u: without_dentist)
    for it in c2.fetch(None, 0):
        store.upsert_item(it)
    assert store.counts_by_source()["google_calendar"] == n - 1


def test_event_cut_short_keeps_only_its_own_entries(monkeypatch):
    now = datetime.now()
    good = feed(now)
    c = gcal.GoogleCalendarConnector(urls=[URL], fetch=lambda u: good)
    for it in c.fetch(None, 0):
        store.upsert_item(it)
    gyms = store.one("SELECT COUNT(*) n FROM items WHERE title LIKE 'Gym%'")["n"]
    monkeypatch.setattr(gcal, "MAX_INSTANCES", 1)          # the weekly event is now cut short
    lines = good.split("\r\n")
    a = lines.index("UID:one@google.com") - 1
    b = lines.index("END:VEVENT", a) + 1
    c2 = gcal.GoogleCalendarConnector(urls=[URL], fetch=lambda u: "\r\n".join(lines[:a] + lines[b:]))
    for it in c2.fetch(None, 0):
        store.upsert_item(it)
    assert store.one("SELECT COUNT(*) n FROM items WHERE title LIKE 'Gym%'")["n"] == gyms   # kept
    assert not store.rows("SELECT 1 FROM items WHERE title LIKE 'Dentist%'")               # still deleted


def test_rule_part_allowlist():
    assert gcal.impossible_rule("FREQ=DAILY;BYHOUR=9,10,11")
    assert gcal.impossible_rule("FREQ=YEARLY;BYWEEKNO=20")
    assert not gcal.impossible_rule("FREQ=MONTHLY;BYDAY=-1FR;INTERVAL=1;WKST=SU")
    assert not gcal.impossible_rule("FREQ=WEEKLY;UNTIL=20271231T000000Z;BYDAY=TU,TH")
