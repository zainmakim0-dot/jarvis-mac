"""Fill with Jarvis: field classification on real-world labels / placeholders, the form heuristic, the goal."""
from __future__ import annotations

import pytest

from jarvis.agent import workflows
from jarvis.fill.fields import classify_field, detect_form, element_kind, normalize, summary_text
from jarvis.fill.flow import GOAL_LIMIT, build_goal


@pytest.mark.parametrize("label,kind", [
    # email
    ("Email", "email"), ("Email address", "email"), ("E-Mail", "email"), ("E-mail address *", "email"),
    ("Your email", "email"), ("Confirm email", "email"), ("Correo electrónico", "email"), ("Correo", "email"),
    ("Courriel", "email"), ("Adresse e-mail", "email"), ("Email or phone number", "email"),
    # names
    ("First name", "first_name"), ("First Name*", "first_name"), ("Given name", "first_name"),
    ("Vorname", "first_name"), ("Nombre", "first_name"), ("Prénom", "first_name"),
    ("Last name", "last_name"), ("Surname", "last_name"), ("Family name", "last_name"), ("Nachname", "last_name"),
    ("Apellidos", "last_name"), ("Apellido", "last_name"), ("Nom", "last_name"),
    ("Full name", "name"), ("Name", "name"), ("Your name", "name"), ("Nombre completo", "name"),
    ("Nom complet", "name"),
    # contact + company
    ("Phone", "phone"), ("Phone number (optional)", "phone"), ("Mobile number", "phone"), ("Telephone", "phone"),
    ("Teléfono", "phone"), ("Telefonnummer", "phone"), ("Tel.", "phone"),
    ("Company", "company"), ("Company name (optional)", "company"), ("Organization", "company"),
    ("Firma", "company"), ("Empresa", "company"),
    # address
    ("Address", "address_line1"), ("Street address", "address_line1"), ("Address line 1", "address_line1"),
    ("Billing address", "address_line1"), ("Dirección", "address_line1"), ("Straße und Hausnummer", "address_line1"),
    ("Adresse", "address_line1"), ("Mailing address", "address_line1"),
    ("Address line 2", "address_line2"), ("Apartment, suite, etc. (optional)", "address_line2"),
    ("Apt / Suite", "address_line2"), ("Unit", "address_line2"),
    ("City", "city"), ("Town / City", "city"), ("Ciudad", "city"), ("Stadt", "city"), ("Ville", "city"),
    ("State", "state"), ("State / Province", "state"), ("Province", "state"), ("Region", "state"),
    ("ZIP code", "zip"), ("Zip", "zip"), ("Postal code", "zip"), ("Postcode", "zip"), ("PLZ", "zip"),
    ("Postleitzahl", "zip"), ("Código postal", "zip"), ("Code postal", "zip"),
    ("Country", "country"), ("Country/Region", "country"), ("País", "country"), ("Land", "country"),
    ("Pays", "country"),
    # card
    ("Card number", "card_number"), ("Credit card number", "card_number"), ("Debit card", "card_number"),
    ("Kartennummer", "card_number"), ("Número de tarjeta", "card_number"), ("Numéro de carte", "card_number"),
    ("Expiration date", "card_expiry"), ("Expiry date (MM/YY)", "card_expiry"), ("Expires", "card_expiry"),
    ("Valid thru", "card_expiry"), ("Fecha de caducidad", "card_expiry"), ("Ablaufdatum", "card_expiry"),
    ("Expiry month", "card_exp_month"), ("Expiration year", "card_exp_year"),
    ("Name on card", "card_name"), ("Cardholder name", "card_name"), ("Name of cardholder", "card_name"),
    ("Karteninhaber", "card_name"), ("Titular de la tarjeta", "card_name"),
    ("CVC", "cvc"), ("CVV", "cvc"), ("Security code", "cvc"), ("Card security code", "cvc"),
    ("Código de seguridad", "cvc"), ("Prüfnummer", "cvc"), ("Card verification code", "cvc"),
    # never filled from the profile
    ("Password", "password"), ("Confirm password", "password"), ("Passwort", "password"),
    ("Contraseña", "password"), ("Mot de passe", "password"),
])
def test_labels(label, kind):
    assert classify_field(label) == kind


@pytest.mark.parametrize("label", [
    "Search", "Search products", "Promo code", "Discount code", "Gift card number", "Gift card", "Coupon",
    "Username", "User name", "Verification code", "One-time code", "Order notes", "Comments", "Message",
    "Quantity", "IP address", "Website", "Referral code", "", None,
])
def test_not_profile_fields(label):
    assert classify_field(label) is None


@pytest.mark.parametrize("label,placeholder,ident,kind", [
    (None, "you@example.com", None, "email"),
    ("", "1234 1234 1234 1234", None, "card_number"),
    (None, "MM / YY", None, "card_expiry"),
    (None, "MM/YYYY", None, "card_expiry"),
    (None, "MM", None, "card_exp_month"),
    (None, "YY", None, "card_exp_year"),
    (None, "CVC", None, "cvc"),
    (None, None, "billing_postal_code", "zip"),
    (None, None, "firstName", "first_name"),
    (None, None, "lname", "last_name"),
    (None, None, "cardNumber", "card_number"),
    (None, None, "cc-exp", "card_expiry"),
    (None, None, "addr2", "address_line2"),
    ("Name", "Jane Appleseed", None, "name"),          # the label wins
    ("", "Street and house number", None, "address_line1"),
])
def test_placeholders_and_ids(label, placeholder, ident, kind):
    assert classify_field(label, placeholder, "AXTextField", None, ident) == kind


@pytest.mark.parametrize("ac,kind", [
    ("email", "email"), ("given-name", "first_name"), ("family-name", "last_name"), ("tel", "phone"),
    ("shipping address-line1", "address_line1"), ("billing address-line2", "address_line2"),
    ("address-level2", "city"), ("address-level1", "state"), ("postal-code", "zip"), ("country-name", "country"),
    ("organization", "company"), ("cc-number", "card_number"), ("cc-exp", "card_expiry"),
    ("cc-exp-month", "card_exp_month"), ("cc-name", "card_name"), ("cc-csc", "cvc"),
    ("current-password", "password"), ("one-time-code", None), ("username", None), ("off", None),
])
def test_autocomplete_tokens_win(ac, kind):
    assert classify_field("Something else", None, "AXTextField", ac) == kind


def test_secure_fields_are_passwords_unless_a_security_code():
    assert classify_field("PIN or password", None, "AXSecureTextField") == "password"
    assert classify_field("", None, "AXSecureTextField") == "password"
    assert classify_field("Email", None, "AXSecureTextField") == "password"   # masked → never filled
    assert classify_field("CVC", None, "AXSecureTextField") == "cvc"
    assert classify_field("Search", None, "AXSearchField") is None


def test_element_kind_reads_observation_dicts():
    assert element_kind({"name": "Card number", "ax_role": "AXTextField"}) == "card_number"
    assert element_kind({"name": "", "placeholder": "you@example.com", "ax_role": "AXTextField"}) == "email"
    assert element_kind({"name": "Security code", "secure": True}) == "cvc"
    assert element_kind({"name": "Account password", "ax_role": "AXTextField"}) == "password"
    assert element_kind({"name": "x", "identifier": "postcode"}) == "zip"
    assert element_kind(None) is None


def test_normalize():
    assert normalize("billing_postalCode") == "billing postal code"
    assert normalize("Straße*") == "strasse"
    assert normalize("E-Mail (required):") == "e mail"


# ---------------------------------------------------------------- the form heuristic

def F(kind, empty=True, visible=True, label=None, frame=None):
    return {"kind": kind, "empty": empty, "visible": visible, "label": label or kind, "frame": frame}


def test_checkout_form_is_detected():
    form = detect_form([F("email", label="Email"), F("first_name"), F("last_name"), F("address_line1"),
                        F("card_number", frame=(10, 20, 300, 30)), F("card_expiry"), F("cvc"), F(None)])
    assert form["count"] == 7 and form["has_card"] and form["has_cvc"]
    assert form["kinds"]["email"] == 1 and "None" not in str(form["kinds"])
    assert form["first_frame"] == (10, 20, 300, 30)
    assert form["fields"][0] == {"kind": "email", "label": "Email"}


def test_login_and_single_fields_are_not_forms():
    assert detect_form([F("email"), F("password")]) is None                 # a login box
    assert detect_form([F("email")]) is None                                 # a newsletter box
    assert detect_form([F(None), F(None), F(None)]) is None                  # search / comment boxes
    assert detect_form([]) is None


def test_filled_or_hidden_fields_dont_count():
    assert detect_form([F("email", empty=False), F("name"), F("phone", visible=False)]) is None
    assert detect_form([F("email", empty=False), F("name"), F("phone")])["count"] == 2


def test_summary_caption():
    assert summary_text({"email": 1, "first_name": 1, "card_number": 1, "zip": 1}) == "Email, name, address, card"
    assert summary_text({}) == "This form"


# ---------------------------------------------------------------- the goal

FIELDS = [{"kind": "email", "label": "Email"}, {"kind": "first_name", "label": "First name"},
          {"kind": "card_number", "label": "Card number"}, {"kind": "cvc", "label": "CVC"}]


def test_goal_names_the_browser_page_and_rules():
    g = build_goal("Google Chrome", "Checkout — Shop", FIELDS, has_card=True, has_cvc=True, card_saved=True)
    assert g.startswith("Fill in the form on the current page in Google Chrome (‘Checkout — Shop’) with the user's "
                        "details. Fill every field you have data for, leave the rest. Do not submit, pay, or press "
                        "the final button — stop and say done when the fields are filled.")
    assert "{{card_number}}" in g and "{{card_expiry}}" in g and "{{card_name}}" in g
    assert "Never type the security code" in g
    assert "“Email” = email" in g and "“Card number” = card number" in g and "“CVC” = security code (CVC) (skip)" in g


def test_goal_without_a_saved_card_says_leave_card_fields():
    g = build_goal("Safari", None, FIELDS, has_card=True, has_cvc=False, card_saved=False)
    assert "No payment card is saved" in g and "{{card_number}}" not in g and "in Safari with" in g


def test_goal_fits_the_takeover_limit():
    many = [{"kind": "email", "label": "Some very long label number %d for this field" % i} for i in range(60)]
    g = build_goal("Google Chrome", "T" * 300, many, True, True, True)
    assert len(g) <= GOAL_LIMIT
    tid = workflows.create_workflow_task("takeover", {"goal": g, "app": "Google Chrome", "fill": True})
    from jarvis import store
    t = store.get_task(tid)
    assert t["title"] == "Fill the form in Google Chrome"
    full = workflows.goal_for("takeover", t["params"])
    assert "in Google Chrome only" in full and "never click Pay" in full
    assert "do it and Jarvis asks the user for approval" not in full     # the plain takeover rule isn't mixed in
