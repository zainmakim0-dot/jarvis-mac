"""Maya's notes, calendar, files and screenshots."""
from __future__ import annotations

from .persona import (ADDRESS, AISHA, BEN, DANIEL, GRACE, HOME_CAL, JORDAN, PHONE, PRIYA, ROSA, RUTH, SAM, TOM,
                      Builder)


def build(b: Builder) -> None:
    notes(b)
    calendar(b)
    files(b)
    screenshots(b)


# ---------------------------------------------------------------- notes

def notes(b: Builder) -> None:
    o, r, t = b.OUT, b.RET, b.TOM
    b.note("personal-info", -45, (21, 0), "Personal info", f"""
Personal info

Address: {ADDRESS}
Cell: {PHONE}
DOB: 03/14/1991
United MileagePlus: XK482917
Southwest Rapid Rewards: 5520193874
Known Traveler Number: TT7K29Q4M
Passport expires: Apr 2031
Emergency contact: Alex Rivera (510) 555-0172
""")
    b.note("nyc-trip", -10, (22, 5), "NYC trip", f"""
NYC trip — {b.md(o)} to {b.md(r)}

{b.wd(o)}: land JFK 3:41pm → Hotel Ardent (SoHo)
{b.wd(o + 1)}: Meridian onsite 10–12 (55 Water St, 32nd fl) · dinner w/ Lily in Brooklyn 7:30
{b.wd(o + 2)}: ProductLed panel 6pm (Assembly Hall, Lafayette St)
{b.wd(r)}: fly home 6:15pm

todo
- ride from JFK?
- where am i staying {b.wd(o + 2).lower()} night??
- bring clicker for the panel
""", folder="Travel")
    b.note("packing", -1, (22, 10), "NYC packing list", """
NYC packing list

- laptop + charger + usb-c dongle
- clicker for the panel
- 2 work outfits + the navy blazer
- running shoes
- packing cubes (amazon, arrived)
- toiletry bag
- headphones
- ID + global entry card
- tea for Lily
""", folder="Travel")
    b.note("jordan-1on1", -1, (17, 0), "1:1 — Jordan", f"""
1:1 — Jordan · {b.wd(t)} {b.md(t)}

- v3 scope lock (cut the CSV importer → 5 sprints)
- PM hiring loop — Grace Kim final round {b.wd(2)}
- Daniel's security questions (customer-managed keys, SOC 2)
- on-call plan for my NYC week

last time
- Jordan: send v3 estimates — done
- me: talk to Ben about the importer
""", folder="Work")
    b.note("q4-roadmap", -18, (19, 30), "Q4 roadmap thoughts", """
Q4 roadmap thoughts

Bets
1. Onboarding v3 — guided setup in 3 steps, sample clinic data
2. Scheduling views GA (Meridian is the reference customer)
3. Northwind → 6-site rollout = first healthcare logo at scale

Not doing
- CSV importer rewrite (v3 ships without it)
- mobile app (Q2 at the earliest)

Open questions
- do we need customer-managed keys for healthcare? (Daniel says yes)
""", folder="Work")
    b.note("signal-notes", b.AUS_OUT + 1, (17, 45), "Signal Summit notes", """
Signal Summit — Austin

- "Onboarding is the product" keynote — great framing for v3
- Three teams (clinic ops, home health, PT chain) all described intake-to-schedule as the bottleneck
- Sam Whitfield (Halyard Ventures) — invests in vertical SaaS, wants coffee when back in SF
- Panel idea: "onboarding that sells" — pitch to ProductLed NYC

Expenses: flights, hotel (Cedar, 2 nights), Ubers, dinner at Salt & Ember, taxi Thu, conference pass
""", folder="Work")
    b.note("northwind-learnings", -9, (16, 30), "Northwind pilot — learnings", """
Northwind pilot — learnings

- Fresno: referral → first visit 5.1 → 2.1 days (-58%)
- Sacramento: 4.9 → 3.4 days (-31%) — slower because of the fax intake
- 54 of 60 users active weekly by week 4
- Biggest ask: SSO + customer-managed keys before rollout
- Pricing: Rosa proposing $38/seat/month, 2-year term discount
""", folder="Work")
    b.note("lease", -9, (20, 0), "Lease renewal", f"""
Lease renewal

Rent $3,350/mo (up from $3,200)
Parking still included? — asked Karen → yes, included
Sign by {b.md(5)}
""", folder="Home")
    b.note("gift-alex", -14, (22, 40), "Gift ideas — Alex", f"""
Gift ideas — Alex (bday {b.md(17)})

- ceramics class at Mudshark
- the green dutch oven
- knife sharpening kit
- dinner at Juniper & Salt (booked 7:30)
""", folder="Personal")
    b.note("groceries", -2, (18, 20), "Groceries", """
Groceries
- oat milk
- pasta + parm
- lemons
- spinach
- coffee beans
""", folder="Personal")
    b.note("thanksgiving", -5, (21, 30), "Thanksgiving", """
Thanksgiving — Pasadena, Wed night to Sun

- Alex: pie (no walnuts for Auntie May)
- bring wine + a board game
- book flights OAK → BUR
""", folder="Personal")
    b.note("books", -30, (22, 0), "Books + podcasts", """
Books + podcasts
- The Mom Test (reread)
- Working Backwards
- Lenny's Podcast — Figma ep
- Tomorrow, and Tomorrow, and Tomorrow
""", folder="Personal")


# ---------------------------------------------------------------- calendar

def _weekly(b: Builder, weekday: int) -> list[int]:
    """Six day offsets falling on `weekday` (0=Mon): three weeks back, this week, two ahead."""
    first = (weekday - b.today.weekday()) % 7
    return [first + 7 * j for j in range(-3, 3)]


def calendar(b: Builder) -> None:
    o, r, t = b.OUT, b.RET, b.TOM

    # tomorrow
    b.event("nw-review", t, (10, 0), 45, "Northwind × Tessellate — pilot review",
            location="Zoom: https://zoom.us/j/8146603321", attendees=[PRIYA, DANIEL, JORDAN, ROSA],
            organizer=PRIYA, url="https://zoom.us/j/8146603321",
            notes="Pilot readout, rollout plan for all six sites, pricing. Mark (CFO) may join.")
    b.event("design-review", t, (11, 30), 45, "Design review: onboarding v3", location="Fog Room",
            attendees=[AISHA, JORDAN], notes="Figma: Onboarding v3 — review deck")
    b.event("sam-coffee", t, (14, 0), 45, "Coffee — Sam Whitfield (Halyard)",
            location="Linden Coffee, 412 Hayes St, San Francisco", attendees=[SAM], organizer=SAM,
            notes="Met at Signal Summit. Halyard Ventures.")
    b.event("grace-final", 2, (13, 0), 60, "Final round: Grace Kim (PM)", location="Fog Room",
            attendees=[GRACE], notes="Product case (clinic intake) + her questions. Scorecard in Ashby.")
    b.event("dentist", 3, (8, 30), 60, "Dentist — Dr. Huang", calendar=HOME_CAL,
            location="Lakeshore Dental, 3300 Lakeshore Ave, Oakland")

    # NYC trip (times as on the tickets / local to New York)
    b.event("ua1542", o, (7, 5), 336, "Flight to New York (UA 1542)", location="SFO Terminal 3",
            notes="Confirmation K7XQ2M · Seat 21C · arrives JFK 3:41 PM")
    b.event("meridian-onsite", o + 1, (10, 0), 120, "Meridian Freight onsite",
            location="Meridian Freight, 55 Water St, 32nd Fl, New York, NY 10041", attendees=[TOM, RUTH],
            organizer=TOM, notes="Dispatch walkthrough, scheduling views feedback, Q1 roadmap + API.")
    b.event("lily-dinner", o + 1, (19, 30), 120, "Dinner w/ Lily", calendar=HOME_CAL,
            location="Kin Thai, 285 Smith St, Brooklyn, NY")
    b.event("productled", o + 2, (18, 0), 90, "ProductLed NYC — panel: onboarding that sells",
            location="The Assembly Hall, 210 Lafayette St, New York, NY",
            notes="Panel with two other product leads. Arrive 5:30.")
    b.event("ua2291", r, (18, 15), 213, "Flight to San Francisco (UA 2291)", location="JFK Terminal 7",
            notes="Confirmation K7XQ2M · Seat 18D")

    # past Austin trip
    b.event("wn1873", b.AUS_OUT, (7, 40), 325, "Flight to Austin (WN 1873)", location="OAK Terminal 2",
            notes="Confirmation 8KQ4ZT")
    b.event("signal", b.AUS_OUT, (0, 0), 0, "Signal Summit 2026", all_day=True, days=2,
            location="Austin Convention Center, 500 E Cesar Chavez St, Austin, TX")
    b.event("signal-dinner", b.AUS_OUT + 1, (19, 0), 150, "Speaker & sponsor dinner",
            location="1100 S Lamar Blvd, Austin, TX")
    b.event("wn2210", b.AUS_RET, (18, 25), 105, "Flight home (WN 2210)", location="AUS",
            notes="Confirmation 8KQ4ZT")

    # Northwind weekly check-ins during the pilot (past)
    for k in (-28, -14, -7):
        b.event(f"nw-checkin{k}", k, (10, 0), 30, "Northwind pilot — weekly check-in",
                location="Zoom: https://zoom.us/j/8146603321", attendees=[PRIYA], organizer=PRIYA)

    # recurring internal (six occurrences each, keyed by position so ext_ids are stable day to day;
    # they stay on the calendar during trips, like real recurring meetings do)
    for j, k in enumerate(_weekly(b, 0)):
        b.event(f"staff-{j}", k, (9, 0), 60, "Staff meeting", location="Big room",
                attendees=[BEN, JORDAN, AISHA, ROSA], organizer=BEN)
    for j, k in enumerate(_weekly(b, 2)):
        b.event(f"psync-{j}", k, (11, 0), 45, "Product sync", location="Fog Room", attendees=[JORDAN, AISHA])
    for j, k in enumerate(_weekly(b, b.day(t).weekday())):
        b.event(f"1on1-jordan-{j}", k, (16, 0), 30, "Maya / Jordan 1:1", location="Maya's desk", attendees=[JORDAN])
    for j, k in enumerate(_weekly(b, 1)):
        b.event(f"climb-{j}", k, (18, 30), 120, "Climbing 🧗‍♀️", calendar=HOME_CAL,
                location="Ironworks Climbing, 2600 Mandela Pkwy, Oakland")

    # personal
    b.event("alex-bday", 17, (0, 0), 0, "Alex's birthday 🎂", calendar=HOME_CAL, all_day=True)
    b.event("alex-bday-dinner", 17, (19, 30), 120, "Dinner — Alex's birthday", calendar=HOME_CAL,
            location="Juniper & Salt, 2124 Shattuck Ave, Berkeley")
    b.event("bishop", 31, (0, 0), 0, "Bishop climbing trip", calendar=HOME_CAL, all_day=True, days=2,
            notes="Campsite at the Pit (Nina booking). Rental car — Maya.")
    b.event("thanksgiving", 35, (0, 0), 0, "Pasadena — Thanksgiving with family", calendar=HOME_CAL,
            all_day=True, days=4)


# ---------------------------------------------------------------- files

def files(b: Builder) -> None:
    b.file("nw-summary", -9, (17, 10), "/Users/maya/Documents/Tessellate/Northwind Pilot Summary.pdf", """
Northwind Health × Tessellate
Pilot Summary — Intake Scheduling

Scope: Fresno and Sacramento intake teams, 60 users, six weeks.
Goal: reduce referral-to-first-visit time by 20%.

Results
Fresno: 5.1 days → 2.1 days (-58%)
Sacramento: 4.9 days → 3.4 days (-31%)
Weekly active users: 54 / 60 by week 4
Scheduler NPS: +46

What's needed for rollout
1. SSO (Okta, SAML) — done in pilot
2. Customer-managed encryption keys — enterprise tier
3. SOC 2 Type II report under NDA

Proposed rollout: all six sites over two quarters, starting with Bakersfield and Modesto.
""")
    b.file("board-deck", -1, (21, 40), "/Users/maya/Documents/Tessellate/Q4 Board Deck - Product (draft).md", """
# Q4 Board Deck — Product (draft)

## 1. What shipped
- v2.4: faster CSV import, saved views, recurring-visit timezone fix
- Scheduling views → Meridian reference customer (renewed early)

## 2. Northwind pilot
- Fresno -58% referral-to-visit; Sacramento -31%
- Ask: 6-site rollout at $38/seat/month, 2-year term

## 3. The v3 bet
- Guided setup in 3 steps, sample clinic data
- 5 sprints, Q1 launch; cut CSV importer

## 4. Risks
- Healthcare security asks (customer-managed keys)
- PM hiring — final round in progress

## 5. Asks of the board
- Intros to two more health systems
""")
    b.file("meridian-agenda", -3, (11, 30), "/Users/maya/Documents/Tessellate/Meridian Onsite Agenda.pdf", f"""
Meridian Freight — Tessellate working session
{b.wlong(b.OUT + 1)} · 10:00 AM – 12:00 PM
55 Water St, 32nd Floor, New York, NY

10:00  Dispatch team walkthrough — Ruth Adeyemi
10:45  Scheduling views: what's working, what's not
11:30  Q1 roadmap and the public API

Attendees: Tom Becker, Ruth Adeyemi, dispatch leads (4), Maya Chen (Tessellate)
""")


# ---------------------------------------------------------------- screenshots

def screenshots(b: Builder) -> None:
    b.screenshot("taxi", b.AUS_OUT + 1, (20, 44), f"""
ATX Yellow Cab
Trip Receipt
Date: {b.num(b.AUS_OUT + 1)} 8:41 PM
From: Austin Convention Center
To: 1100 S Lamar Blvd
Fare $23.50
Tip $4.00
Total $27.50
VISA ****4417 APPROVED
Thank you for riding ATX Yellow Cab
""")
    b.screenshot("nw-dashboard", -9, (16, 2), """
Tessellate · Northwind Health
Intake → first visit (median)
Fresno 2.1 days ▼ 58%
Sacramento 3.4 days ▼ 31%
Active users 54 / 60
Last 30 days
""", size=(2880, 1800))
