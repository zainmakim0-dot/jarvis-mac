"""Rule extraction on varied real-world phrasings (no model involved)."""
from datetime import datetime

import pytest

from jarvis.intel import extract as X

REF = datetime(2026, 10, 21, 9, 0).timestamp()


def ex(body, title="", author=None, kind="email", meta=None, ts=REF):
    return X.extract_text(body, title=title, author=author, ts=ts, kind=kind, meta=meta)


# ---------------------------------------------------------------- money

@pytest.mark.parametrize("text,amount,cur", [
    ("Total $1,234.56", 1234.56, "USD"), ("US$19.99 plus tax", 19.99, "USD"), ("€12,50 per month", 12.5, "EUR"),
    ("1.234,56 EUR", 1234.56, "EUR"), ("£11.99/month", 11.99, "GBP"), ("12.00 USD", 12.0, "USD"),
    ("CA$45", 45.0, "CAD"), ("USD 59.88", 59.88, "USD"), ("¥1,200", 1200.0, "JPY"),
])
def test_money(text, amount, cur):
    m = X.find_money(text)
    assert m and m[0].amount == amount and m[0].currency == cur


def test_money_ignores_card_digits_and_times():
    assert X.find_money("Visa ending in 4417 at 7:05 AM, flight UA 1542") == []


# ---------------------------------------------------------------- subscriptions

def test_spotify_day_month_year_and_pounds():
    r = ex("Hi, your Premium Individual plan will renew on 3 November 2026. You'll be charged £11.99/month.\n"
           "Manage your account: https://www.spotify.com/account/", title="Your plan renews soon",
           author="Spotify <no-reply@spotify.com>")
    s = r["subscription"][0]
    assert s == {"service": "Spotify", "amount": 11.99, "currency": "GBP", "period": "monthly",
                 "renews_on": "2026-11-03", "manage_url": "https://www.spotify.com/account/"}


def test_trial_ending_and_yearly():
    r = ex("Your free trial ends on Oct 30. After that, Disney+ Premium is $139.99/year unless you cancel.",
           author="Disney+ <disneyplus@mail.disneyplus.com>")
    s = r["subscription"][0]
    assert s["renews_on"] == "2026-10-30" and s["amount"] == 139.99 and s["period"] == "yearly"
    assert s["service"] == "Disney+" and s["manage_url"].startswith("https://www.disneyplus.com")


def test_numeric_dates_and_auto_renew():
    r = ex("Your membership is set to auto-renew. Next billing date: 11/05/2026. Amount: $29.00 (billed monthly)",
           author="Equinox Billing <billing@equinox.com>")
    s = r["subscription"][0]
    assert (s["service"], s["renews_on"], s["amount"], s["period"]) == ("Equinox", "2026-11-05", 29.0, "monthly")


def test_price_change_from_to():
    r = ex("We're updating your plan price from $15.49 to $17.99/month, starting with your next billing date, "
           "November 2, 2026.", author="Netflix <info@account.netflix.com>")
    s = r["subscription"][0]
    assert s["amount"] == 17.99 and s["previous_amount"] == 15.49 and s["renews_on"] == "2026-11-02"


def test_promo_is_not_a_subscription():
    r = ex("Try Premium free for 1 month — then $39.99/month. Upgrade now! Unsubscribe",
           title="You appeared in 14 searches", author="LinkedIn <messages-noreply@linkedin.com>")
    assert "subscription" not in r


def test_lease_renewal_is_not_a_subscription():
    r = ex("Here is the renewal for next year (12 months from Jan 1, rent $3,350/mo). Please review and sign by "
           "October 26.", title="Please DocuSign: Lease Renewal 2027", author="Karen Liu via Docusign <dse@docusign.net>")
    assert "subscription" not in r and r["signature"][0]["due"] == "2026-10-26"


# ---------------------------------------------------------------- flights

def test_compact_one_line_flight():
    r = ex("Your Delta itinerary\nDL1984 JFK-LAX 10/30/2026 6:00pm - 9:15pm\nConfirmation: GH7Q2L",
           author="Delta Air Lines <DeltaAirLines@t.delta.com>")
    f = r["flight"][0]
    assert f == {"airline": "Delta Air Lines", "flight_number": "DL 1984", "from": "JFK", "to": "LAX",
                 "depart": "2026-10-30T18:00", "arrive": "2026-10-30T21:15", "confirmation": "GH7Q2L"}


def test_table_with_several_legs_in_one_paragraph_and_redeye():
    body = ("American Airlines — Record locator: QWERTY\n"
            "AA 100  JFK → LHR  Fri, Nov 6  10:30 PM – 10:40 AM\n"
            "AA 101  LHR → JFK  Sun, Nov 15  11:55 AM – 3:00 PM\n")
    fl = {f["flight_number"]: f for f in ex(body, title="Your trip")["flight"]}
    assert fl["AA 100"]["from"] == "JFK" and fl["AA 100"]["to"] == "LHR"
    assert fl["AA 100"]["depart"] == "2026-11-06T22:30" and fl["AA 100"]["arrive"] == "2026-11-07T10:40"
    assert fl["AA 101"]["depart"] == "2026-11-15T11:55" and fl["AA 101"]["confirmation"] == "QWERTY"


def test_flight_number_after_details_and_airline_from_sender():
    body = ("Confirmation # 8KQ4ZT\n\nDeparting Flight: Mon, Nov 2\nOAK 7:40 AM → AUS 1:05 PM\nFlight #1873 · Nonstop\n\n"
            "Returning Flight: Wed, Nov 4\nAUS 6:25 PM → OAK 8:10 PM\nFlight #2210 · Nonstop")
    fl = ex(body, author="Southwest Airlines <southwestairlines@luv.southwest.com>")["flight"]
    assert [(f["flight_number"], f["from"], f["to"], f["depart"]) for f in fl] == [
        ("WN 1873", "OAK", "AUS", "2026-11-02T07:40"), ("WN 2210", "AUS", "OAK", "2026-11-04T18:25")]


def test_flight_k_of_n_is_not_a_flight_number():
    r = ex("Flight 1 of 2\nUA 1542 · Economy\nTue, Oct 27, 2026\nDepart 7:05 AM San Francisco (SFO)\n"
           "Arrive 3:41 PM New York (JFK)", title="Trip confirmation")
    assert [f["flight_number"] for f in r["flight"]] == ["UA 1542"]


def test_marketing_fares_are_not_flights():
    r = ex("Fly to Hawaii from $199. Fares from SFO to HNL. Book by Sunday. Unsubscribe",
           author="United MileagePlus <mileageplus@news.united.com>", title="Fly to Hawaii")
    assert r == {}


# ---------------------------------------------------------------- hotels, cars

def test_marriott_style_confirmation():
    body = ("Thank you for choosing The Westin Copley Place.\nConfirmation Number: 71234567\n"
            "Check-In: Friday, November 13, 2026\nCheck-Out: Sunday, November 15, 2026\n"
            "10 Huntington Ave, Boston, MA 02116\n2 nights, 1 room")
    h = ex(body, author="Marriott Bonvoy <reservations@res.marriott.com>")["hotel"][0]
    assert h["name"] == "The Westin Copley Place" and h["confirmation"] == "71234567"
    assert (h["check_in"], h["check_out"]) == ("2026-11-13", "2026-11-15")
    assert h["address"] == "10 Huntington Ave, Boston, MA 02116" and h["city"] == "Boston"


def test_airbnb_checkout_one_word_and_nights_fallback():
    h = ex("Your reservation is confirmed. Check-in Thu, Nov 5 · Checkout Sun, Nov 8 · 3 nights",
           author="Airbnb <automated@airbnb.com>", title="Reservation confirmed")["hotel"][0]
    assert (h["check_in"], h["check_out"]) == ("2026-11-05", "2026-11-08")
    h2 = ex("Hotel Nikko San Francisco — your stay. Arrival: 11/20/2026 · 2 nights. Confirmation: NK88821",
            title="Reservation")["hotel"][0]
    assert (h2["name"], h2["check_in"], h2["check_out"]) == ("Hotel Nikko San Francisco", "2026-11-20", "2026-11-22")


def test_flight_checkin_reminder_is_not_a_hotel():
    r = ex("Check-in is now open for UA 1542 SFO → JFK on Tue, Oct 27. Check in online.", title="Check in now")
    assert "hotel" not in r


def test_car_rental():
    body = ("Your Hertz reservation is confirmed. Confirmation number: H8392011\n"
            "Pick Up: Tue, Oct 27, 2026 4:30 PM\nPick-up location: JFK Airport\nReturn: Fri, Oct 30, 2026 3:00 PM")
    c = ex(body, author="Hertz <reservations@emails.hertz.com>")["car"][0]
    assert c == {"company": "Hertz", "pickup": "2026-10-27T16:30", "dropoff": "2026-10-30T15:00",
                 "location": "JFK Airport", "confirmation": "H8392011"}


def test_uber_pickup_is_not_a_car_rental():
    r = ex("Thanks for riding\nTotal $38.40\nPickup 1:31 PM · Airport\nDropoff 1:52 PM", author="Uber Receipts <noreply@uber.com>")
    assert "car" not in r and r["receipt"][0]["merchant"] == "Uber" and r["receipt"][0]["category"] == "transport"


# ---------------------------------------------------------------- receipts, bills, deliveries

def test_square_receipt_total_not_subtotal():
    body = "Salt & Ember\n10/01/2026\nSubtotal $70.00\nTax $5.78\nTip $10.42\nTotal $86.20"
    r = ex(body, title="Receipt from Salt & Ember", author="Salt & Ember via Square <receipts@messaging.squareup.com>")
    assert r["receipt"][0] | {} == {"merchant": "Salt & Ember", "amount": 86.2, "currency": "USD",
                                     "date": "2026-10-21", "category": "meals", "business": False}


def test_lyft_total_charged_to_card():
    r = ex("Ride fare $15.40\nTip $3.00\nTotal charged to Visa •••• 4417: $18.40", author="Lyft <no-reply@lyftmail.com>",
           title="Your ride with Marco")
    assert r["receipt"][0]["amount"] == 18.4


def test_receipt_to_work_address_is_business():
    it = {"id": 1, "kind": "email", "title": "Your receipt", "body": "Thanks for your order\nOrder total: $49.00",
          "author": "Figma <billing@figma.com>", "ts": REF, "meta": {"account": "me@acme.io"}, "participants": ["me@acme.io"]}
    found, _ = X.rules_for(it, X.Ctx({"me@acme.io"}, {"me@acme.io"}, {"acme.io"}))
    rc = next(f for f in found if f.kind == "receipt").data
    assert rc["business"] and rc["business_reasons"] == ["work_account"]


def test_promo_with_prices_is_not_a_receipt():
    r = ex("Up to 30% off. Order total over $100 ships free. Shop now · Unsubscribe", title="Fall Sale",
           author="REI Co-op <rei@notices.rei.com>")
    assert r == {}


def test_bill_and_statement():
    b = ex("Amount due: $142.37\nDue date: 10/26/2026", title="Your PG&E Energy Statement is Ready",
           author="PG&E <customerservice@notifications.pge.com>")["bill"][0]
    assert b == {"payee": "PG&E", "amount": 142.37, "currency": "USD", "due": "2026-10-26"}
    c = ex("Statement balance: $2,184.55\nMinimum payment due: $40.00\nPayment due date: November 8, 2026",
           title="Statement available", author="Chase <no.reply.alerts@chase.com>")["bill"][0]
    assert (c["amount"], c["minimum"], c["due"]) == (2184.55, 40.0, "2026-11-08")


def test_delivery_relative_eta():
    d = ex("Your package is out for delivery and arriving today by 8pm. Tracking number: 9400111899223344556677 (USPS)",
           title="Out for delivery", author="Etsy <transaction@etsy.com>")["delivery"][0]
    assert d["status"] == "out_for_delivery" and d["eta"] == "2026-10-21" and d["carrier"] == "USPS"


# ---------------------------------------------------------------- commitments

def test_commitments_only_from_own_text_and_relative_to_sent_date():
    sent_ts = datetime(2026, 10, 19, 14, 0).timestamp()   # a Monday
    body = ("Hi Priya —\n\nI'll send the revised deck by Thursday morning — early enough to skim.\n"
            "I'll send the metrics every Friday.\n\nBest,\nMaya\n\n"
            "On Mon, Oct 19, 2026 at 1:26 PM Priya Raman <p@x.com> wrote:\n> I'll review it by Friday.")
    r = ex(body, title="Re: deck", author="Maya Chen <maya@acme.io>",
           meta={"from_me": True, "to": ["Priya Raman <p@x.com>"]}, ts=sent_ts)
    assert r["task"] == [{"text": "I'll send the revised deck by Thursday morning", "due": "2026-10-22",
                          "from": "Priya Raman"}]


def test_commitments_in_messages_need_me_lines_date_optional():
    body = ("Alex Rivera: i'll book dinner for friday\nMe: ok\nMe: i'll pick up the cake tomorrow\n"
            "Me: i'll do the dishes")
    r = ex(body, title="Alex Rivera", kind="message")
    tasks = [{k: v for k, v in t.items() if k != "line"} for t in r["task"]]
    assert tasks == [{"text": "I'll pick up the cake tomorrow", "due": "2026-10-22", "from": "Alex Rivera"},
                     {"text": "I'll do the dishes", "from": "Alex Rivera"}]     # no date: still a task


def test_received_mail_makes_no_tasks():
    r = ex("I'll send you the contract by Friday.", title="contract", author="Sam <sam@vc.com>")
    assert "task" not in r


# ---------------------------------------------------------------- trip keys

@pytest.mark.parametrize("dest,d,key", [
    ("JFK", "2026-10-27", "trip:new-york:2026-10-27"), ("EWR", "2026-10-27T07:05", "trip:new-york:2026-10-27"),
    ("New York, NY", "2026-10-27", "trip:new-york:2026-10-27"), ("aus", "2026-09-28", "trip:austin:2026-09-28"),
    ("South Lake Tahoe, CA 96150", "2026-10-02", "trip:south-lake-tahoe:2026-10-02"),
])
def test_trip_key(dest, d, key):
    assert X.trip_key(dest, d) == key


def test_brand_cleanup():
    assert X.brand("Uber Receipts <noreply@uber.com>") == "Uber"
    assert X.brand("Salt & Ember via Square <receipts@messaging.squareup.com>") == "Salt & Ember"
    assert X.brand("Amazon.com <auto-confirm@amazon.com>") == "Amazon"
    assert X.brand("noreply@hulu.com") == "Hulu"
