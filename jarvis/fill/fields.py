"""Which form fields are which: pure functions, no AppKit (unit-tested on many real-world labels).

    classify_field(label, placeholder=None, role=None, autocomplete=None, identifier=None) -> kind | None
    element_kind(el) -> kind | None          the same for an observation element dict (Take Over)
    detect_form(fields) -> dict | None       is this a form worth a "Fill with Jarvis" button?

Kinds: email, name, first_name, last_name, phone, company, address_line1, address_line2, city,
state, zip, country, card_number, card_expiry, card_exp_month, card_exp_year, card_name, cvc,
password. Anything else (search boxes, coupons, gift cards, one-time codes, comments...) is None.
"""
from __future__ import annotations

import re
import unicodedata

KINDS = ("email", "name", "first_name", "last_name", "phone", "company", "address_line1", "address_line2", "city",
         "state", "zip", "country", "card_number", "card_expiry", "card_exp_month", "card_exp_year", "card_name",
         "cvc", "password")
CARD_KINDS = {"card_number", "card_expiry", "card_exp_month", "card_exp_year", "card_name"}
NEVER_FILLED = {"password", "cvc"}           # the user types these themselves
LABELS = {"email": "email", "name": "full name", "first_name": "first name", "last_name": "last name",
          "phone": "phone", "company": "company", "address_line1": "address", "address_line2": "address line 2",
          "city": "city", "state": "state / region", "zip": "postal code", "country": "country",
          "card_number": "card number", "card_expiry": "card expiry (MM/YY)", "card_exp_month": "card expiry month",
          "card_exp_year": "card expiry year", "card_name": "name on card", "cvc": "security code (CVC)",
          "password": "password"}

# HTML autocomplete tokens (https://html.spec.whatwg.org/#autofill) → kind
AUTOCOMPLETE = {
    "email": "email", "username": None, "name": "name", "given-name": "first_name", "family-name": "last_name",
    "additional-name": None, "nickname": None, "tel": "phone", "tel-national": "phone", "organization": "company",
    "street-address": "address_line1", "address-line1": "address_line1", "address-line2": "address_line2",
    "address-line3": None, "address-level2": "city", "address-level1": "state", "postal-code": "zip",
    "country": "country", "country-name": "country", "cc-number": "card_number", "cc-exp": "card_expiry",
    "cc-exp-month": "card_exp_month", "cc-exp-year": "card_exp_year", "cc-name": "card_name",
    "cc-given-name": "card_name", "cc-family-name": "card_name", "cc-csc": "cvc", "current-password": "password",
    "new-password": "password", "one-time-code": None, "off": None, "on": None,
}

# Fields that look personal but must never be filled from the profile (checked across every hint).
EXCLUDE = re.compile(
    r"\b(search|suche|buscar|rechercher|coupon|promo|promotion|discount|voucher|gift ?card|giftcard|"
    r"redeem|referral|one ?time|otp|verification code|2fa|captcha|comment|comments|message|note|notes|"
    r"instructions|subject|query|keyword|keywords|quantity|qty|amount|tip|user ?name|login|benutzername|usuario|"
    r"nom d utilisateur|ip address|url|website|web site)\b")

_W = r"(?<![a-z0-9])"          # word start
_E = r"(?![a-z0-9])"           # word end

# (kind, pattern) in priority order: the first match wins.
RULES: list[tuple[str, re.Pattern]] = [(k, re.compile(p)) for k, p in [
    ("password", _W + r"(password|passwort|passcode|contrasena|mot de passe|senha|wachtwoord|pin)" + _E),
    ("cvc", _W + r"(cvc|cvc2|cvv|cvv2|csc|security code|card code|verification (number|value)|"
                 r"card verification|codigo de seguridad|code de securite|cryptogramme|pruefnummer|prufnummer|"
                 r"kartenpruefnummer|kartenprufnummer|sicherheitscode)" + _E),
    ("card_name", _W + r"(name on (the )?card|cardholder|card holder|card ?holder name|name of card ?holder|"
                       r"cc ?name|nombre (del|en la) (titular|tarjeta)|titular( de la tarjeta)?|karteninhaber|"
                       r"titulaire( de la carte)?|nom sur la carte)" + _E),
    ("card_exp_month", _W + r"(exp(iry|iration)? ?month|expiration month|month of expiry|cc ?exp ?month|"
                            r"mes de (vencimiento|caducidad))" + _E + r"|^mm$"),
    ("card_exp_year", _W + r"(exp(iry|iration)? ?year|expiration year|year of expiry|cc ?exp ?year|"
                           r"ano de (vencimiento|caducidad))" + _E + r"|^(yy|yyyy)$"),
    ("card_expiry", _W + r"(expir(y|ation|es)( date)?|exp\.? ?date|exp|valid (thru|through|until)|good thru|"
                         r"mm ?/ ?yy(yy)?|mm ?yy|cc ?exp|fecha de (vencimiento|caducidad)|vencimiento|caducidad|"
                         r"ablaufdatum|gultig bis|gueltig bis|date d ?expiration|expiration)" + _E),
    ("card_number", _W + r"(card ?number|card no|card num|credit card|debit card|cc ?number|cc ?num|ccnum|"
                         r"numero de (la )?tarjeta|tarjeta|kartennummer|kreditkarte|numero de (la )?carte|"
                         r"carte bancaire)" + _E + r"|^\s*(\d{4} ?){4}\s*$|^\s*(x{4} ?){3}\d{4}\s*$"),
    ("email", _W + r"(e ?mail|email address|correo( electronico)?|courriel|adresse e ?mail|indirizzo email|"
                   r"mail)" + _E + r"|@"),
    ("company", _W + r"(company|company name|organi[sz]ation|business( name)?|employer|empresa|firma|firmenname|"
                     r"unternehmen|societe|entreprise|azienda)" + _E),
    ("name", _W + r"(full ?name|your name|nombre completo|nom complet|nome completo|vollstandiger name|"
                  r"vollstaendiger name)" + _E),
    ("first_name", _W + r"(first ?name|given ?name|forename|fname|nombre|vorname|prenom|nome)" + _E),
    ("last_name", _W + r"(last ?name|family ?name|surname|lname|apellidos?|nachname|familienname|nom de famille|"
                       r"nom|cognome)" + _E),
    ("name", _W + r"(name)" + _E),
    ("phone", _W + r"(phone|phone number|mobile|mobile number|cell|cellphone|tel|telephone|telefono|telefon|"
                   r"telefonnummer|handy|handynummer|movil|celular|portable|numero de telephone)" + _E),
    ("address_line2", _W + r"(address ?line ?2|address 2|addr ?2|line 2|apt|apartment|suite|unit|flat|building|"
                           r"floor|piso|departamento|apartamento|wohnung|adresszusatz|complement( d ?adresse)?|"
                           r"appartement)" + _E),
    ("zip", _W + r"(zip|zip code|zipcode|postal|postal code|postcode|post code|plz|postleitzahl|codigo postal|"
                 r"code postal|cap|cod postal)" + _E),
    ("city", _W + r"(city|town|suburb|locality|ciudad|localidad|poblacion|stadt|ort|wohnort|ville|citta|municipio)" + _E),
    ("country", _W + r"(country|country region|nation|pais|land|pays|paese)" + _E),
    ("state", _W + r"(state|province|region|county|state province|provincia|estado|bundesland|departement|"
                   r"prefecture)" + _E),
    ("address_line1", _W + r"(address|address ?line ?1|address 1|addr ?1|street|street address|billing address|"
                           r"shipping address|direccion|calle|domicilio|strasse|adresse|anschrift|rue|"
                           r"indirizzo)" + _E),
]]

_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def normalize(text: str | None) -> str:
    """Lowercase, accents stripped, camelCase / snake_case / punctuation split into words."""
    if not text:
        return ""
    t = _CAMEL.sub(" ", str(text))
    t = unicodedata.normalize("NFKD", t)
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).replace("ß", "ss")
    t = t.lower().replace("’", "'").replace("'", " ")
    t = re.sub(r"\((required|optional|obligatoire|obligatorio|pflichtfeld|optional)\)", " ", t)
    t = re.sub(r"[_\-.:*#|\[\](){}\"]+", " ", t)
    t = re.sub(r"\s*/\s*", " / ", t)
    return " ".join(t.split())


def _match(text: str) -> str | None:
    if not text:
        return None
    for kind, rx in RULES:
        if rx.search(text):
            return kind
    return None


def classify_field(label: str | None, placeholder: str | None = None, role: str | None = None,
                   autocomplete: str | None = None, identifier: str | None = None) -> str | None:
    """What a field is for, from what a browser exposes about it. None = not a field Jarvis fills.

    Hints are tried in order — autocomplete token, label, placeholder, DOM id/name — and the first
    one that says something wins; excluded purposes (search, coupon, gift card, one-time code...)
    win over everything. Password fields (AXSecureTextField) are "password" unless they are a
    card's security code (some shops mask the CVC)."""
    secure = (role or "") in ("AXSecureTextField", "secure", "password")
    texts = [normalize(label), normalize(placeholder), normalize(identifier)]
    joined = " ".join(t for t in texts if t)
    if EXCLUDE.search(joined) and not re.search(r"\b(card|tarjeta|carte|karte)\b", joined.replace("gift card", "")):
        return None
    if (role or "") in ("AXSearchField",):
        return None
    ac = " ".join(str(autocomplete or "").lower().split())
    if ac:
        tokens = [t for t in ac.split() if t not in ("shipping", "billing", "home", "work", "mobile")
                  and not t.startswith("section-")]
        for tok in tokens:
            if tok in AUTOCOMPLETE:
                kind = AUTOCOMPLETE[tok]
                if kind is None:
                    return None
                return "cvc" if secure and kind == "cvc" else ("password" if secure and kind != "cvc" else kind)
    for t in texts:
        kind = _match(t)
        if kind:
            if secure and kind != "cvc":
                return "password"
            return kind
    return "password" if secure else None


def element_kind(el: dict | None) -> str | None:
    """classify_field for an observation element (Take Over / desktop dicts)."""
    if not el:
        return None
    role = "AXSecureTextField" if el.get("secure") or "AXSecureTextField" in (el.get("ax_role"), el.get("subrole")) \
        else (el.get("subrole") or el.get("ax_role") or el.get("role"))
    return classify_field(el.get("name"), el.get("placeholder"), role, el.get("autocomplete"),
                          el.get("identifier") or el.get("description"))


# ---------------------------------------------------------------- the form heuristic

MIN_FIELDS = 2


def detect_form(fields: list[dict]) -> dict | None:
    """fields: [{kind, empty, visible, label?, frame?}] → the form summary, or None.

    A fillable form = at least MIN_FIELDS visible, empty fields of a known kind other than
    password (a login box with just email + password is not worth a button)."""
    usable = [f for f in fields if f.get("visible", True) and f.get("kind") and f["kind"] != "password"]
    empty = [f for f in usable if f.get("empty", True)]
    if len(empty) < MIN_FIELDS:
        return None
    kinds: dict[str, int] = {}
    for f in empty:
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    first = next((f.get("frame") for f in empty if f.get("frame")), None)
    return {
        "count": len(empty),
        "kinds": kinds,
        "fields": [{"kind": f["kind"], "label": _clip(f.get("label") or LABELS[f["kind"]], 40)} for f in empty][:20],
        "has_card": any(f["kind"] in CARD_KINDS for f in empty),
        "has_cvc": any(f["kind"] == "cvc" for f in usable),
        "first_frame": first,
    }


def summary_text(kinds: dict[str, int]) -> str:
    """'Email, name, address, card' — a short caption for the button."""
    groups = [("email", ("email",)), ("name", ("name", "first_name", "last_name")), ("phone", ("phone",)),
              ("address", ("address_line1", "address_line2", "city", "state", "zip", "country")),
              ("company", ("company",)), ("card", tuple(CARD_KINDS) + ("cvc",))]
    out = [g for g, ks in groups if any(k in kinds for k in ks)]
    return (", ".join(out[:4]) or "this form").capitalize()


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"
