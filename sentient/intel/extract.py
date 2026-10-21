"""Structured extraction: subscriptions, flights, hotels, cars, receipts, tasks, meetings (+ bills,
deliveries and signature requests for the digest).

    extract_pending(progress=None, limit=None) -> int     items processed (extracted_at was NULL)

Pipeline per item: regex/heuristic rules first; then, only for items a keyword prefilter flags
(transactional words + a money amount / flight number / date) whose flagged categories the rules
did not fully cover, one LLM call (role "fast", JSON). LLM output is validated and normalised into
the exact `data` shapes in docs/DESIGN.md, and anything that does not appear in the source text
(amounts, flight numbers, confirmation codes) is dropped. If the model is unavailable the rules'
results stand. Every processed item gets `extracted_at`, even when nothing was found, so re-running
only touches new or changed items.

Data shapes (DESIGN.md) — extra keys are additive and optional:
    subscription {service, amount, currency, period, renews_on, manage_url?, last_used?, previous_amount?}
    flight       {airline, flight_number "UA 1542", from, to, depart ISO, arrive ISO, confirmation, passenger?}
                 (depart/arrive are the wall-clock times printed on the ticket, local to each airport)
    hotel        {name, address, check_in, check_out, confirmation, city?}
    car          {company, pickup ISO, dropoff ISO, location, confirmation}
    receipt      {merchant, amount, currency, date, category, business, trip_key?, business_reasons?}
    task         {text, due?, from?}          only the user's own commitments (from_me mail, "Me:" lines)
    meeting      {title, start, end, location, attendees, external, organizer?, calendar, url?}  (events)
    bill         {payee, amount, currency, due, minimum?, autopay?}
    delivery     {merchant, status: shipped|out_for_delivery|delivered, eta?, carrier?, tracking?}
    signature    {document, from, due?, url?}
`ts` is the date that matters: renewal, departure, check-in, pickup, purchase, due, eta, start.

Trip keys
    trip_key(dest, date) -> "trip:<dest-slug>:<YYYY-MM-DD>"
        dest: an IATA code ("JFK") or a place ("New York, NY"). Airports map to their city
        (JFK/LGA/EWR -> "new-york", AUS -> "austin"); places are slugified (first comma-part,
        lowercase, hyphens). date: the first day of the trip — the outbound flight's departure
        date, or the hotel check-in / car pickup date for trips without flights.
    trip_windows() -> [{key, dest, start, end, flights, hotels, cars, work, item_ids}]
        groups flight/hotel/car extractions: a trip starts at a flight and ends at the next flight
        back to the same metro within 21 days; hotels/cars starting inside a trip join it; the rest
        become their own trips. `work` is true when the trip has work context (booked through a
        work address, or work-calendar events / work attendees during it).
    After each run, receipts dated inside a trip (or coming from the trip's own booking emails)
    get `trip_key`, and `business` becomes true when the trip is a work trip. Receipts are also
    business when they arrived at a work address or are conference purchases.
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.utils import parseaddr
from typing import Callable

from .. import config, db, models, store
from . import dates as D

LAST_STATS: dict = {}

CONSUMER_DOMAINS = {
    "gmail.com", "googlemail.com", "icloud.com", "me.com", "mac.com", "yahoo.com", "ymail.com", "outlook.com",
    "hotmail.com", "live.com", "msn.com", "aol.com", "proton.me", "protonmail.com", "fastmail.com", "hey.com",
    "gmx.com", "zoho.com", "comcast.net", "att.net", "verizon.net", "sbcglobal.net",
}

# ---------------------------------------------------------------- reference data

AIRLINES = {
    "UA": "United Airlines", "AA": "American Airlines", "DL": "Delta Air Lines", "WN": "Southwest Airlines",
    "B6": "JetBlue", "AS": "Alaska Airlines", "NK": "Spirit Airlines", "F9": "Frontier Airlines",
    "HA": "Hawaiian Airlines", "G4": "Allegiant Air", "SY": "Sun Country Airlines", "MX": "Breeze Airways",
    "XP": "Avelo Airlines", "AC": "Air Canada", "WS": "WestJet", "BA": "British Airways", "VS": "Virgin Atlantic",
    "AF": "Air France", "KL": "KLM", "LH": "Lufthansa", "LX": "Swiss", "IB": "Iberia", "EI": "Aer Lingus",
    "EK": "Emirates", "QR": "Qatar Airways", "EY": "Etihad Airways", "SQ": "Singapore Airlines",
    "CX": "Cathay Pacific", "NH": "ANA", "JL": "Japan Airlines", "QF": "Qantas", "NZ": "Air New Zealand",
    "TK": "Turkish Airlines", "AM": "Aeromexico", "AV": "Avianca", "LA": "LATAM", "CM": "Copa Airlines",
    "AY": "Finnair", "SK": "SAS", "TP": "TAP Air Portugal", "KE": "Korean Air", "OZ": "Asiana Airlines",
    "BR": "EVA Air", "CI": "China Airlines", "FI": "Icelandair", "U2": "easyJet", "FR": "Ryanair",
    "VY": "Vueling", "AZ": "ITA Airways",
}
_AIRLINE_NAMES = {
    "united": "UA", "american airlines": "AA", "american": "AA", "delta": "DL", "southwest": "WN", "jetblue": "B6",
    "alaska": "AS", "spirit": "NK", "frontier": "F9", "hawaiian": "HA", "allegiant": "G4", "sun country": "SY",
    "breeze": "MX", "avelo": "XP", "air canada": "AC", "westjet": "WS", "british airways": "BA",
    "virgin atlantic": "VS", "air france": "AF", "klm": "KL", "lufthansa": "LH", "swiss": "LX", "iberia": "IB",
    "aer lingus": "EI", "emirates": "EK", "qatar": "QR", "etihad": "EY", "singapore airlines": "SQ",
    "cathay": "CX", "japan airlines": "JL", "qantas": "QF", "air new zealand": "NZ", "turkish airlines": "TK",
    "aeromexico": "AM", "avianca": "AV", "latam": "LA", "copa": "CM", "finnair": "AY", "icelandair": "FI",
    "korean air": "KE", "eva air": "BR", "easyjet": "U2", "ryanair": "FR",
}
# codes that double as ordinary abbreviations: don't accept them before a year-like number
_WORDY_CODES = {"LA", "AS", "AM", "AZ", "CM", "SK", "NZ", "FI", "TP", "AV", "AY", "MX", "XP", "SY", "WS", "EI", "KE"}

AIRPORTS = {
    # US
    "ATL": "atlanta", "LAX": "los-angeles", "BUR": "los-angeles", "LGB": "los-angeles", "SNA": "orange-county",
    "ONT": "ontario", "ORD": "chicago", "MDW": "chicago", "DFW": "dallas", "DAL": "dallas", "DEN": "denver",
    "JFK": "new-york", "LGA": "new-york", "EWR": "new-york", "SFO": "san-francisco", "OAK": "oakland",
    "SJC": "san-jose", "SEA": "seattle", "LAS": "las-vegas", "MCO": "orlando", "MIA": "miami",
    "FLL": "fort-lauderdale", "CLT": "charlotte", "PHX": "phoenix", "IAH": "houston", "HOU": "houston",
    "BOS": "boston", "MSP": "minneapolis", "DTW": "detroit", "PHL": "philadelphia", "BWI": "baltimore",
    "DCA": "washington", "IAD": "washington", "SAN": "san-diego", "TPA": "tampa", "PDX": "portland",
    "SLC": "salt-lake-city", "AUS": "austin", "BNA": "nashville", "MSY": "new-orleans", "RDU": "raleigh",
    "SAT": "san-antonio", "SMF": "sacramento", "PSP": "palm-springs", "HNL": "honolulu", "OGG": "maui",
    "KOA": "kona", "LIH": "kauai", "ANC": "anchorage", "STL": "st-louis", "MCI": "kansas-city",
    "CLE": "cleveland", "CMH": "columbus", "IND": "indianapolis", "CVG": "cincinnati", "PIT": "pittsburgh",
    "MKE": "milwaukee", "JAX": "jacksonville", "RSW": "fort-myers", "SJU": "san-juan", "ABQ": "albuquerque",
    "TUS": "tucson", "BOI": "boise", "RNO": "reno", "ELP": "el-paso", "OKC": "oklahoma-city", "OMA": "omaha",
    "BDL": "hartford", "PVD": "providence", "BUF": "buffalo", "ALB": "albany", "RIC": "richmond",
    "ORF": "norfolk", "CHS": "charleston", "SAV": "savannah", "MEM": "memphis", "BHM": "birmingham",
    "SDF": "louisville", "DSM": "des-moines", "MSN": "madison", "GRR": "grand-rapids", "BZN": "bozeman",
    "JAC": "jackson-hole", "ASE": "aspen", "EGE": "vail", "SBA": "santa-barbara", "MRY": "monterey",
    "FAT": "fresno", "BIH": "bishop", "STS": "santa-rosa", "EUG": "eugene", "GEG": "spokane",
    # Canada / Mexico
    "YYZ": "toronto", "YVR": "vancouver", "YUL": "montreal", "YYC": "calgary", "YOW": "ottawa",
    "MEX": "mexico-city", "CUN": "cancun", "SJD": "los-cabos", "PVR": "puerto-vallarta", "GDL": "guadalajara",
    # Europe
    "LHR": "london", "LGW": "london", "STN": "london", "LCY": "london", "CDG": "paris", "ORY": "paris",
    "AMS": "amsterdam", "FRA": "frankfurt", "MUC": "munich", "BER": "berlin", "MAD": "madrid",
    "BCN": "barcelona", "FCO": "rome", "MXP": "milan", "LIN": "milan", "ZRH": "zurich", "GVA": "geneva",
    "VIE": "vienna", "CPH": "copenhagen", "ARN": "stockholm", "OSL": "oslo", "HEL": "helsinki", "DUB": "dublin",
    "LIS": "lisbon", "OPO": "porto", "ATH": "athens", "IST": "istanbul", "BRU": "brussels", "PRG": "prague",
    "BUD": "budapest", "WAW": "warsaw", "EDI": "edinburgh", "MAN": "manchester", "KEF": "reykjavik", "NCE": "nice",
    # Asia / Middle East / Oceania / South America / Africa
    "NRT": "tokyo", "HND": "tokyo", "KIX": "osaka", "ICN": "seoul", "PEK": "beijing", "PVG": "shanghai",
    "HKG": "hong-kong", "TPE": "taipei", "SIN": "singapore", "BKK": "bangkok", "KUL": "kuala-lumpur",
    "MNL": "manila", "CGK": "jakarta", "DPS": "bali", "DEL": "delhi", "BOM": "mumbai", "BLR": "bangalore",
    "DXB": "dubai", "DOH": "doha", "AUH": "abu-dhabi", "TLV": "tel-aviv", "SYD": "sydney", "MEL": "melbourne",
    "BNE": "brisbane", "AKL": "auckland", "GRU": "sao-paulo", "GIG": "rio-de-janeiro", "EZE": "buenos-aires",
    "SCL": "santiago", "LIM": "lima", "BOG": "bogota", "JNB": "johannesburg", "CPT": "cape-town", "CAI": "cairo",
    "NBO": "nairobi", "CMN": "casablanca",
}
# airports that count as "the same place" when deciding whether a flight is the way home
METRO = {"SFO": "bay-area", "OAK": "bay-area", "SJC": "bay-area", "BWI": "washington", "SNA": "los-angeles",
         "ONT": "los-angeles", "FLL": "miami"}

KNOWN_MANAGE = {
    "netflix": "https://www.netflix.com/YourAccount", "spotify": "https://www.spotify.com/account/subscription/",
    "hulu": "https://secure.hulu.com/account", "disney": "https://www.disneyplus.com/account",
    "youtube": "https://www.youtube.com/paid_memberships", "apple": "https://apps.apple.com/account/subscriptions",
    "amazon prime": "https://www.amazon.com/mc", "adobe": "https://account.adobe.com/plans",
    "dropbox": "https://www.dropbox.com/account/plan", "1password": "https://my.1password.com/billing",
    "notion": "https://www.notion.so/my-account", "calendly": "https://calendly.com/app/admin/billing",
    "headspace": "https://www.headspace.com/subscriptions", "calm": "https://www.calm.com/account",
    "new york times": "https://myaccount.nytimes.com/seg/subscription", "peloton": "https://members.onepeloton.com/preferences/subscriptions",
    "audible": "https://www.audible.com/account/overview", "duolingo": "https://www.duolingo.com/settings/super",
    "linkedin": "https://www.linkedin.com/premium/manage", "openai": "https://chatgpt.com/#settings/Subscription",
    "chatgpt": "https://chatgpt.com/#settings/Subscription", "github": "https://github.com/settings/billing",
    "google one": "https://one.google.com/storage", "microsoft": "https://account.microsoft.com/services",
    "zoom": "https://zoom.us/billing", "slack": "https://slack.com/admin/billing", "figma": "https://www.figma.com/settings",
    "canva": "https://www.canva.com/settings/billing-and-teams", "max": "https://auth.max.com/subscription",
}
_SERVICE_ALIASES = {
    "adobe": ["adobe", "lightroom", "photoshop", "illustrator", "premiere", "acrobat", "creative cloud"],
    "1password": ["1password"], "netflix": ["netflix"], "spotify": ["spotify"], "youtube": ["youtube"],
    "amazon prime": ["prime video", "amazon prime"], "apple": ["icloud", "apple tv", "apple music"],
}

# ---------------------------------------------------------------- regexes

_SYM = r"US\$|CA\$|C\$|A\$|AU\$|NZ\$|HK\$|S\$|\$|€|£|¥|₹"
_CODES = r"USD|EUR|GBP|CAD|AUD|JPY|INR|CHF|SGD|NZD|MXN|HKD|SEK|NOK|DKK"
_NUM = r"\d{1,3}(?:[,.\u202f ]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
RE_MONEY = re.compile(
    rf"(?P<neg>[-−])?(?:(?P<sym>{_SYM})\s?(?P<a1>{_NUM})(?!\d)(?:\s?(?P<tail>{_CODES})\b)?"
    rf"|\b(?P<code1>{_CODES})\s?(?P<a2>{_NUM})(?!\d)"
    rf"|(?<![\d.,])(?P<a3>{_NUM})\s?(?P<code2>{_CODES}\b|€|£))")
_CUR = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR", "CA$": "CAD", "C$": "CAD",
        "A$": "AUD", "AU$": "AUD", "NZ$": "NZD", "HK$": "HKD", "S$": "SGD"}

RE_URL = re.compile(r"https?://[^\s<>\"')\]]+")
RE_CONF = re.compile(
    r"(?i:confirmation|conf\.|record locator|booking (?:reference|ref\.?|code|number|id)|reservation (?:number|code|id|#)"
    r"|itinerary (?:number|#)|pnr)\s*(?i:number|code|no\.?|#)?\s*[:#]?\s*#?\s*([A-Z0-9][A-Z0-9-]{4,11})\b")
_FN_CODES = "|".join(sorted(AIRLINES, key=len, reverse=True))
RE_FLIGHT_CODE = re.compile(rf"(?<![A-Za-z0-9])({_FN_CODES})(\s?-?\s?)(\d{{1,4}})(?![\d:])")
_AIRLINE_ALT = "|".join(sorted((re.escape(n) for n in _AIRLINE_NAMES), key=len, reverse=True))
RE_FLIGHT_WORD = re.compile(
    rf"(?i:\b(?:({_AIRLINE_ALT})\s+(?:airlines?\s+|air\s?lines\s+|airways\s+)?)?flight\s*(?:number|no\.?|#)?\s*:?\s*#?\s*(\d{{1,4}})\b(?!\s*of\s+\d))")
RE_IATA = re.compile(r"(?<![A-Za-z0-9])(\(?)([A-Z]{3})(\)?)(?![A-Za-z0-9])")
RE_STREET = re.compile(
    r"\b\d{1,6}[ \t]+(?:[A-Z0-9][\w.'’-]*[ \t]+){0,5}(?:St|Street|Ave|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Way|Pl"
    r"|Place|Ct|Court|Broadway|Pkwy|Parkway|Sq|Square|Hwy|Highway|Ter|Terrace|Cir|Circle|Plaza|Row)\b\.?[^\n]*")
RE_PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}(?!\d)")

MARKETING = re.compile(r"unsubscribe|view (?:it )?in (?:your )?browser|\d+% off|sale ends|shop now|book by|"
                       r"explore stays|terms apply|get tickets|promo code", re.I)
TRANSACTIONAL_SUBJECT = re.compile(r"receipt|confirm|renew|order|itinerary|reservation|booking|invoice|statement|"
                                   r"bill|shipped|deliver|payment|trip|folio|subscription|membership", re.I)

SUB_STRONG = re.compile(
    r"(?:subscription|membership|plan)\b[^.\n]{0,60}\brenew|renews? on|will (?:automatically |auto-)?renew|auto-?renew"
    r"|renewal date|next billing date|billing date|next (?:payment|charge)(?: date)?|membership dues|will be (?:charged|billed)"
    r"|trial ends|billed (?:monthly|annually|yearly)", re.I)
SUB_WEAK = re.compile(r"renew|subscription|membership|billing|trial|recurring", re.I)
RENEW_KW = (r"renew(?:s|al|ing)?(?:\s+date)?(?:\s+on)?|will (?:automatically |auto-)?renew|next (?:billing|payment|charge)"
            r"(?: date)?|billing date|will be (?:charged|billed)(?: on)?|charged on|starting(?: with)?|trial ends?|effective")
PERIOD_AFTER = re.compile(r"^\s*(?:USD|EUR|GBP|CAD)?\s*(?:/\s*|per\s+|a\s+|each\s+|every\s+|billed\s+|\(billed\s+)?"
                          r"(mo(?:nth)?|monthly|yr|year|yearly|annual(?:ly)?|annum|wk|week|weekly)\b", re.I)

FLIGHT_KW = re.compile(r"\bflights?\b|itinerary|boarding|depart|e-?ticket|airline|record locator", re.I)
HOTEL_KW = re.compile(r"check[- ]?in|check[- ]?out|reservation|your stay|nights?\b|folio|arrival", re.I)
HOTEL_CTX = re.compile(r"\bhotel|\binn\b|resort|\bsuites?\b|\blodge\b|motel|hostel|airbnb|vrbo|\broom\b|\bnights?\b"
                       r"|your stay|guest folio|\bfolio\b", re.I)
CHECKIN_KW = r"check[- ]?in(?:\s+date)?|arrival(?:\s+date)?|arriv(?:e|ing) on"
CHECKOUT_KW = r"check[- ]?out(?:\s+date)?|departure(?:\s+date)?|depart(?:ing)? on"
CAR_CTX = re.compile(r"rental car|car rental|rent(?:al)? a car|\b(?:hertz|avis|enterprise rent|enterprise|national car"
                     r"|budget|sixt|alamo|thrifty|dollar rent|europcar|zipcar|turo)\b", re.I)
_CAR_COMPANIES = ["Hertz", "Avis", "Enterprise", "National", "Budget", "Sixt", "Alamo", "Thrifty", "Dollar",
                  "Europcar", "Zipcar", "Turo"]
RCPT_KW = re.compile(
    r"receipt|order (?:total|confirmation|#|number)|total charged|amount (?:paid|charged)|you paid|payment (?:received|"
    r"confirmation)|invoice|folio|thanks? (?:you )?for (?:riding|your order|dining|your purchase)|order total|total charges"
    r"|grand total|purchase summary|air total|paid with|charged to", re.I)
TOTAL_LABELS = [r"total charged", r"amount charged", r"amount paid", r"total paid", r"you paid", r"grand total",
                r"order total", r"total charges", r"air total", r"\btotal\b(?!\s*(?:savings|due|before|for stay))",
                r"amount", r"charged"]
BILL_KW = re.compile(r"(?:amount|payment|balance|total) due|minimum payment|due date|statement (?:is )?(?:now )?"
                     r"(?:ready|available)|your bill|bill is (?:ready|due)|pay(?:ment)? by", re.I)
DELIVERY_KW = re.compile(r"out for delivery|arriving (?:today|tomorrow|on|by)|estimated delivery|expected delivery"
                         r"|delivery date|has shipped|have shipped|was delivered|been delivered|^delivered\b|on (?:its|the) way"
                         r"|track (?:your )?package", re.I | re.M)
SIG_KW = re.compile(r"please (?:docu)?sign|review and sign|sign(?:ature)? (?:requested|required|needed)|awaiting your "
                    r"signature|waiting for your signature|sent you a document to (?:review and )?sign|"
                    r"(?:needs|requires) your signature|ready for your signature", re.I)
SIG_SENDERS = re.compile(r"@(?:[\w.-]+\.)?(?:docusign\.(?:net|com)|hellosign\.com|echosign\.com|adobesign\.com|"
                         r"dropboxsign\.com|pandadoc\.(?:net|com)|signnow\.com)", re.I)
COMMIT_RX = re.compile(
    r"\b(?:i'll|i’ll|i will|i'm going to|i’m going to|i am going to)\s+(?:also\s+|definitely\s+|just\s+|be sure to\s+|"
    r"make sure to\s+|try to\s+|aim to\s+)?(send|share|get|have|put together|draft|write|review|follow up|circle back|"
    r"loop|book|call|intro(?:duce)?|update|finish|look into|check|ping|forward|bring|prep(?:are)?|set up|schedule|"
    r"submit|sign|pay|file|confirm|reply|grab|pick up|order|email|text|cover|own|take|handle|deliver|ship|post|"
    r"publish|reach out|wrap up|fix|test)\b", re.I)


# ---------------------------------------------------------------- small helpers

@dataclass
class Money:
    amount: float
    currency: str
    start: int
    end: int


def _num(s: str) -> float | None:
    s = s.replace("\u202f", "").replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = f"{head.replace(',', '')}.{tail}" if len(tail) in (1, 2) else s.replace(",", "")
    elif s.count(".") > 1 or (s.count(".") == 1 and len(s.rpartition(".")[2]) == 3 and len(s) > 4):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def find_money(text: str) -> list[Money]:
    out = []
    for m in RE_MONEY.finditer(text):
        raw = m.group("a1") or m.group("a2") or m.group("a3")
        v = _num(raw or "")
        if v is None:
            continue
        cur = m.group("tail") or m.group("code1") or m.group("code2") or ""
        cur = _CUR.get(cur, cur) or _CUR.get(m.group("sym") or "", "USD")
        if m.group("neg"):
            v = -v
        out.append(Money(round(v, 2), cur, m.start(), m.end()))
    return out


def _money_after(text: str, monies: list[Money], pos: int, window: int = 45) -> Money | None:
    for mo in monies:
        if pos - 1 <= mo.start <= pos + window:
            return mo
    return None


def _addr(a: str | None) -> tuple[str, str]:
    name, email = parseaddr(a or "")
    return name.strip().strip('"'), email.lower().strip()


_BRAND_NOISE = re.compile(r"\s*\b(?:receipts?|billing|team|accounts?|support|notifications?|no-?reply|orders?|"
                          r"customer ?service|mailer|alerts?|info|news|hello|members(?:hip)?|reservations?|"
                          r"front ?desk|tickets?|confirmations?)\s*$", re.I)


def brand(author: str | None) -> str:
    """'Uber Receipts <noreply@uber.com>' -> 'Uber'; 'Salt & Ember via Square' -> 'Salt & Ember'."""
    name, email = _addr(author)
    name = re.split(r"\s+via\s+", name, flags=re.I)[0].strip()
    for _ in range(3):
        name2 = _BRAND_NOISE.sub("", name).strip(" -–|·,")
        if not name2 or name2 == name:
            break
        name = name2
    name = re.sub(r"\.com$", "", name, flags=re.I).strip()
    if not name and email:
        dom = email.split("@")[-1].split(".")
        core = dom[-2] if len(dom) >= 2 else dom[0]
        name = core.capitalize()
    return name


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def dest_slug(dest: str | None) -> str:
    if not dest:
        return "unknown"
    d = str(dest).strip()
    if re.fullmatch(r"[A-Za-z]{3}", d) and d.upper() in AIRPORTS:
        return AIRPORTS[d.upper()]
    d = d.split(",")[0]
    d = re.sub(r"\b(?:NY|NYC)\b$", "", d).strip() or d
    s = _slug(d)
    return {"nyc": "new-york", "new-york-city": "new-york", "sf": "san-francisco", "la": "los-angeles"}.get(s, s) or "unknown"


def trip_key(dest: str | None, d) -> str:
    """The key sidekick groups a trip under: 'trip:<city-slug>:<YYYY-MM-DD>' (see module docstring)."""
    dd = D.parse_date(d) if not isinstance(d, date) else (d.date() if isinstance(d, datetime) else d)
    return f"trip:{dest_slug(dest)}:{dd.isoformat() if dd else 'unknown'}"


def _metro(code: str | None) -> str:
    if not code:
        return ""
    c = code.upper()
    return METRO.get(c) or AIRPORTS.get(c) or c.lower()


def _city_from_address(addr: str | None) -> str | None:
    if not addr:
        return None
    m = re.search(r",\s*([A-Za-z][A-Za-z .'-]+?),\s*[A-Z]{2}\b", addr)
    if m:
        return m.group(1).strip()
    parts = [p.strip() for p in addr.split(",") if p.strip()]
    if len(parts) >= 2:
        return re.sub(r"\s+\d{4,6}.*$", "", parts[1]).strip() or None
    return None


def _strip_quoted(body: str) -> str:
    """The user's own words in a reply: drop '>' lines and everything after 'On … wrote:'."""
    out = []
    for ln in body.splitlines():
        if re.match(r"^\s*On .{6,120}wrote:\s*$", ln) or re.match(r"^-{2,}\s*(?:Original|Forwarded) Message", ln, re.I) \
                or re.match(r"^From: .+@", ln):
            break
        if ln.lstrip().startswith(">"):
            continue
        out.append(ln)
    return "\n".join(out)


def _iso_dt(d: date, hm: tuple[int, int] | None) -> str:
    h, m = hm or (0, 0)
    return datetime(d.year, d.month, d.day, h, m).isoformat(timespec="minutes")


def _ts_of(v) -> float | None:
    if v is None:
        return None
    dt = D.parse_datetime(v) if isinstance(v, str) and "T" in v else None
    if dt:
        return dt.timestamp()
    return D.date_ts(v)


# ---------------------------------------------------------------- context about the user

@dataclass
class Ctx:
    my_addrs: set = field(default_factory=set)
    work_addrs: set = field(default_factory=set)
    work_domains: set = field(default_factory=set)

    @classmethod
    def build(cls) -> "Ctx":
        mine: set[str] = set()
        for r in store.rows("SELECT author, meta FROM items WHERE kind='email' AND json_extract(meta,'$.from_me')=1"):
            _, a = _addr(r["author"])
            if a:
                mine.add(a)
            acct = (r.get("meta") or {}).get("account") if isinstance(r.get("meta"), dict) else None
            if acct and "@" in str(acct):
                mine.add(str(acct).lower())
        for r in store.rows("SELECT DISTINCT json_extract(meta,'$.account') a FROM items WHERE kind='email'"):
            if r["a"] and "@" in str(r["a"]):
                mine.add(str(r["a"]).lower())
        for k, v in store.profile().items():
            if "email" in k and v and "@" in v:
                mine.add(v.strip().lower())
        work = {a for a in mine if a.split("@")[-1] not in CONSUMER_DOMAINS}
        return cls(mine, work, {a.split("@")[-1] for a in work})


# ---------------------------------------------------------------- rules: subscriptions

def _public_https(url: str) -> bool:
    """A manage link the agent may later open: https, a real public-looking hostname (no IP
    literals, localhost, .local/.internal names, ports or credentials). Emails are untrusted."""
    try:
        p = urlsplit(url.replace("\\", "/"))
        host = (p.hostname or "").lower().rstrip(".")
        port = p.port
    except ValueError:
        return False
    if p.scheme != "https" or not host or "." not in host or p.username or p.password or port not in (None, 443):
        return False
    if re.fullmatch(r"[\d.]+|\[?[0-9a-f:]+\]?", host):
        return False
    return not re.search(r"(^|\.)(localhost|local|internal|intranet|lan|home|corp|arpa|test|invalid)$", host)


def _manage_url(text: str, service: str) -> str | None:
    for m in RE_URL.finditer(text):
        line_start = text.rfind("\n", 0, m.start()) + 1
        ctx = text[max(line_start, m.start() - 80):m.start()].lower()
        url = m.group(0).rstrip(".,;")
        if re.search(r"manage|cancel|account|membership|subscription|billing|plan|freeze|change", ctx) \
                and _public_https(url):
            return url
    s = service.lower()
    for k, url in KNOWN_MANAGE.items():
        if k == s or (len(k) > 3 and k in s) or (len(s) > 3 and s in k):
            return url
    return None


def _period_near(text: str, mo: Money) -> str | None:
    m = PERIOD_AFTER.match(text[mo.end:mo.end + 30])
    if not m:
        return None
    return _norm_period(m.group(1))


def _norm_period(p) -> str | None:
    if not p:
        return None
    p = str(p).lower()
    if re.search(r"week|wk", p):
        return "weekly"
    if re.search(r"year|yr|annu|12 ?months", p):
        return "yearly"
    if re.search(r"mo|month", p):
        return "monthly"
    return None


def _period_anywhere(text: str) -> str | None:
    if re.search(r"\b(?:annual(?:ly)?|yearly|per year|a year|/\s?yr|/\s?year|12[- ]month)\b", text, re.I):
        return "yearly"
    if re.search(r"\b(?:monthly|per month|a month|/\s?mo(?:nth)?|each month|every month)\b", text, re.I):
        return "monthly"
    if re.search(r"\b(?:weekly|per week|/\s?wk)\b", text, re.I):
        return "weekly"
    return None


def rule_subscription(text: str, ref: date, author: str | None) -> tuple[dict | None, bool]:
    """(data, complete)."""
    if not SUB_STRONG.search(text):
        return None, False
    service = brand(author)
    dm = D.date_near(text, RENEW_KW, ref, window=90, relative=False)
    monies = [m for m in find_money(text) if m.amount > 0]
    amount = prev = None
    # "from $15.49 to $17.99"
    for a, b2 in zip(monies, monies[1:]):
        between = text[a.end:b2.start]
        if re.fullmatch(r"\s*(?:/\s?\w+\s*)?to\s*", between, re.I) and re.search(r"from\s*$", text[max(0, a.start - 8):a.start], re.I):
            amount, prev = b2, a
            break
    if amount is None:
        with_period = [m for m in monies if _period_near(text, m)]
        if with_period:
            amount = with_period[0]
    if amount is None and monies:
        anchor = dm.start if dm else 0
        near_kw = [m for m in monies if re.search(r"(?:charged|amount|price|for|of|fee|dues|total|cost|be)\W*\s*$",
                                                  text[max(0, m.start - 30):m.start], re.I)]
        pool = near_kw or monies
        amount = min(pool, key=lambda m: abs(m.start - anchor))
    period = (_period_near(text, amount) if amount else None) or _period_anywhere(text)
    data = {"service": service, "amount": amount.amount if amount else None,
            "currency": amount.currency if amount else None, "period": period or "monthly",
            "renews_on": dm.date.isoformat() if dm else None}
    if prev:
        data["previous_amount"] = prev.amount
    url = _manage_url(text, service)
    if url:
        data["manage_url"] = url
    complete = bool(service and amount and dm)
    if not dm and not (amount and period):
        return None, False
    return data, complete


# ---------------------------------------------------------------- rules: flights

def _airline_in_text(text: str) -> str | None:
    found = set()
    for m in re.finditer(rf"(?i)\b({_AIRLINE_ALT})\b", text):
        found.add(_AIRLINE_NAMES[m.group(1).lower()])
    return found.pop() if len(found) == 1 else None


def _flight_numbers(text: str, context_airline: str | None) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for m in RE_FLIGHT_CODE.finditer(text):
        code, sep, num = m.group(1), m.group(2), m.group(3)
        if sep.strip() == "" and sep and code in _WORDY_CODES and re.fullmatch(r"(19|20)\d\d", num):
            continue
        out.append((m.start(), m.end(), f"{code} {int(num)}"))
    for m in RE_FLIGHT_WORD.finditer(text):
        if any(s <= m.start() < e or s < m.end() <= e for s, e, _ in out):
            continue
        name = m.group(1)
        code = _AIRLINE_NAMES.get(name.lower()) if name else context_airline
        if not code:
            continue
        out.append((m.start(), m.end(), f"{code} {int(m.group(2))}"))
    return sorted(out)


def _airports(seg: str) -> list[str]:
    codes = []
    for m in RE_IATA.finditer(seg):
        c = m.group(2)
        paren = bool(m.group(1) and m.group(3))
        if (c in AIRPORTS or paren) and c not in ("USD", "EUR", "GBP", "PST", "EST", "PDT", "EDT", "CST", "UTC", "GMT"):
            if not codes or codes[-1] != c:
                codes.append(c)
    return codes


def _segments(text: str, nums: list[tuple[int, int, str]]) -> list[tuple[str, int, str]]:
    """[(flight_number, segment_start, segment_text)] — the block of text describing each leg."""
    paras = [(m.start(), m.end()) for m in re.finditer(r"(?:[^\n]|\n(?!\s*\n))+", text)]
    out = []
    for ps, pe in paras:
        inpara = [n for n in nums if ps <= n[0] < pe]
        if not inpara:
            continue
        if len({n[2] for n in inpara}) == 1:
            out.append((inpara[0][2], ps, text[ps:pe]))
            continue
        lines = [(m.start() + ps, m.end() + ps) for m in re.finditer(r"[^\n]+", text[ps:pe])]
        fn_lines = []
        for ls, le in lines:
            here = [n for n in inpara if ls <= n[0] < le]
            fn_lines.append(here[0][2] if here else None)
        first = next(i for i, f in enumerate(fn_lines) if f)
        before = text[lines[0][0]:lines[first][0]] if first else ""
        after_orientation = bool(_airports(before) or D.find_dates(before, relative=False))
        groups: list[tuple[str, int, int]] = []
        if after_orientation:   # details first, flight number closes the block
            gs = lines[0][0]
            for (_ls, le), f in zip(lines, fn_lines):
                if f:
                    groups.append((f, gs, le))
                    gs = le + 1
        else:                    # flight number opens the block
            cur = None
            for (ls, le), f in zip(lines, fn_lines):
                if f:
                    if cur:
                        groups.append(cur)
                    cur = (f, lines[0][0] if not groups and cur is None else ls, le)
                elif cur:
                    cur = (cur[0], cur[1], le)
            if cur:
                groups.append(cur)
        out += [(f, s, text[s:e]) for f, s, e in groups]
    return out


def rule_flights(text: str, ref: date, author: str | None) -> tuple[list[dict], bool]:
    if not FLIGHT_KW.search(text):
        return [], False
    ctx_airline = _airline_in_text(f"{author or ''}\n{text}")
    nums = _flight_numbers(text, ctx_airline)
    if not nums:
        return [], False
    conf = RE_CONF.search(text)
    pm = re.search(r"(?i:passenger|traveler|traveller|guest)s?(?:\s+name)?\s*:\s*([A-Za-z][A-Za-z .'-]{2,40}?)"
                   r"(?=\s*(?:[·|,•]|\s{2,}|\n|$|mileage|rapid|frequent|skymiles|aadvantage|seat))", text)
    passenger = pm.group(1).strip().title() if pm else None
    all_dates = D.find_dates(text, ref, relative=False)
    legs: dict[str, dict] = {}
    for fn, seg_start, seg in _segments(text, nums):
        codes = _airports(seg)
        dts = D.find_dates(seg, ref, relative=False)
        if not dts:
            prior = [d for d in all_dates if d.start < seg_start]
            dts = [prior[-1]] if prior else []
        times = [t for t, _, _ in D.find_times(seg)]
        dep_d = dts[0].date if dts else None
        dep = arr = None
        if dep_d:
            dep = _iso_dt(dep_d, times[0] if times else None) if times else dep_d.isoformat()
            if len(times) >= 2:
                arr_d = dts[1].date if len(dts) >= 2 and dts[1].date != dep_d else dep_d
                if arr_d == dep_d and times[1] < times[0]:
                    arr_d = dep_d + timedelta(days=1)
                arr = _iso_dt(arr_d, times[1])
        code = fn.split()[0]
        leg = {"airline": AIRLINES.get(code, code), "flight_number": fn,
               "from": codes[0] if codes else None, "to": codes[1] if len(codes) > 1 else None,
               "depart": dep, "arrive": arr, "confirmation": conf.group(1) if conf else None}
        if passenger:
            leg["passenger"] = passenger
        score = sum(1 for k in ("from", "to", "depart", "arrive") if leg[k])
        if fn not in legs or score > legs[fn][0]:
            legs[fn] = (score, leg)
    out = [v[1] for v in legs.values()]
    out = [f for f in out if f["depart"] or f["from"]]
    complete = bool(out) and all(f["from"] and f["to"] and f["depart"] for f in out)
    return out, complete


# ---------------------------------------------------------------- rules: hotels, cars

RE_HOTEL_PHRASE = re.compile(
    r"(?:stay(?:ing)? at|reservation at|booking at|choosing|welcome to|thank you for staying at|your stay at)[ \t]+"
    r"((?:[Tt]he[ \t]+)?[A-Z][\w&'’-]*(?:\.(?=\w))?[\w&'’-]*(?:[ \t]+(?:[A-Z][\w&'’-]*|&|at|by|on|de|du|la|le)){0,6})")
RE_HOTEL_NAME = re.compile(
    r"\b((?:The[ \t]+)?(?:[A-Z][\w&'’-]*[ \t]+){0,4}(?:Hotel|Inn|Suites|Resort|Lodge|Motel|Hostel)(?:[ \t]+[A-Z][\w'’-]*){0,3}"
    r"|(?:Hotel|Inn)[ \t]+[A-Z][\w'’-]*(?:[ \t]+[A-Z][\w'’-]*){0,3})")


def _address(text: str) -> str | None:
    best = None
    for m in RE_STREET.finditer(text):
        line = re.split(r"\s{2,}|\s[·|•]\s", m.group(0))[0].strip(" ,.")
        nxt = text[m.end():].lstrip("\n").split("\n", 1)[0].strip()
        if not re.search(r"\b[A-Z]{2}\b\s*\d{5}|,\s*[A-Z]{2}\b", line) and re.match(r"^[A-Z][\w .'-]+,\s*[A-Z]{2}\b", nxt):
            line = f"{line}, {nxt}"
        score = 2 if re.search(r",\s*[A-Z]{2}\b(?:\s+\d{5})?", line) else 1
        if best is None or score > best[0]:
            best = (score, line)
    return best[1] if best else None


def rule_hotel(text: str, ref: date, author: str | None) -> tuple[dict | None, bool]:
    if not (HOTEL_KW.search(text) and HOTEL_CTX.search(text)):
        return None, False
    ci = D.date_near(text, CHECKIN_KW, ref, window=60, relative=False)
    co = D.date_near(text, CHECKOUT_KW, ref, window=60, relative=False)
    if ci and co and co.date <= ci.date:
        co = None
    if ci and not co:
        n = re.search(r"\b(\d{1,2})\s+nights?\b", text)
        if n:
            co_d = ci.date + timedelta(days=int(n.group(1)))
        else:
            co_d = None
    else:
        co_d = co.date if co else None
    if not ci:
        return None, False
    name = None
    m = RE_HOTEL_PHRASE.search(text)
    if m:
        name = m.group(1).strip(" .,")
    if not name:
        m = RE_HOTEL_NAME.search(text)
        name = m.group(1).strip(" .,") if m else None
    if not name:
        name = brand(author) or None
    if name:
        name = re.sub(r"\s+(?:We|Your|You|This|Our|Thank|Thanks)$", "", name).strip(" .,")
    conf = RE_CONF.search(text)
    addr = _address(text)
    data = {"name": name, "address": addr, "check_in": ci.date.isoformat(),
            "check_out": co_d.isoformat() if co_d else None, "confirmation": conf.group(1) if conf else None}
    city = _city_from_address(addr)
    if city:
        data["city"] = city
    return data, bool(name and co_d)


def rule_car(text: str, ref: date, author: str | None) -> tuple[dict | None, bool]:
    if not CAR_CTX.search(text) or not re.search(r"pick[- ]?up|rental", text, re.I):
        return None, False
    pu = D.date_near(text, r"pick[- ]?up(?:\s+(?:date|time))?", ref, window=60, relative=False)
    if not pu:
        return None, False
    do = D.date_near(text, r"drop[- ]?off(?:\s+(?:date|time))?|return(?:\s+(?:date|time))?", ref, window=60, relative=False)

    def dt(dm):
        if not dm:
            return None
        t = D.find_times(text[dm.end:dm.end + 40])
        return _iso_dt(dm.date, t[0][0] if t else None) if t else dm.date.isoformat()

    company = None
    for c in _CAR_COMPANIES:
        if re.search(rf"\b{c}\b", f"{author or ''} {text}"):
            company = c
            break
    company = company or brand(author)
    loc = re.search(r"(?i:pick[- ]?up location|location|pick[- ]?up at)\s*:\s*([^\n]+)", text)
    location = loc.group(1).strip() if loc else None
    if not location:
        lm = re.search(r"(?i:pick[- ]?up)[^\n]*?(?:,|at|·)\s*([A-Z][^\n,·]{3,60}(?:Airport|\([A-Z]{3}\))[^\n,]*)", text)
        location = lm.group(1).strip() if lm else None
    conf = RE_CONF.search(text)
    data = {"company": company, "pickup": dt(pu), "dropoff": dt(do), "location": location,
            "confirmation": conf.group(1) if conf else None}
    return data, bool(company and pu)


# ---------------------------------------------------------------- rules: receipts, bills, deliveries, signatures

CATEGORIES = [
    ("airfare", r"airline|airways|air lines|\bflights?\b|southwest|jetblue|united airlines|delta air|alaska air|air total"),
    ("lodging", r"hotel|\binn\b|resort|suites|folio|airbnb|vrbo|lodging|room charge|motel"),
    ("transport", r"\buber\b(?! eats)|\blyft\b|taxi|\bcab\b|\bride\b|parking|amtrak|\btrain\b|\bbart\b|caltrain|toll"
                  r"|rental car|car rental|hertz|avis|clipper"),
    ("conference", r"conference|summit|\bexpo\b|registration|conference pass|\bticket|eventbrite|workshop"),
    ("meals", r"restaurant|dining|dined|\bcafe\b|caf[eé]|coffee|bistro|kitchen|grill|\bbar\b|taco|pizza|sushi|\bfood"
              r"|doordash|grubhub|uber eats|caviar|seamless|toasttab|via toast|brisket|burger|ramen|bakery|lunch|dinner"
              r"|\btip\b|gratuity|\bserver\b|\btable \d"),
    ("groceries", r"grocery|whole foods|trader joe|safeway|instacart|farmers market"),
    ("software", r"software|saas|license|api credits|cloud hosting"),
    ("shopping", r"amazon|order #|order total|\bshop\b|store|\brei\b|target|walmart|best buy|etsy"),
]


def category_for(merchant: str, text: str) -> str:
    for hay in (merchant, text):
        for cat, rx in CATEGORIES:
            if re.search(rx, hay or "", re.I):
                return cat
    return "other"


_PLATFORMS = {"square", "toast", "clover", "stripe", "paypal", "shopify", "venmo"}


def rule_receipt(text: str, ref: date, author: str | None, body: str | None = None) -> tuple[dict | None, bool]:
    if not RCPT_KW.search(text):
        return None, False
    monies = find_money(text)
    if not monies:
        return None, False
    amount = None
    for label in TOTAL_LABELS:
        for m in re.finditer(label, text, re.I):
            mo = _money_after(text, monies, m.end(), 45)
            if mo and mo.amount > 0:
                amount = mo
                break
        if amount:
            break
    if not amount:
        return None, False
    merchant = brand(author)
    sm = re.search(r"(?:receipt from|order (?:from|at)|thank you for (?:dining|your order) at|purchase at)[ \t]+"
                   r"([A-Z][\w&'’.-]*(?:[ \t]+[A-Z&][\w&'’.-]*){0,4})", text)
    if sm and (not merchant or merchant.lower() in _PLATFORMS):
        merchant = sm.group(1).strip(" .!")
    if not merchant:
        first = (body if body is not None else text).strip().split("\n", 1)[0].strip()
        merchant = first[:40] if first else "Unknown"
    dm = D.date_near(text, r"purchase(?:d)?(?: date| on)?|order date|placed on|date of purchase|transaction date|"
                           r"paid on|\bdate\b", ref, window=40, relative=False)
    d = dm.date if dm and abs((dm.date - ref).days) <= 60 else ref
    data = {"merchant": merchant, "amount": amount.amount, "currency": amount.currency, "date": d.isoformat(),
            "category": category_for(merchant, text), "business": False}
    return data, True


def rule_bill(text: str, ref: date, author: str | None) -> dict | None:
    if not BILL_KW.search(text):
        return None
    monies = find_money(text)
    due = D.date_near(text, r"due(?: date)?|pay(?:ment)? by|payment due date|due on|will be paid(?: automatically)? on",
                      ref, window=40, relative=False)
    if not monies or not due:
        return None
    amount = minimum = None
    for label in (r"(?:total )?amount due", r"total due", r"statement balance", r"new balance", r"balance due",
                  r"(?:your )?bill (?:of|is)", r"amount"):
        for m in re.finditer(label, text, re.I):
            mo = _money_after(text, monies, m.end(), 30)
            if mo:
                amount = mo
                break
        if amount:
            break
    mm = re.search(r"minimum (?:payment )?(?:due)?", text, re.I)
    if mm:
        minimum = _money_after(text, monies, mm.end(), 30)
    amount = amount or minimum
    if not amount or amount.amount <= 0:
        return None
    data = {"payee": brand(author), "amount": amount.amount, "currency": amount.currency, "due": due.date.isoformat()}
    if minimum and minimum is not amount:
        data["minimum"] = minimum.amount
    if re.search(r"auto-?pay|paid automatically", text, re.I) and not re.search(r"set up auto-?pay", text, re.I):
        data["autopay"] = True
    return data


def rule_delivery(text: str, ref: date, author: str | None) -> dict | None:
    if not DELIVERY_KW.search(text):
        return None
    if re.search(r"was delivered|been delivered|^delivered\b|left at", text, re.I | re.M):
        status = "delivered"
    elif re.search(r"out for delivery", text, re.I):
        status = "out_for_delivery"
    else:
        status = "shipped"
    eta = D.date_near(text, r"estimated delivery|expected delivery|arriving|delivery date|arrives|delivered on|out for delivery",
                      ref, window=50, relative=True)
    data = {"merchant": brand(author), "status": status}
    if eta:
        data["eta"] = eta.date.isoformat()
    elif status == "delivered":
        data["eta"] = ref.isoformat()
    cm = re.search(r"\b(UPS|USPS|FedEx|DHL|OnTrac|Amazon Logistics|LaserShip)\b", text)
    if cm:
        data["carrier"] = cm.group(1)
    tm = re.search(r"(?i:tracking (?:number|#|no\.?))\s*:?\s*([A-Z0-9]{8,34})\b", text)
    if tm:
        data["tracking"] = tm.group(1)
    return data


def rule_signature(text: str, title: str, ref: date, author: str | None) -> dict | None:
    if not SIG_KW.search(f"{title}\n{text}") and not (SIG_SENDERS.search(author or "") and re.search(r"sign", text, re.I)):
        return None
    name, _ = _addr(author)
    who = re.split(r"\s+via\s+", name, flags=re.I)[0].strip() if name else brand(author)
    doc = re.sub(r"^(?:re:\s*|fwd?:\s*)*(?:reminder:\s*)?(?:please docusign|complete with docusign|please sign|"
                 r"signature requested(?: by [^:]+)?|review and sign|action required)\s*:?\s*", "", title.strip(), flags=re.I)
    data = {"document": doc.strip() or title.strip(), "from": who}
    due = D.date_near(text, r"sign by|signature by|by|before|expires?(?: on)?|due", ref, window=30, relative=False)
    if due:
        data["due"] = due.date.isoformat()
    for m in RE_URL.finditer(text):
        if re.search(r"sign|review|docusign|document", text[max(0, m.start() - 40):m.end()], re.I):
            data["url"] = m.group(0).rstrip(".,;")
            break
    return data


# ---------------------------------------------------------------- rules: tasks (commitments), meetings

def _sentences(text: str) -> list[str]:
    out = []
    for ln in text.splitlines():
        out += [s.strip() for s in re.split(r"(?<=[.!?;])\s+", ln) if s.strip()]
    return out


def commitments(text: str, ref: date, to_whom: str | None, require_date: bool = False) -> list[dict]:
    out = []
    for sent in _sentences(text):
        if re.search(r"\bevery\b|\beach (?:week|month|day)\b|\bif you\b.*\?$|\?$", sent, re.I):
            continue
        ms = list(COMMIT_RX.finditer(sent))
        for i, m in enumerate(ms):
            end = ms[i + 1].start() if i + 1 < len(ms) else len(sent)
            piece = sent[m.start():end].strip(" ,;–—-")
            piece = re.sub(r"[,;]?\s*(?:and|but)$", "", piece).strip()
            if len(piece) < 12:
                continue
            dms = [d for d in D.find_dates(piece, ref, relative=True) if (d.date - ref).days >= 0]
            head = re.split(r"\s+[—–]\s+|\s+-\s+", piece)[0].strip(" ,;")
            if len(head) >= 12:
                piece = head
            if require_date and not dms:
                continue
            t = {"text": piece[0].upper() + piece[1:]}
            if dms:
                t["due"] = dms[0].date.isoformat()
            if to_whom:
                t["from"] = to_whom
            out.append(t)
    return out


def meeting_from_event(it: dict, ctx: Ctx) -> dict | None:
    meta = it.get("meta") or {}
    if meta.get("all_day"):
        return None
    att = [a for a in (meta.get("attendees") or []) if isinstance(a, dict)]
    others = [a for a in att if (a.get("email") or "").lower() not in ctx.my_addrs]
    if not others:
        return None

    def external(a):
        e = (a.get("email") or "").lower()
        return bool(e) and e.split("@")[-1] not in ctx.work_domains

    end = meta.get("end")
    try:
        end_iso = D.to_dt(float(end)).isoformat(timespec="minutes") if end is not None else None
    except (TypeError, ValueError):
        end_iso = str(end)
    data = {"title": it["title"], "start": D.to_dt(it["ts"]).isoformat(timespec="minutes"), "end": end_iso,
            "location": meta.get("location") or "", "attendees": [{"name": a.get("name"), "email": a.get("email")} for a in others],
            "external": [{"name": a.get("name"), "email": a.get("email")} for a in others if external(a)],
            "calendar": meta.get("calendar") or ""}
    if meta.get("organizer"):
        data["organizer"] = meta["organizer"]
    if meta.get("url"):
        data["url"] = meta["url"]
    return data


# ---------------------------------------------------------------- per-item rules

@dataclass
class Found:
    kind: str
    data: dict
    ts: float | None
    confidence: float
    method: str = "rules"


TS_FIELD = {"subscription": "renews_on", "flight": "depart", "hotel": "check_in", "car": "pickup", "receipt": "date",
            "task": "due", "meeting": "start", "bill": "due", "delivery": "eta", "signature": "due"}


def _found(kind: str, data: dict, conf: float, method: str = "rules", fallback_ts: float | None = None) -> Found:
    ts = _ts_of(data.get(TS_FIELD[kind]))
    return Found(kind, data, ts if ts is not None else fallback_ts, conf, method)


def _item_text(it: dict) -> str:
    body = it.get("body") or ""
    if it.get("kind") == "email" and (it.get("meta") or {}).get("from_me"):
        body = _strip_quoted(body)
    title = it.get("title") or ""
    return f"{title}\n{body}" if title else body


def rules_for(it: dict, ctx: Ctx | None = None) -> tuple[list[Found], set[str]]:
    """Rule extractions for one item row, plus the categories the LLM should still look at."""
    ctx = ctx or Ctx()
    kind = it.get("kind")
    meta = it.get("meta") or {}
    ref = D.to_date(it["ts"])
    author = it.get("author")
    found: list[Found] = []
    pending: set[str] = set()

    if kind == "event":
        m = meeting_from_event(it, ctx)
        if m:
            found.append(_found("meeting", m, 0.95, fallback_ts=it["ts"]))
        return found, pending

    if kind == "message":
        mine = "\n".join(ln[3:].strip() for ln in (it.get("body") or "").splitlines() if ln.startswith("Me:"))
        for t in commitments(mine, ref, it.get("title"), require_date=True):
            found.append(_found("task", t, 0.6, fallback_ts=None))
        return found, pending

    text = _item_text(it)
    from_me = bool(meta.get("from_me"))
    if kind == "email" and from_me:
        to = meta.get("to") or []
        first = _addr(to[0])[0] if to else None
        own = _strip_quoted(it.get("body") or "")
        own = re.split(r"\n(?:Best|Thanks|Cheers|Love|xo|–|—|-)\b[^\n]{0,20}\n", own)[0]
        for t in commitments(own, ref, first or (to[0] if to else None)):
            found.append(_found("task", t, 0.75 if t.get("due") else 0.55))

    marketing = bool(MARKETING.search(text)) and not TRANSACTIONAL_SUBJECT.search(it.get("title") or "")
    if marketing:
        return found, pending
    has_money = bool(find_money(text))

    sig = None if from_me else rule_signature(text, it.get("title") or "", ref, author)
    if sig:
        found.append(_found("signature", sig, 0.85, fallback_ts=it["ts"]))

    sub = None
    if not from_me and not sig:
        sub, complete = rule_subscription(text, ref, author)
        if sub:
            found.append(_found("subscription", sub, 0.9 if complete else 0.6))
        if not complete and has_money and SUB_WEAK.search(text) and (sub or SUB_STRONG.search(text)):
            pending.add("subscription")

    flights, fcomplete = rule_flights(text, ref, author)
    for f in flights:
        found.append(_found("flight", f, 0.9 if fcomplete else 0.6))
    if not fcomplete and FLIGHT_KW.search(text) and (flights or (_airports(text) and RE_CONF.search(text))):
        pending.add("flight")

    hotel, hcomplete = rule_hotel(text, ref, author)
    if hotel:
        found.append(_found("hotel", hotel, 0.9 if hcomplete else 0.6))
    if not hcomplete and HOTEL_KW.search(text) and HOTEL_CTX.search(text) and (hotel or RE_CONF.search(text)) \
            and D.find_dates(text, ref, relative=False):
        pending.add("hotel")

    car, ccomplete = rule_car(text, ref, author)
    if car:
        found.append(_found("car", car, 0.9 if ccomplete else 0.6))
    if not ccomplete and CAR_CTX.search(text) and re.search(r"pick[- ]?up|reservation|confirmation", text, re.I) \
            and D.find_dates(text, ref, relative=False):
        pending.add("car")

    if not from_me and not sub and not sig:
        rc, _ = rule_receipt(text, ref, author, it.get("body") if kind in ("screenshot", "file", "note") else None)
        if rc:
            reasons = []
            acct = str(meta.get("account") or "").lower()
            rcpt = {p.lower() for p in (it.get("participants") or [])}
            if acct in ctx.work_addrs or rcpt & ctx.work_addrs:
                reasons.append("work_account")
            if rc["category"] == "conference":
                reasons.append("conference")
            rc["business"] = bool(reasons)
            if reasons:
                rc["business_reasons"] = reasons
            found.append(_found("receipt", rc, 0.85))
        elif has_money and RCPT_KW.search(text) and re.search(r"receipt|total|paid|charged", text, re.I):
            pending.add("receipt")
        bill = rule_bill(text, ref, author)
        if bill and not rc:
            found.append(_found("bill", bill, 0.85))
        dl = rule_delivery(text, ref, author)
        if dl:
            found.append(_found("delivery", dl, 0.8, fallback_ts=it["ts"]))
    return found, pending


# ---------------------------------------------------------------- LLM pass

LLM_SYSTEM = ("You extract structured facts from a person's emails and documents. Only report facts that are "
              "explicitly stated in the text. Reply with one JSON object and nothing else.")
_LLM_SHAPES = {
    "subscription": '"subscriptions": [{"service": str, "amount": number, "currency": "USD", "period": "monthly|yearly|weekly", "renews_on": "YYYY-MM-DD"}]',
    "flight": '"flights": [{"airline": str, "flight_number": "UA 1542", "from": "SFO", "to": "JFK", "depart": "YYYY-MM-DDTHH:MM", "arrive": "YYYY-MM-DDTHH:MM", "confirmation": str, "passenger": str}]',
    "hotel": '"hotels": [{"name": str, "address": str, "check_in": "YYYY-MM-DD", "check_out": "YYYY-MM-DD", "confirmation": str}]',
    "car": '"cars": [{"company": str, "pickup": "YYYY-MM-DDTHH:MM", "dropoff": "YYYY-MM-DDTHH:MM", "location": str, "confirmation": str}]',
    "receipt": '"receipts": [{"merchant": str, "amount": number (the final total paid), "currency": "USD", "date": "YYYY-MM-DD", "category": "airfare|lodging|transport|meals|conference|groceries|software|shopping|other"}]',
}
_PLURAL = {"subscription": "subscriptions", "flight": "flights", "hotel": "hotels", "car": "cars", "receipt": "receipts"}


def llm_prompt(it: dict, cats: set[str]) -> list[dict]:
    text = _item_text(it)[:3500]
    shapes = ",\n  ".join(_LLM_SHAPES[c] for c in sorted(cats))
    ref = D.to_date(it["ts"]).isoformat()
    return [{"role": "user", "content":
             f"The text below was received on {ref}. Extract any of these, using [] when there are none:\n"
             f"{{\n  {shapes}\n}}\nOne entry per flight segment (outbound and return are separate entries). "
             f"Use the company's name for service/merchant. Dates must be YYYY-MM-DD (resolve missing years "
             f"relative to {ref}); omit fields you cannot find.\n\nFrom: {it.get('author') or ''}\n---\n{text}\n---"}]


def _s(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, (list, dict)):
        return None
    s = str(v).strip()
    return s or None if s.lower() not in ("null", "none", "n/a", "unknown", "") else None


def _norm_amount(v, text: str) -> tuple[float | None, str | None]:
    if v is None:
        return None, None
    if isinstance(v, bool):
        return None, None
    if isinstance(v, (int, float)):
        amt, cur = float(v), None
    else:
        ms = find_money(str(v))
        if ms:
            amt, cur = ms[0].amount, ms[0].currency
        else:
            n = re.search(r"\d[\d,.]*", str(v))
            amt, cur = (_num(n.group(0)) if n else None), None
    if amt is None or amt <= 0:
        return None, None
    # hallucination guard: the number must appear in the source text
    variants = {f"{amt:.2f}", f"{amt:,.2f}", f"{amt:.2f}".replace(".", ","), f"{amt:g}", f"{int(amt)}" if amt == int(amt) else ""}
    if not any(v2 and v2 in text for v2 in variants):
        return None, None
    return round(amt, 2), cur


def _norm_currency(v, fallback: str | None) -> str:
    s = _s(v)
    if s:
        s2 = _CUR.get(s, s).upper()
        if re.fullmatch(r"[A-Z]{3}", s2):
            return s2
    return fallback or "USD"


def _norm_date(v, ref: date) -> str | None:
    s = _s(v)
    if not s:
        return None
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return None
    ds = D.find_dates(s, ref, relative=True)
    return ds[0].date.isoformat() if ds else None


def _norm_dt(v, ref: date) -> str | None:
    s = _s(v)
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T", 1) if re.match(r"^\d{4}-\d\d-\d\d \d", s) else s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt.isoformat(timespec="minutes") if (dt.hour or dt.minute or "T" in s or " " in s) else dt.date().isoformat()
    except ValueError:
        pass
    d = _norm_date(s, ref)
    if not d:
        return None
    t = D.find_times(s)
    return _iso_dt(date.fromisoformat(d), t[0][0]) if t else d


def _norm_flight_number(v, airline: str | None, text: str) -> str | None:
    s = _s(v)
    if not s:
        return None
    m = re.match(r"^\s*([A-Za-z0-9]{2})\s*-?\s*(\d{1,4})\s*$", s)
    if m and m.group(1).upper() in AIRLINES:
        code, num = m.group(1).upper(), int(m.group(2))
    else:
        n = re.search(r"(\d{1,4})", s)
        if not n:
            return None
        num = int(n.group(1))
        code = _AIRLINE_NAMES.get((airline or "").lower().replace(" airlines", "").replace(" air lines", "").strip())
        if not code:
            for nm, c in _AIRLINE_NAMES.items():
                if nm in (airline or "").lower():
                    code = c
                    break
        if not code:
            return None
    if not re.search(rf"(?<!\d){num}(?!\d)", text):
        return None
    return f"{code} {num}"


def _norm_code(v, text: str) -> str | None:
    s = _s(v)
    if not s:
        return None
    s = s.upper().replace(" ", "")
    return s if s in text.upper().replace(" ", "") else None


def _iata(v) -> str | None:
    s = _s(v)
    if not s:
        return None
    m = re.search(r"\b([A-Z]{3})\b", s.upper())
    return m.group(1) if m else None


def _canonical_service(name: str | None, author: str | None) -> str | None:
    """Keep service names stable across emails: 'Netflix Standard plan' -> 'Netflix' (the sender's brand)."""
    b = brand(author)
    if not name:
        return b or None
    generic = re.fullmatch(r"(?:your |the )?(?:monthly |annual )?(?:membership|subscription|plan|account|dues|billing)"
                           r"(?: dues| plan)?", name.strip(), re.I)
    if b and (generic or b.lower() in name.lower()):
        return b
    return name


def normalise(kind: str, raw: dict, text: str, ref: date, author: str | None = None) -> dict | None:
    """Validate one LLM-produced record into the exact data shape (None if unusable)."""
    if not isinstance(raw, dict):
        return None
    r = {str(k).lower().strip().replace(" ", "_"): v for k, v in raw.items()}
    if kind == "subscription":
        service = _canonical_service(_s(r.get("service") or r.get("name") or r.get("merchant")), author)
        amt, cur = _norm_amount(r.get("amount") or r.get("price"), text)
        renews = _norm_date(r.get("renews_on") or r.get("renewal_date") or r.get("next_billing_date") or r.get("date"), ref)
        if not service or not (amt or renews):
            return None
        d = {"service": service, "amount": amt, "currency": _norm_currency(r.get("currency"), cur),
             "period": _norm_period(r.get("period") or r.get("billing_period") or r.get("frequency")) or _period_anywhere(text) or "monthly",
             "renews_on": renews}
        url = _manage_url(text, service)
        if url:
            d["manage_url"] = url
        return d
    if kind == "flight":
        airline = _s(r.get("airline"))
        if not airline:
            code = _airline_in_text(f"{author or ''}\n{text}")
            airline = AIRLINES.get(code) if code else None
        fn = _norm_flight_number(r.get("flight_number") or r.get("flight") or r.get("number"), airline, text)
        if not fn:
            return None
        frm, to = _iata(r.get("from") or r.get("origin") or r.get("departure_airport")), _iata(r.get("to") or r.get("destination") or r.get("arrival_airport"))
        dep = _norm_dt(r.get("depart") or r.get("departure") or r.get("departure_time"), ref)
        if not (dep or (frm and to)):
            return None
        d = {"airline": AIRLINES.get(fn.split()[0], airline or ""), "flight_number": fn, "from": frm, "to": to,
             "depart": dep, "arrive": _norm_dt(r.get("arrive") or r.get("arrival") or r.get("arrival_time"), ref),
             "confirmation": _norm_code(r.get("confirmation") or r.get("confirmation_code"), text)}
        p = _s(r.get("passenger"))
        if p:
            d["passenger"] = p.title()
        return d
    if kind == "hotel":
        name = _s(r.get("name") or r.get("hotel"))
        ci = _norm_date(r.get("check_in") or r.get("checkin"), ref)
        if not name or not ci:
            return None
        co = _norm_date(r.get("check_out") or r.get("checkout"), ref)
        if co and co <= ci:
            co = None
        addr = _s(r.get("address"))
        d = {"name": name, "address": addr, "check_in": ci, "check_out": co,
             "confirmation": _norm_code(r.get("confirmation") or r.get("confirmation_number"), text)}
        city = _city_from_address(addr)
        if city:
            d["city"] = city
        return d
    if kind == "car":
        pu = _norm_dt(r.get("pickup") or r.get("pick_up"), ref)
        company = _s(r.get("company")) or brand(author)
        if not pu or not company:
            return None
        return {"company": company, "pickup": pu, "dropoff": _norm_dt(r.get("dropoff") or r.get("drop_off") or r.get("return"), ref),
                "location": _s(r.get("location")), "confirmation": _norm_code(r.get("confirmation"), text)}
    if kind == "receipt":
        merchant = _s(r.get("merchant") or r.get("vendor") or r.get("store")) or brand(author)
        amt, cur = _norm_amount(r.get("amount") or r.get("total"), text)
        if not merchant or not amt:
            return None
        cat = _s(r.get("category"))
        cats = {c for c, _ in CATEGORIES} | {"other"}
        dd = _norm_date(r.get("date"), ref) or ref.isoformat()
        return {"merchant": merchant, "amount": amt, "currency": _norm_currency(r.get("currency"), cur), "date": dd,
                "category": cat.lower() if cat and cat.lower() in cats else category_for(merchant, text),
                "business": False}
    return None


def _llm_records(out, cat: str) -> list:
    """Find the list of records for a category in whatever shape the model returned."""
    if isinstance(out, list):
        return [x for x in out if isinstance(x, dict)]
    if not isinstance(out, dict):
        return []
    keys = {str(k).lower().strip(): v for k, v in out.items()}
    for k in (_PLURAL[cat], cat, cat + "s", cat.replace("subscription", "subs")):
        if k in keys:
            v = keys[k]
            if isinstance(v, dict):
                return [v]
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
    for wrapper in ("data", "result", "results", "extractions"):
        if isinstance(keys.get(wrapper), (dict, list)):
            return _llm_records(keys[wrapper], cat)
    return []


class _LLM:
    def __init__(self) -> None:
        self.ok: bool | None = None
        self.calls = 0
        self.errors = 0
        self.detail = ""

    def usable(self) -> bool:
        if self.ok is None:
            try:
                self.ok, self.detail = models.available("fast")
            except Exception as e:  # noqa: BLE001
                self.ok, self.detail = False, str(e)
        return bool(self.ok)

    def run(self, it: dict, cats: set[str]) -> dict[str, list[dict]]:
        if not cats or not self.usable():
            return {}
        self.calls += 1
        try:
            out = models.chat_json(llm_prompt(it, cats), role="fast", system=LLM_SYSTEM)
        except models.ModelUnavailable as e:
            self.ok, self.detail = False, str(e)
            return {}
        except Exception:  # noqa: BLE001 — bad JSON etc.: keep rules-only results
            self.errors += 1
            return {}
        text = _item_text(it)
        ref = D.to_date(it["ts"])
        res: dict[str, list[dict]] = {}
        for cat in cats:
            recs = [normalise(cat, r, text, ref, it.get("author")) for r in _llm_records(out, cat)]
            res[cat] = [r for r in recs if r]
        return res


# ---------------------------------------------------------------- dedupe keys

def _key(kind: str, d: dict):
    if kind == "flight":
        return (d.get("flight_number"), (d.get("depart") or "")[:10])
    if kind == "hotel":
        return (d.get("confirmation") or (d.get("name") or "").lower(), d.get("check_in"))
    if kind == "subscription":
        return ((d.get("service") or "").lower(), d.get("amount"), d.get("renews_on"))
    if kind == "receipt":
        return ((d.get("merchant") or "").lower(), d.get("amount"), d.get("date"))
    if kind == "bill":
        return ((d.get("payee") or "").lower(), d.get("due"))
    if kind == "signature":
        return ((d.get("document") or "").lower(),)
    if kind == "car":
        return (d.get("confirmation") or (d.get("company") or "").lower(), d.get("pickup"))
    if kind == "task":
        return ((d.get("text") or "").lower(), d.get("due"))
    return None


_DEDUPE = ("flight", "hotel", "subscription", "receipt", "bill", "signature", "car", "task")


def _existing_keys() -> set:
    keys = set()
    q = ",".join("?" * len(_DEDUPE))
    for r in store.rows(f"SELECT kind, data FROM extractions WHERE kind IN ({q})", _DEDUPE):
        d = r["data"] if isinstance(r["data"], dict) else {}
        keys.add((r["kind"], _key(r["kind"], d)))
    return keys


def _merge_partial(partial: dict | None, llm: dict) -> dict:
    if not partial:
        return llm
    out = dict(llm)
    for k, v in partial.items():
        if v not in (None, "") and out.get(k) in (None, ""):
            out[k] = v
    return out


# ---------------------------------------------------------------- main entry

def extract_item(it: dict, ctx: Ctx, llm: _LLM | None = None) -> list[Found]:
    found, pending = rules_for(it, ctx)
    if llm is not None and pending:
        res = llm.run(it, pending)
        for cat, recs in res.items():
            if not recs:
                continue
            partials = [f for f in found if f.kind == cat]
            found = [f for f in found if f.kind != cat]
            for rec in recs:
                match = None
                for p in partials:
                    if cat == "flight" and p.data.get("flight_number") == rec.get("flight_number"):
                        match = p
                    elif cat != "flight" and len(partials) == 1:
                        match = p
                merged = _merge_partial(match.data if match else None, rec)
                if cat == "receipt":
                    keep = {k: v for k, v in (match.data if match else {}).items() if k in ("business", "business_reasons")}
                    merged.update(keep)
                found.append(_found(cat, merged, 0.65, "llm"))
            # partials for flights the model didn't return survive
            got = {f.data.get("flight_number") for f in found if f.kind == cat}
            found += [p for p in partials if cat == "flight" and p.data.get("flight_number") not in got]
    # receipts from llm need the business/account inference too
    for f in found:
        if f.kind == "receipt" and f.method == "llm" and "business_reasons" not in f.data:
            meta = it.get("meta") or {}
            reasons = []
            if str(meta.get("account") or "").lower() in ctx.work_addrs or \
                    {p.lower() for p in (it.get("participants") or [])} & ctx.work_addrs:
                reasons.append("work_account")
            if f.data.get("category") == "conference":
                reasons.append("conference")
            f.data["business"] = bool(reasons)
            if reasons:
                f.data["business_reasons"] = reasons
    return found


def extract_pending(progress: Callable[[str], None] | None = None, limit: int | None = None) -> int:
    t0 = time.time()
    sql = "SELECT * FROM items WHERE extracted_at IS NULL ORDER BY ts, id"
    args: list = []
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    items = store.rows(sql, args)
    ctx = Ctx.build()
    llm = _LLM()
    keys = _existing_keys()
    conn = db.get()
    by_kind: dict[str, int] = {}
    for i, it in enumerate(items):
        try:
            found = extract_item(it, ctx, llm)
        except Exception as e:  # noqa: BLE001 — one odd item never stops the run
            found = []
            store.log_activity("extract", f"extraction failed for item {it['id']}: {type(e).__name__}: {e}")
        for f in found:
            k = (f.kind, _key(f.kind, f.data)) if f.kind in _DEDUPE else None
            if k is not None:
                if k in keys:
                    continue
                keys.add(k)
            store.add_extraction(it["id"], f.kind, f.data, f.ts, f.confidence, f.method)
            by_kind[f.kind] = by_kind.get(f.kind, 0) + 1
        conn.execute("UPDATE items SET extracted_at=? WHERE id=?", (config.now(), it["id"]))
        conn.commit()
        if progress and (i + 1) % 25 == 0:
            progress(f"extract: {i + 1}/{len(items)} items")
    linked = link_trips(ctx)
    annotate_subscriptions()
    LAST_STATS.clear()
    LAST_STATS.update({"items": len(items), "by_kind": by_kind, "llm_calls": llm.calls, "llm_errors": llm.errors,
                       "llm_available": llm.ok, "llm_detail": llm.detail, "receipts_linked": linked,
                       "seconds": round(time.time() - t0, 2)})
    if progress:
        progress(f"extract: {len(items)} items, {sum(by_kind.values())} facts, {llm.calls} model calls")
    if items:
        store.log_activity("extract", f"{len(items)} items → {sum(by_kind.values())} facts", LAST_STATS)
    return len(items)


# ---------------------------------------------------------------- trips + post-passes

def _d(v) -> date | None:
    return D.parse_date(v) if v else None


def trip_windows(ctx: Ctx | None = None) -> list[dict]:
    """Group flights/hotels/cars into trips (see module docstring)."""
    ctx = ctx or Ctx.build()
    flights = []
    for e in store.extractions("flight"):
        d = e["data"]
        dep = _d(d.get("depart"))
        if dep:
            flights.append((dep, _d(d.get("arrive")) or dep, d, e))
    flights.sort(key=lambda x: (x[0], x[2].get("depart") or ""))
    trips: list[dict] = []
    i = 0
    while i < len(flights):
        dep, arr, d, e = flights[i]
        origin = _metro(d.get("from"))
        legs = [flights[i]]
        j = i + 1
        while j < len(flights) and (flights[j][0] - legs[-1][1]).days <= 21:
            if flights[j][2].get("from") and legs[-1][2].get("to") and \
                    _metro(flights[j][2]["from"]) != _metro(legs[-1][2]["to"]) and _metro(flights[j][2]["from"]) == origin:
                break  # starts from home again: a new trip
            legs.append(flights[j])
            j += 1
            if origin and _metro(legs[-1][2].get("to")) == origin:
                break
        returned = bool(origin) and _metro(legs[-1][2].get("to")) == origin and len(legs) > 1
        dest = d.get("to") or "unknown"
        trips.append({"key": trip_key(dest, dep), "dest": dest_slug(dest), "start": dep.isoformat(),
                      "end": (legs[-1][1] if returned else max(l[1] for l in legs)).isoformat(),
                      "flights": [l[3]["id"] for l in legs], "hotels": [], "cars": [], "returned": returned,
                      "item_ids": {l[3]["item_id"] for l in legs}})
        i = j

    def attach(kind: str, start_field: str, end_field: str, place):
        for e in store.extractions(kind):
            d = e["data"]
            s = _d(d.get(start_field))
            if not s:
                continue
            en = _d(d.get(end_field)) or s
            for t in trips:
                ts_, te_ = date.fromisoformat(t["start"]), date.fromisoformat(t["end"])
                if ts_ - timedelta(days=1) <= s <= te_:
                    t[kind + "s"].append(e["id"])
                    t["item_ids"].add(e["item_id"])
                    if not t["returned"] and en > te_:
                        t["end"] = en.isoformat()
                    break
            else:
                trips.append({"key": trip_key(place(d), s), "dest": dest_slug(place(d)), "start": s.isoformat(),
                              "end": en.isoformat(), "flights": [], "hotels": [e["id"]] if kind == "hotel" else [],
                              "cars": [e["id"]] if kind == "car" else [], "returned": False, "item_ids": {e["item_id"]}})

    attach("hotel", "check_in", "check_out", lambda d: d.get("city") or _city_from_address(d.get("address")) or d.get("name"))
    attach("car", "pickup", "dropoff", lambda d: d.get("location") or d.get("company"))

    # work context
    for t in trips:
        ids = list(t["item_ids"])
        work = False
        if ids and ctx.work_addrs:
            q = ",".join("?" * len(ids))
            for r in store.rows(f"SELECT participants, meta FROM items WHERE id IN ({q})", ids):
                parts = {p.lower() for p in (r.get("participants") or [])}
                acct = str((r.get("meta") or {}).get("account") or "").lower()
                if parts & ctx.work_addrs or acct in ctx.work_addrs:
                    work = True
                    break
        place = t["dest"].replace("-", " ") if t["dest"] != "unknown" else ""
        if not work and ctx.work_domains and place:
            s = D.day_start(date.fromisoformat(t["start"]))
            e = D.day_start(date.fromisoformat(t["end"])) + 86400
            for r in store.items_between(s, e, ["event"]):
                meta = r.get("meta") or {}
                cal = str(meta.get("calendar") or "").lower()
                emails = {str(a.get("email") or "").lower() for a in meta.get("attendees") or [] if isinstance(a, dict)}
                is_work = any(cal.endswith("@" + w) or cal == w for w in ctx.work_domains) or \
                    any(x.split("@")[-1] in ctx.work_domains for x in emails if x and x not in ctx.my_addrs)
                where = f"{r.get('title') or ''} {meta.get('location') or ''}".lower()
                # only events that happen *at the destination* count (recurring meetings back home don't)
                if is_work and place and place in where:
                    work = True
                    break
        t["work"] = work
        t["item_ids"] = sorted(t["item_ids"])
    trips.sort(key=lambda t: t["start"])
    return trips


def link_trips(ctx: Ctx | None = None) -> int:
    """Set receipt.trip_key / business from trip windows. Returns receipts linked to a trip."""
    trips = trip_windows(ctx)
    conn = db.get()
    linked = 0
    for e in store.extractions("receipt"):
        d = dict(e["data"])
        rd = _d(d.get("date"))
        trip = next((t for t in trips if e["item_id"] in t["item_ids"]), None)
        if trip is None and rd:
            trip = next((t for t in trips if date.fromisoformat(t["start"]) <= rd <= date.fromisoformat(t["end"])), None)
        reasons = [r for r in (d.get("business_reasons") or []) if r != "work_trip"]
        if trip:
            d["trip_key"] = trip["key"]
            linked += 1
            if trip["work"]:
                reasons.append("work_trip")
        else:
            d.pop("trip_key", None)
        d["business"] = bool(reasons)
        if reasons:
            d["business_reasons"] = reasons
        else:
            d.pop("business_reasons", None)
        if d != e["data"]:
            conn.execute("UPDATE extractions SET data=? WHERE id=?", (json.dumps(d), e["id"]))
    conn.commit()
    return linked


def _fts_phrase(s: str) -> str:
    return '"' + s.replace('"', " ") + '"'


def annotate_subscriptions() -> None:
    """subscription.last_used = latest other item mentioning the service (absent if none)."""
    conn = db.get()
    sub_items = {r["item_id"] for r in store.rows("SELECT item_id FROM extractions WHERE kind='subscription'")}
    now = config.now()
    for e in store.extractions("subscription"):
        d = dict(e["data"])
        service = (d.get("service") or "").strip()
        if not service:
            continue
        src = store.get_item(e["item_id"]) or {}
        dom = _addr(src.get("author"))[1].split("@")[-1]
        base = dom.split(".")[-2] if dom.count(".") >= 1 else dom
        terms = set(_SERVICE_ALIASES.get(service.lower(), []))
        terms.add(service.lower())
        words = [w for w in re.findall(r"[a-z0-9]+", service.lower()) if len(w) >= 4 and w not in ("club", "plus", "premium", "climbing", "family")]
        if words:
            terms.add(words[0])
        q = " OR ".join(_fts_phrase(t) for t in sorted(terms))
        try:
            hits = store.rows("SELECT i.id, i.ts, i.author FROM items_fts f JOIN items i ON i.id=f.rowid "
                              "WHERE items_fts MATCH ? AND i.ts<=? ORDER BY i.ts DESC LIMIT 50", (q, now))
        except Exception:  # noqa: BLE001 — FTS syntax edge cases
            hits = []
        last = None
        n = 0
        for h in hits:
            if h["id"] in sub_items:
                continue
            hd = _addr(h.get("author"))[1].split("@")[-1]
            if hd and base and base in hd:
                continue
            n += 1
            last = last or h["ts"]
        d.pop("last_used", None)
        d.pop("mentions", None)
        if last is not None:
            d["last_used"] = D.to_date(last).isoformat()
            d["mentions"] = n
        if d != e["data"]:
            conn.execute("UPDATE extractions SET data=? WHERE id=?", (json.dumps(d), e["id"]))
    conn.commit()


def extract_text(text: str, title: str = "", author: str | None = None, ts: float | None = None,
                 kind: str = "email", meta: dict | None = None) -> dict[str, list[dict]]:
    """Rules only, on a bare text (handy for tests and debugging)."""
    it = {"id": 0, "kind": kind, "title": title, "body": text, "author": author, "ts": ts or config.now(),
          "meta": meta or {}, "participants": []}
    found, _ = rules_for(it, Ctx())
    out: dict[str, list[dict]] = {}
    for f in found:
        out.setdefault(f.kind, []).append(f.data)
    return out
