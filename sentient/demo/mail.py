"""Maya's mail: inbox (renewals, travel, receipts, bills, meeting threads, noise) and Sent.

Voice rules for her own mail (Double Tap learns these):
  * externals: "Hi <First> —" first line, short warm paragraphs, em dashes, no exclamation
    marks, "Best,\\nMaya" + work signature block.
  * colleagues: "<First> —" (no "Hi"), terse, signs off "– M".
  * family: "Hi Mom —" / "Lil —", signs off "Love,\\nMaya" / "xo M".
"""
from __future__ import annotations

from .persona import (AISHA, BEN, DANIEL, GRACE, HOME_ME, JORDAN, KAREN, LILY, MARCUS, ME, MOM, NINA, PERSONAL,
                      PRIYA, ROSA, RUTH, SAM, SIGNATURE, TOM, WORK, WORK_ME, Builder)


def _ext(body: str) -> str:
    """Sign-off for external work mail."""
    return body.strip("\n") + f"\n\nBest,\nMaya\n\n{SIGNATURE}"


def _col(body: str) -> str:
    return body.strip("\n") + "\n\n– M"


def _quote(b: Builder, off: int, hm: tuple[int, int], who: str, text: str) -> str:
    h, m = hm
    ampm = "PM" if h >= 12 else "AM"
    lines = "\n".join("> " + ln if ln else ">" for ln in text.strip("\n").splitlines())
    return f"\n\nOn {b.shorty(off)} at {h % 12 or 12}:{m:02d} {ampm} {who} wrote:\n{lines}"


def build(b: Builder) -> None:
    subscriptions(b)
    trip(b)
    austin(b)
    personal_receipts(b)
    bills_and_admin(b)
    threads(b)
    colleagues(b)
    family_and_friends(b)
    noise(b)


# ---------------------------------------------------------------- subscriptions

def subscriptions(b: Builder) -> None:
    nfx, cal, gym, adb, hsp, opw = 4, 2, 7, 9, 11, 38
    b.email("netflix-receipt", nfx - 30, (6, 12), "Netflix <info@account.netflix.com>", HOME_ME,
            "Your Netflix receipt", f"""
Hi Maya,

Thanks for being a Netflix member. Here's your receipt.

Plan: Standard
Amount charged: $15.49 on {b.long(nfx - 30)}
Payment method: Visa ••••4417
Next billing date: {b.long(nfx)}

Manage your membership: https://www.netflix.com/YourAccount

Questions? Visit the Help Center.
— Your friends at Netflix
""")
    b.email("netflix-price", -9, (9, 3), "Netflix <info@account.netflix.com>", HOME_ME,
            "An update on your Netflix membership price", f"""
Hi Maya,

We're writing to let you know that the price of your Standard plan is changing from $15.49 to $17.99/month.

Your new price will apply starting with your next billing date, {b.long(nfx)}. We'll keep adding great shows and films — this helps us do that.

If you'd like to change your plan or cancel, you can do so anytime at https://www.netflix.com/YourAccount

— The Netflix team
""")
    b.email("calendly-renew", cal - 7, (10, 41), "Calendly <billing@calendly.com>", WORK_ME,
            f"Your Calendly Standard plan renews on {b.md(cal)}", f"""
Hi Maya,

This is a reminder that your Calendly Standard plan will renew on {b.long(cal)}.

Amount: $12.00 USD (billed monthly)
Card: Mastercard ending 8821

No action is needed to keep your plan. To change seats or cancel, go to Billing:
https://calendly.com/app/admin/billing

Thanks,
The Calendly Team
""")
    b.email("ironworks-dues", -1, (8, 0), "Ironworks Climbing <members@ironworksclimbing.com>", HOME_ME,
            "Upcoming membership dues", f"""
Hi Maya —

Just a heads-up that your monthly membership dues of $95.00 will be charged on {b.short(gym)} to the card on file (Visa ••••4417).

New this month: the cave got a full reset, and Tuesday night Intro to Lead is back.

Freeze or manage your membership: https://ironworksclimbing.com/members/account

See you on the wall,
Ironworks Climbing · Oakland
""")
    b.email("adobe-renew", -5, (4, 55), "Adobe <mail@mail.adobe.com>", HOME_ME,
            "Your Creative Cloud membership will renew soon", f"""
Your Creative Cloud Photography plan

Hi Maya,

Your Adobe Creative Cloud Photography plan (20GB) renews on {b.wlong(adb)}. Your payment method on file will be charged US$19.99 plus applicable taxes.

Plan: Creative Cloud Photography plan (20GB) — monthly
Next billing date: {b.num(adb)}

Manage plan: https://account.adobe.com/plans

Adobe Inc., 345 Park Avenue, San Jose, CA 95110
""")
    b.email("headspace-renew", -4, (7, 30), "Headspace <hello@headspace.com>", HOME_ME,
            "Your subscription renews soon", f"""
Hi Maya,

A quick note: your Headspace subscription will automatically renew on {b.long(hsp)}, and you'll be charged $12.99.

You haven't meditated in a while — your 10-day streak is waiting.

Manage your subscription: https://www.headspace.com/subscriptions

Breathe easy,
Headspace
""")
    b.email("1password-renew", -6, (11, 20), "1Password <billing@1password.com>", HOME_ME,
            f"Your 1Password Families membership renews {b.md(opw)}", f"""
Hello Maya,

Your 1Password Families membership renews on {b.long(opw)} for $59.88 USD per year.

Your family: 2 members · 14 shared vaults

Manage billing: https://my.1password.com/billing

— The 1Password Team
""")


# ---------------------------------------------------------------- the NYC trip (next week)

def trip(b: Builder) -> None:
    out, ret = b.OUT, b.RET
    b.email("united-conf", -12, (13, 4), "United Airlines <unitedairlines@united.com>", WORK_ME,
            f"Your trip confirmation (SFO - JFK) - {b.short(out)}", f"""
Hi MAYA,

Your trip is confirmed. Thank you for choosing United.

Confirmation number: K7XQ2M

Flight 1 of 2
UA 1542 · Economy (K)
{b.shorty(out)}
Depart 7:05 AM   San Francisco, CA, US (SFO)
Arrive 3:41 PM   New York, NY, US (JFK)

Flight 2 of 2
UA 2291 · Economy (K)
{b.shorty(ret)}
Depart 6:15 PM   New York, NY, US (JFK)
Arrive 9:48 PM   San Francisco, CA, US (SFO)

Traveler: MAYA CHEN · MileagePlus XXXXX917
Seats: 21C / 18D

Purchase summary
Fare: $438.14
Taxes and fees: $74.26
Total charged: $512.40 (Mastercard ending in 8821)
Purchase date: {b.short(-12)}

Manage your trip: https://www.united.com/en/us/manageres/mytrips
""")
    b.email("ardent-conf", -11, (16, 22), "Hotel Ardent SoHo <reservations@hotelardent.com>", WORK_ME,
            "Your reservation is confirmed — Hotel Ardent SoHo", f"""
Dear Maya Chen,

Thank you for choosing Hotel Ardent SoHo. We look forward to welcoming you.

Confirmation #: 84417203
Check-in: {b.wlong(out)} (from 3:00 PM)
Check-out: {b.wlong(out + 2)} (by 11:00 AM)
Room: King Deluxe · 2 nights · 1 guest
Rate: $389.00 per night
Estimated total: $893.46 incl. taxes, payable at the hotel

Hotel Ardent SoHo
118 Grand St, New York, NY 10013
+1 (212) 555-0186

To modify or cancel, reply to this email or call us. Free cancellation until 48 hours before arrival.
""")
    b.email("ardent-request", -10, (9, 15), WORK_ME, "Hotel Ardent SoHo <reservations@hotelardent.com>",
            "Re: Your reservation is confirmed — Hotel Ardent SoHo", _ext("""
Hi there —

Quick request for confirmation 84417203: could I get a quiet room on a higher floor, and is early check-in possible? I land at JFK mid-afternoon and head straight in.

Thanks so much.
"""))
    b.email("ardent-reply", -10, (14, 2), "Hotel Ardent SoHo <reservations@hotelardent.com>", WORK_ME,
            "Re: Your reservation is confirmed — Hotel Ardent SoHo", """
Dear Ms. Chen,

We've noted a high-floor, quiet room on your reservation. Early check-in is subject to availability on the day — we'll do our best.

Warm regards,
Front Office, Hotel Ardent SoHo
""")


# ---------------------------------------------------------------- the past business trip (Austin)

def austin(b: Builder) -> None:
    o, r = b.AUS_OUT, b.AUS_RET
    b.email("signal-ticket", -55, (12, 30), "Signal Summit <tickets@signalsummit.io>", WORK_ME,
            "Order confirmation: Signal Summit 2026", f"""
You're going to Signal Summit 2026.

Order #SS-4417820 · placed {b.long(-55)}
1 × Full Conference Pass — {b.md(o)}–{b.md(o + 1)}, Austin Convention Center
Total: $899.00 USD
Paid with Mastercard ending 8821

Your badge will be ready at registration. Add the sessions you want in the app.

Signal Summit · 500 E Cesar Chavez St, Austin, TX 78701
""")
    b.email("southwest-conf", -40, (19, 12), "Southwest Airlines <southwestairlines@luv.southwest.com>", WORK_ME,
            f"Your trip is booked: Oakland to Austin ({b.md(o)})", f"""
Hi Maya, your trip is booked.

Confirmation # 8KQ4ZT

Departing Flight: {b.short(o)}
OAK 7:40 AM → AUS 1:05 PM
Flight #1873 · Nonstop

Returning Flight: {b.short(r)}
AUS 6:25 PM → OAK 8:10 PM
Flight #2210 · Nonstop

Passenger: Maya Chen · Rapid Rewards # 5520193874

Payment information
Air total: $386.96
Total charged: $386.96 to Mastercard ending 8821
""")
    b.email("uber-aus-1", o, (13, 48), "Uber Receipts <noreply@uber.com>", HOME_ME,
            f"Your {b.wd(o)} afternoon trip with Uber", f"""
Thanks for riding, Maya

Total $38.40
{b.long(o)}

Trip fare $29.10
Booking fee $3.30
Airport surcharge $1.00
Tip $5.00

Pickup 1:31 PM · Austin-Bergstrom International Airport (AUS), 3600 Presidential Blvd
Dropoff 1:52 PM · The Cedar Austin, 1010 W Cesar Chavez St

Paid with Visa ••••4417
""")
    b.email("square-saltember", o, (21, 37), "Salt & Ember via Square <receipts@messaging.squareup.com>", HOME_ME,
            "Receipt from Salt & Ember", f"""
Salt & Ember
Austin, TX

{b.num(o)} 9:36 PM

Smoked brisket plate      $28.00
Charred broccolini        $12.00
Mezcal negroni × 2        $30.00
Subtotal                  $70.00
Tax                        $5.78
Tip                       $10.42
Total                     $86.20

Visa ••••4417
Thanks for dining with us.
""")
    b.email("toast-tacoria", o + 1, (12, 52), "Tacoria via Toast <no-reply@toasttab.com>", HOME_ME,
            "Your receipt from Tacoria", f"""
Thank you for your order at Tacoria!

Order #218 · {b.long(o + 1)} 12:51 PM
2 × Brisket taco
1 × Elote
1 × Topo Chico

Subtotal $15.50
Tax $1.28
Tip $1.97
Total $18.75

Paid: Visa ending in 4417
""")
    b.email("cedar-folio", r, (10, 5), "The Cedar Austin <frontdesk@thecedaraustin.com>", WORK_ME,
            "Your folio from The Cedar Austin", f"""
Dear Maya Chen,

Thank you for staying with us. Your folio is below.

Guest Folio — Room 614
Arrival: {b.num(o, yy=True)}   Departure: {b.num(r, yy=True)}
Confirmation: CDR-55120

Room charge          2 nights × $259.00    $518.00
Occupancy tax                                $77.70
In-room dining                               $16.48
Total charges                               $612.18
Payment (Visa ••••4417)                    -$612.18
Balance due                                   $0.00

The Cedar Austin
1010 W Cesar Chavez St, Austin, TX 78703
""")
    b.email("uber-aus-2", r, (16, 41), "Uber Receipts <noreply@uber.com>", HOME_ME,
            f"Your {b.wd(r)} afternoon trip with Uber", f"""
Thanks for riding, Maya

Total $41.15
{b.long(r)}

Trip fare $30.85
Booking fee $3.30
Tip $7.00

Pickup 4:12 PM · Austin Convention Center, 500 E Cesar Chavez St
Dropoff 4:40 PM · Austin-Bergstrom International Airport (AUS)

Paid with Visa ••••4417
""")
    b.email("signal-invoice-req", -19, (10, 12), WORK_ME, "Signal Summit <tickets@signalsummit.io>",
            "Itemized invoice for order SS-4417820", _ext("""
Hi there —

Could you send an itemized invoice for order SS-4417820 made out to Tessellate, Inc.? Our finance team needs it for reimbursement — the order confirmation alone won't do.

Thank you — and congrats on a great summit.
"""))
    b.email("ben-austin-recap", -20, (8, 47), WORK_ME, BEN.addr, "Signal Summit recap", _col("""
Ben —

Quick recap from Austin:

- Three teams independently described the exact onboarding problem we're solving — validation for v3.
- Met Sam Whitfield (Halyard). Warm, knows the space, wants coffee — I'll keep you posted.
- Expenses coming in once I have everything together.

More at staff.
"""))


# ---------------------------------------------------------------- personal receipts, deliveries

def personal_receipts(b: Builder) -> None:
    # a personal weekend in Tahoe (loosely formatted on purpose: no "check-in" labels)
    b.email("airbnb-tahoe", -40, (20, 31), "Airbnb <automated@airbnb.com>", HOME_ME,
            "Reservation confirmed for Lakeview A-Frame", f"""
Pack your bags — your stay at Lakeview A-Frame in South Lake Tahoe is confirmed.

{b.short(-19)} – {b.short(-17)} · 2 nights · 2 guests
Host: Dana
1185 Pinecrest Way, South Lake Tahoe, CA 96150
Reservation code: HMQ4T8XZ2P

Total (USD): $486.20

Message your host to arrange arrival details.
""")
    b.email("lyft-sat", -10, (23, 58), "Lyft <no-reply@lyftmail.com>", HOME_ME,
            f"Your ride with Marco on {b.md(-10)}", f"""
Lyft ride receipt

{b.wlong(-10)}
Pickup 11:21 PM — Valencia St & 19th St, San Francisco
Drop-off 11:54 PM — Grand Ave, Oakland

Ride fare $15.40
Tip $3.00
Total charged to Visa •••• 4417: $18.40
""")
    b.email("doordash", -8, (19, 22), "DoorDash <no-reply@doordash.com>", HOME_ME,
            "Order Confirmation for Maya from Golden Lotus", f"""
Thanks for your order, Maya

Golden Lotus — Oakland
Estimated arrival 7:55 PM

1 × Tea leaf salad
1 × Garlic noodles
1 × Mohinga

Subtotal $34.50
Fees & estimated tax $4.18
Dasher tip $3.50
Total: $42.18

Order placed {b.long(-8)}
""")
    b.email("rei-order", -4, (21, 4), "REI <rei@notices.rei.com>", HOME_ME,
            "Thanks for your order #A2219974", f"""
Thanks for your order, Maya.

Order #A2219974 · {b.long(-4)}
REI Co-op Flash 22 Pack — Fjord Blue        $59.95
Smartwool Classic Hike Socks × 2             $45.90
Nalgene 32 oz Wide Mouth                     $24.10

Order total: $129.95
Shipping: Free (member)

We'll email you when it ships.
""")
    b.email("rei-shipped", -2, (15, 30), "REI <rei@notices.rei.com>", HOME_ME,
            "Your REI order has shipped", f"""
Good news — your order #A2219974 has shipped.

Carrier: UPS
Tracking number: 1Z84A7W90312264418
Estimated delivery: {b.wlong(1)}

Track your package: https://www.rei.com/order-status
""")
    b.email("amazon-order", -3, (22, 15), "Amazon.com <auto-confirm@amazon.com>", HOME_ME,
            "Your Amazon.com order #112-4471923-5518210", f"""
Hello Maya,

Thank you for shopping with us. We'll send a confirmation when your item ships.

Order #112-4471923-5518210
Placed on {b.long(-3)}

Gonex Packing Cubes, 6 Set — Navy     $24.99
Travel Toiletry Bag, Hanging          $9.98

Order Total: $34.97
Ship to: Maya Chen, 2741 Grand Ave Apt 4B, Oakland, CA 94610
""")
    b.email("amazon-delivered", -1, (14, 7), "Amazon.com <shipment-tracking@amazon.com>", HOME_ME,
            "Delivered: Your Amazon.com package", """
Hi Maya,

Your package was delivered. It was handed directly to a resident or left at the front door.

Gonex Packing Cubes, 6 Set — Navy and 1 more item
Order #112-4471923-5518210

Track package: https://www.amazon.com/gp/your-account/order-history
""")


# ---------------------------------------------------------------- bills, signature

def bills_and_admin(b: Builder) -> None:
    b.email("pge-bill", -6, (6, 40), "PG&E <customerservice@notifications.pge.com>", HOME_ME,
            "Your PG&E Energy Statement is Ready to View", f"""
Hi Maya,

Your PG&E Energy Statement is ready.

Account ending in: 4921-7
Statement date: {b.num(-6)}
Amount due: $142.37
Due date: {b.num(5)}

View and pay your bill: https://m.pge.com/bill

Thank you for being a PG&E customer.
""")
    b.email("chase-statement", -4, (7, 2), "Chase <no.reply.alerts@chase.com>", HOME_ME,
            "Your credit card statement is available", f"""
Your Chase Sapphire Preferred statement is now available.

Account ending in 4417
Statement balance: $2,184.55
Minimum payment due: $40.00
Payment due date: {b.long(8)}

Pay your bill or set up autopay at chase.com.
""")
    b.email("docusign-lease", -2, (11, 30), "Karen Liu via Docusign <dse_na2@docusign.net>", HOME_ME,
            "Please DocuSign: Lease Renewal 2027 – 2741 Grand Ave #4B", f"""
Karen Liu sent you a document to review and sign.

Please DocuSign: Lease Renewal 2027 – 2741 Grand Ave #4B

Hi Maya and Alex — here is the renewal for next year (12 months from Jan 1, rent $3,350/mo). Please review and sign by {b.long(5)} so we can lock in the rate. Thank you, Karen

REVIEW DOCUMENT: https://na2.docusign.net/Signing/EmailStart.aspx?a=7c1e2f

Bayview Property Management · 1400 Lakeshore Ave, Oakland, CA
""")
    b.email("docusign-reminder", -1, (11, 30), "Karen Liu via Docusign <dse_na2@docusign.net>", HOME_ME,
            "Reminder: Please DocuSign: Lease Renewal 2027 – 2741 Grand Ave #4B", f"""
This is a reminder that Karen Liu is waiting for your signature.

Lease Renewal 2027 – 2741 Grand Ave #4B
Requested signature by {b.long(5)}

REVIEW DOCUMENT: https://na2.docusign.net/Signing/EmailStart.aspx?a=7c1e2f
""")
    b.email("lease-question", -9, (20, 10), HOME_ME, KAREN.addr, "Lease renewal question",
            """
Hi Karen —

Thanks for sending the renewal terms. One question before we sign — is the parking spot still included at the same rate, or is that a separate line now?

Best,
Maya
""")
    b.email("lease-answer", -8, (10, 2), KAREN.addr, HOME_ME, "Re: Lease renewal question", """
Hi Maya,

Yes, the spot stays included at no extra cost. I'll send the DocuSign shortly.

Karen Liu
Bayview Property Management
""" + _quote(b, -9, (20, 10), HOME_ME, "Hi Karen —\n\nThanks for sending the renewal terms. One question before we sign — is the parking spot still included at the same rate, or is that a separate line now?\n\nBest,\nMaya"))


# ---------------------------------------------------------------- external meeting threads

def threads(b: Builder) -> None:
    t = b.TOM
    tw = b.wd(t)
    # Northwind Health — pilot review tomorrow 10:00
    b.email("nw-kickoff", -30, (9, 20), WORK_ME, PRIYA.addr, "Northwind pilot — kickoff notes", _ext("""
Hi Priya —

Thanks for a great kickoff today. A quick summary so we're aligned:

- Pilot covers the two intake teams in Fresno and Sacramento — about 60 users.
- Success = cutting intake-to-schedule time by 20% over six weeks.
- Daniel owns SSO on your side; Jordan on ours.

I'll send the weekly metrics every Friday.
"""), cc=[DANIEL.addr, JORDAN.addr])
    b.email("nw-daniel-sso", -20, (15, 5), WORK_ME, DANIEL.addr, "SSO for the pilot", _ext("""
Hi Daniel —

Following up on SSO — Jordan confirmed we support Okta via SAML, and SCIM provisioning is on the roadmap for Q1. If that works for the pilot, he'll send the metadata file today.
"""), cc=[JORDAN.addr])
    b.email("nw-wrapup", -8, (8, 14), PRIYA.addr, WORK_ME, "Pilot wrap-up — can we review results?", """
Hi Maya,

The six weeks went quickly! The intake leads are really happy — Fresno is down to about two days from referral to first visit.

Can we get a review on the calendar before the end of next week? I'd like Daniel there for the security pieces, and I need a rollout plan and pricing I can take to our CFO.

Thanks,
Priya

Priya Raman
VP Operations, Northwind Health
""", cc=[DANIEL.addr])
    b.email("nw-propose", -7, (11, 2), WORK_ME, PRIYA.addr, "Re: Pilot wrap-up — can we review results?", _ext(f"""
Hi Priya —

That's great to hear — two days is better than we hoped for.

How about {tw} {b.md(t)} at 10am? I'll bring the full pilot readout, a phased rollout plan for all six sites, and pricing. Jordan and Rosa will join from our side.
""") + _quote(b, -8, (8, 14), PRIYA.addr, "The six weeks went quickly! The intake leads are really happy.\nCan we get a review on the calendar before the end of next week?"),
            cc=[DANIEL.addr, ROSA.addr])
    b.email("nw-confirm", -6, (9, 41), PRIYA.addr, WORK_ME, "Re: Pilot wrap-up — can we review results?", f"""
{tw} at 10 works. Sending an invite now with the Zoom.

Priya
""", cc=[DANIEL.addr, ROSA.addr])
    b.email("nw-daniel-q", -3, (16, 20), DANIEL.addr, WORK_ME, "Questions before the review", """
Hi Maya,

Two things I'll need answered for our security review before we can go beyond the pilot:
1. Where is PHI stored, and is it encrypted at rest with customer-managed keys?
2. Do you have a SOC 2 Type II report we can review under NDA?

Thanks,
Daniel Okafor
IT & Security, Northwind Health
""")
    b.email("nw-daniel-a", -3, (18, 2), WORK_ME, DANIEL.addr, "Re: Questions before the review", _ext("""
Hi Daniel —

Good questions, both.

1. PHI stays in our US-West region, encrypted at rest with AES-256. Customer-managed keys are available on the enterprise tier — Jordan can walk through it.
2. Yes — our SOC 2 Type II report is current. Rosa is sending the NDA and the report today.
"""), cc=[JORDAN.addr, ROSA.addr])
    b.email("nw-deck-ask", -2, (13, 26), PRIYA.addr, WORK_ME, f"Ahead of {tw}", f"""
Hi Maya,

Ahead of {tw} — could you send over the updated pricing and the rollout plan beforehand? Our CFO, Mark, wants to skim it before the call so we can spend the time on questions.

Thanks!
Priya
""")
    b.email("nw-deck-commit", -2, (14, 5), WORK_ME, PRIYA.addr, f"Re: Ahead of {tw}", _ext(f"""
Hi Priya —

Of course. I'll send the revised deck with pricing and the rollout plan by {tw} morning — early enough for Mark to skim it before we talk.

Looking forward to it.
""") + _quote(b, -2, (13, 26), PRIYA.addr, f"Ahead of {tw} — could you send over the updated pricing and the rollout plan beforehand?"))

    # Sam Whitfield (Halyard Ventures) — coffee tomorrow 2pm
    b.email("sam-intro", -5, (17, 33), SAM.addr, WORK_ME, "Great meeting you at Signal", """
Maya,

Really enjoyed our conversation at Signal Summit about intake workflows — you clearly know the space cold. Would love to grab coffee and hear more about what Tessellate is building. Any time next week or the one after?

Sam

Sam Whitfield
Partner, Halyard Ventures
""")
    b.email("sam-reply", -5, (20, 40), WORK_ME, SAM.addr, "Re: Great meeting you at Signal", _ext(f"""
Hi Sam —

Likewise — that conversation stuck with me. {tw} {b.md(t)} at 2pm works if you're in the city. Linden Coffee on Hayes is close to our office.
"""))
    b.email("sam-confirm", -4, (8, 15), SAM.addr, WORK_ME, "Re: Great meeting you at Signal", f"""
Perfect, see you at Linden at 2 on {tw}. I'll send a placeholder.

Sam
""")

    # Meridian Freight — onsite in New York during the trip
    o = b.OUT
    b.email("meridian-invite", -16, (10, 0), TOM.addr, WORK_ME, "Onsite in New York?", f"""
Hi Maya,

Now that the renewal is signed, Ruth and I would love to have you in New York for a working session with our dispatch team — we have a lot of feedback on the new scheduling views. Would the week of {b.md(o - 1)} work?

Best,
Tom

Tom Becker
Director of Operations, Meridian Freight
55 Water St, New York, NY
""", cc=[RUTH.addr])
    b.email("meridian-yes", -15, (9, 12), WORK_ME, TOM.addr, "Re: Onsite in New York?", _ext(f"""
Hi Tom —

I'd love that. How about {b.wd(o + 1)} {b.md(o + 1)}, 10 to 12? I'll fly in the day before — the timing lines up with a ProductLed panel I'm doing that week.
"""), cc=[RUTH.addr])
    b.email("meridian-flights", -11, (15, 40), WORK_ME, TOM.addr, "Re: Onsite in New York?", _ext(f"""
Hi Tom —

All booked — I land at JFK {b.wd(o)} afternoon and I'm staying in SoHo, so I'll come straight to Water St on {b.wd(o + 1)} morning.
"""))
    b.email("meridian-agenda", -3, (11, 18), TOM.addr, WORK_ME, f"Agenda for {b.wd(o + 1)}", f"""
Hi Maya,

Agenda for {b.wd(o + 1)} (10am–12pm, 32nd floor):
- 10:00 Dispatch team walkthrough (Ruth)
- 10:45 Scheduling views — what's working, what's not
- 11:30 Q1 roadmap and the API

Visitor badge will be at the front desk under your name.

Tom
""", cc=[RUTH.addr])
    b.email("meridian-agenda-re", -3, (13, 2), WORK_ME, TOM.addr, f"Re: Agenda for {b.wd(o + 1)}", _ext("""
Hi Tom —

Looks great. I'll bring the Q1 roadmap, and I'll share the scheduling usage numbers with you and Ruth before I fly out so the team can look ahead of time.
"""), cc=[RUTH.addr])

    # PM candidate, recruiter
    b.email("grace-sched", -12, (10, 30), WORK_ME, GRACE.addr, "Tessellate — final round", _ext(f"""
Hi Grace —

Thanks again for your time with the team. We'd love to have you back for the final conversation with me — would {b.wd(2)} {b.md(2)} at 1pm work? It's an hour, mostly a product case and time for your questions.
"""))
    b.email("grace-yes", -11, (8, 2), GRACE.addr, WORK_ME, "Re: Tessellate — final round", """
Hi Maya, that works perfectly. Looking forward to it!

Grace
""")
    b.email("marcus-ref", -17, (12, 0), MARCUS.addr, WORK_ME, "Reference for Dev Mehta", """
Hi Maya,

Dev Mehta listed you as a reference for a Senior PM role. Would you have 15 minutes this week for a quick call?

Best,
Marcus Hill
Foundry Talent
""")
    b.email("marcus-ref-re", -17, (14, 30), WORK_ME, MARCUS.addr, "Re: Reference for Dev Mehta", _ext("""
Hi Marcus —

Happy to — Dev is one of the best PMs I've worked with. Thursday after 3 works; send whatever time is easiest.
"""))


# ---------------------------------------------------------------- colleagues

def colleagues(b: Builder) -> None:
    t = b.TOM
    b.email("ben-board", -1, (9, 5), BEN.addr, WORK_ME, "Board deck — product section", """
Maya, can you own the product section of the Q4 board deck? 4–5 slides: what shipped, the Northwind pilot, the v3 bet. Need it by Friday so I can stitch it together over the weekend.

Ben
""")
    b.email("ben-board-re", -1, (9, 31), WORK_ME, BEN.addr, "Re: Board deck — product section", _col("""
Ben —

Yes. I'll have the product section to you by Friday — draft outline is already in the shared folder if you want to react early.
"""))
    b.email("ben-update", -8, (17, 50), WORK_ME, BEN.addr, "Product update — week of the pilot wrap", _col("""
Ben —

Quick update:

- Northwind pilot closed out strong — Fresno intake-to-visit is ~2 days. Review is on the calendar.
- Onboarding v3: design is ~80%; Jordan's estimate is 5 sprints. Tight but doable for a Q1 launch.
- Hiring: Grace Kim is in the final round. Strong on discovery.

Nothing blocked.
"""))
    b.email("jordan-est", -6, (11, 15), JORDAN.addr, WORK_ME, "v3 estimates", """
Maya — rough estimates for onboarding v3 attached. 5 sprints if we cut the CSV importer, 7 with it. My vote is to cut it and ship the guided setup first.

J
""", attachments=True)
    b.email("jordan-est-re", -6, (12, 2), WORK_ME, JORDAN.addr, "Re: v3 estimates", _col("""
Jordan —

Agree — cut the importer. Let's lock scope at our 1:1 and I'll take it to Ben.
"""))
    b.email("jordan-1on1", -1, (16, 45), WORK_ME, JORDAN.addr, f"1:1 {b.wd(t)}", _col("""
Jordan —

For tomorrow: v3 scope lock, the PM hiring loop, and Daniel's security questions. Anything else you want on there?
"""))
    b.email("jordan-standup", -16, (18, 2), WORK_ME, JORDAN.addr, "standup tmrw", _col("""
Jordan —

Can you run standup tomorrow? I'm on a customer call until 10.
"""))
    b.email("aisha-review", -4, (15, 10), AISHA.addr, WORK_ME, "Onboarding v3 — review deck", """
Hi Maya! Review deck for onboarding v3 is in Figma. Big changes: the guided setup is now 3 steps instead of 5, and empty states have real sample data. Would love your eyes before the design review.

Aisha
""")
    b.email("aisha-review-re", -4, (17, 20), WORK_ME, AISHA.addr, "Re: Onboarding v3 — review deck", _col("""
Aisha —

Love the 3-step setup — this is the version. Two notes: the sample data should feel like a clinic, not a warehouse, and let's make "skip for now" more visible. Rest is great.
"""))
    b.email("aisha-thanks", -11, (18, 30), WORK_ME, AISHA.addr, "thank you", _col("""
Aisha —

Thank you for jumping on the Meridian mockups on short notice. They landed really well with Tom.
"""))
    b.email("rosa-pricing", -3, (10, 5), ROSA.addr, WORK_ME, "Northwind pricing", """
Hey Maya — for Northwind I'm thinking $38/seat/month for the 6-site rollout with a 10% multi-year discount. Thoughts before we put it in the deck?

Rosa
""")
    b.email("rosa-pricing-re", -3, (10, 48), WORK_ME, ROSA.addr, "Re: Northwind pricing", _col("""
Rosa —

$38 works. Let's offer the discount for a 2-year term rather than 3 — they'll push on it either way. Also please send Daniel the NDA + SOC 2 report today.
"""))
    b.email("rosa-meridian", -10, (16, 15), WORK_ME, ROSA.addr, "Meridian renewal", _col("""
Rosa —

Nice work getting Meridian renewed early. Tom specifically called out how easy you made it.
"""))
    b.email("team-release", -15, (16, 0), WORK_ME, "Tessellate Team <team@tessellate.io>", "Release notes — onboarding v2.4", _col("""
Team —

v2.4 is out. Highlights:

- Faster CSV import (about 3× on big files)
- Saved views for schedulers
- Fixed the timezone bug on recurring visits — thank you, Jordan

Customer-facing notes go out Monday.
"""))
    b.email("all-hands", -2, (9, 0), "Ben Carter <ben@tessellate.io>", "Tessellate Team <team@tessellate.io>",
            "All hands this Friday", """
Team,

All hands this Friday at 4pm in the big room. Pizza, Q4 goals, and a demo from the onboarding squad.

Ben
""")


# ---------------------------------------------------------------- family and friends (email)

def family_and_friends(b: Builder) -> None:
    b.email("mom-thanksgiving", -6, (19, 30), MOM.addr.replace("Mom", "Linda Chen"), HOME_ME, "Thanksgiving",
            """
Hi sweetie,

Dad and I are hoping you and Alex can come down for Thanksgiving this year. Lily says she might fly in too. Let me know so I can plan the food!

Love,
Mom
""")
    b.email("mom-thanksgiving-re", -5, (21, 12), HOME_ME, "Linda Chen <linda.chen58@yahoo.com>", "Re: Thanksgiving",
            """
Hi Mom —

Yes, we'll be there — we're thinking Wednesday night through Sunday. Alex wants to make his pie again, so don't buy one.

Love,
Maya
""")
    b.email("lily-email", -13, (12, 40), HOME_ME, LILY.addr, "nyc", f"""
Lil —

I'm in New York {b.wd(b.OUT)} {b.md(b.OUT)} to {b.wd(b.RET)} {b.md(b.RET)} for work. Dinner {b.wd(b.OUT + 1)}? I'll come to you.

xo M
""")
    b.email("nina-bishop", -7, (20, 5), NINA.addr, HOME_ME, "Bishop in November?", """
Hey Maya,

Thinking Bishop the weekend before Thanksgiving — I can get the campsite at the Pit. You in? Alex too obviously.

Nina
""")
    b.email("nina-bishop-re", -7, (21, 30), HOME_ME, NINA.addr, "Re: Bishop in November?", """
Hi Nina —

Yes — count us both in. I'll handle food if you grab the site.

Maya
""")


# ---------------------------------------------------------------- newsletters / promos / notifications

NOISE = [
    ("The Product Brief <hello@productbrief.co>", "This week: pricing pages that convert, and why onboarding is the new growth",
     "Issue #212\n\nThis week we look at five pricing pages that convert, and why onboarding is the new growth loop.\n\n1. Notion's new tiers\n2. The 'aha moment' myth\n3. Interview: the PM behind Linear's onboarding\n\nRead in browser · Unsubscribe"),
    ("LinkedIn <messages-noreply@linkedin.com>", "You appeared in 14 searches this week",
     "Maya, you appeared in 14 searches this week.\nSee who's looking: recruiters, product leaders and founders.\n\nTry Premium free for 1 month — then $39.99/month.\n\nUnsubscribe · Help"),
    ("Figma <hello@figma.com>", "What's new in Figma: Dev Mode updates",
     "New in Figma this month: annotations in Dev Mode, faster variables, and a refreshed prototyping panel.\n\nSee what's new →\n\nUnsubscribe"),
    ("United MileagePlus <mileageplus@news.united.com>", "Maya, fly to Hawaii from $199 one way",
     "Escape to the islands. Fares from SFO to Honolulu (HNL) starting at $199 one way. Book by Sunday.\n\nEarn 2x miles on every flight this fall.\n\nTerms apply. Unsubscribe"),
    ("Medium Daily Digest <noreply@medium.com>", "Stories for Maya Chen",
     "Today's highlights\n\nThe PM's guide to saying no — 7 min read\nI deleted our roadmap. Here's what happened — 5 min read\nWhy B2B onboarding still sucks — 9 min read\n\nUnsubscribe"),
    ("REI Co-op <rei@notices.rei.com>", "Up to 30% off fall gear — members save more",
     "The Fall Sale is here. Up to 30% off jackets, packs and camp gear. Members get an extra 20% off one full-price item.\n\nShop now · Sale ends Monday · Unsubscribe"),
    ("Zillow <instant-updates@mail.zillow.com>", "New listings in Oakland",
     "3 new homes match your search 'Oakland, Grand Lake'\n\n$1,150,000 · 3 bd · 2 ba · 1,620 sqft\n$895,000 · 2 bd · 2 ba · 1,104 sqft\n\nView all · Unsubscribe"),
    ("Spotify <no-reply@spotify.com>", "Your Release Radar is ready",
     "New music from artists you follow: Japanese Breakfast, Big Thief, Khruangbin.\n\nListen now\n\nUnsubscribe"),
    ("Airbnb <discover@airbnb.com>", "Plan your next getaway",
     "Cozy cabins near Lake Tahoe from $189/night. Check in Friday, check out Sunday — weekends fill up fast.\n\nExplore stays · Unsubscribe"),
    ("Second Order <secondorder@substack.com>", "The unbundling of the clinic front desk",
     "Every clinic front desk runs on six tools and a whiteboard. That's changing — here's who is winning.\n\nRead on Substack · Unsubscribe"),
    ("Product Hunt Daily <hello@digest.producthunt.com>", "Top products today",
     "#1 Cursorful — Your screen, explained\n#2 Pagecraft — Landing pages from a sentence\n#3 Inbox Zero AI\n\nUnsubscribe"),
    ("Sweetgreen <hello@sweetgreen.com>", "A new fall bowl just dropped",
     "Meet the Harvest Bowl: roasted squash, apples, wild rice. Order ahead in the app — $5 off orders over $20 this week.\n\nUnsubscribe"),
    ("Nextdoor <reply@rs.email.nextdoor.com>", "Trending in Grand Lake",
     "Lost cat near Lakeshore (orange tabby) · Farmers market moves to Saturday · Recommendations for a plumber?\n\nUnsubscribe"),
    ("Eventbrite <noreply@event.eventbrite.com>", "Events near you this weekend",
     "Bay Area Product Meetup · Oakland Night Market · Jazz at Yoshi's\n\nGet tickets · Unsubscribe"),
    ("Google <no-reply@accounts.google.com>", "Security alert",
     "A new sign-in on Mac\n\nmaya.chen.oak@gmail.com\nWe noticed a new sign-in to your Google Account on a Mac device. If this was you, you don't need to do anything.\n\nCheck activity"),
    ("Lenny's Podcast <lenny@substack.com>", "New episode: How Figma builds product",
     "This week: a deep dive into Figma's product reviews, critique culture and how they decide what not to build.\n\nListen · Unsubscribe"),
    ("Notion <team@makenotion.com>", "Notion Calendar is now in your sidebar",
     "Your schedule and your docs, side by side. Try it free.\n\nUnsubscribe"),
    ("Delta Air Lines <deltaairlines@t.delta.com>", "Fall fare sale: SkyMiles members save",
     "Fares from $89 each way. Fly to Seattle (SEA), Denver (DEN) and more. Book by Thursday.\n\nUnsubscribe"),
    ("Clinic Ops Weekly <news@clinicopsweekly.com>", "Intake is the bottleneck nobody measures",
     "This week: a survey of 400 clinics found intake-to-first-visit averages 9 days. Here's what the fastest 10% do.\n\nUnsubscribe"),
    ("Strava <no-reply@strava.com>", "Your weekly summary",
     "You recorded 2 activities this week: 1 ride, 1 hike. Total 3h 12m.\n\nUnsubscribe"),
    ("Apple <no_reply@email.apple.com>", "Your Apple Account sign-in",
     "Your Apple Account was used to sign in to iCloud on a Mac.\nIf this was you, no action is needed."),
    ("Calm <hello@calm.com>", "Sleep better tonight",
     "New Sleep Stories this week. Start your free trial of Calm Premium — $69.99/year after the trial.\n\nUnsubscribe"),
    ("The Daily Stack <brief@dailystack.news>", "Markets, AI chips, and a very good dog",
     "Good morning. Markets closed mixed. A chip startup raised $400M. And a golden retriever was elected mayor (again).\n\nUnsubscribe"),
    ("Warby Parker <hello@warbyparker.com>", "Time for an eye exam?",
     "It's been a year since your last exam. Book at our Rockridge store.\n\nUnsubscribe"),
]


def noise(b: Builder) -> None:
    rng = b.rng
    for i, (frm, subj, body) in enumerate(NOISE):
        off = -1 - (i * 37 % 29)
        hm = (rng.randint(5, 21), rng.randint(0, 59))
        to = HOME_ME if i % 3 else WORK_ME
        if "linkedin" in frm.lower() or "product brief" in frm.lower() or "clinic ops" in frm.lower():
            to = WORK_ME
        b.email(f"noise-{i:02d}", off, hm, frm, to, subj, body)
    # recurring newsletter, a second issue so it looks habitual
    b.email("noise-brief-2", -15, (6, 0), NOISE[0][0], WORK_ME, "This week: the death of the demo call",
            "Issue #211\n\nBuyers don't want demos anymore — they want sandboxes. We look at four companies doing it well.\n\nRead in browser · Unsubscribe")


__all__ = ["build", "ME", "WORK", "PERSONAL"]
