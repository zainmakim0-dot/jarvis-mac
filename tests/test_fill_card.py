"""The payment card: validation, the Keychain adapter (always a fake in tests), placeholders and masking."""
from __future__ import annotations

import json
import subprocess
import time

import pytest

from jarvis.fill import card

VISA = "4111 1111 1111 1111"
VISA_D = "4111111111111111"


def test_luhn_and_brand():
    assert card.luhn_ok(VISA) and card.luhn_ok("4242424242424242") and card.luhn_ok("378282246310005")
    assert not card.luhn_ok("4111 1111 1111 1112") and not card.luhn_ok("1234") and not card.luhn_ok("")
    assert card.brand(VISA) == "Visa" and card.brand("5555555555554444") == "Mastercard"
    assert card.brand("2223003122003222") == "Mastercard" and card.brand("378282246310005") == "Amex"
    assert card.brand("6011111111111117") == "Discover" and card.brand("9999") == "Card"


def test_expiry_normalisation():
    now = time.mktime((2026, 10, 21, 12, 0, 0, 0, 0, -1))
    assert card.normalize_expiry("8/29", now) == "08/29"
    assert card.normalize_expiry("08 / 2029", now) == "08/29"
    assert card.normalize_expiry("0829", now) == "08/29"
    assert card.normalize_expiry("10/26", now) == "10/26"         # this month still works
    for bad in ("13/29", "00/29", "9/26", "tomorrow", ""):
        with pytest.raises(ValueError):
            card.normalize_expiry(bad, now)


def test_save_load_mask_delete(fake_keychain):
    m = card.save_card(VISA, "  Zain   Makim ", "8/29", "94110")
    assert m == {"brand": "Visa", "last4": "1111", "expiry": "08/29", "name": "Zain Makim", "zip": "94110",
                 "label": "Visa •••• 1111, exp 08/29"}
    raw = fake_keychain.items[(card.SERVICE, card.ACCOUNT)]
    assert json.loads(raw)["number"] == VISA_D and "cvc" not in raw.lower()
    c = card.load_card()
    assert c.number == VISA_D and c.last4 == "1111"
    assert VISA_D not in repr(c) and VISA_D not in str(c) and "•••• 1111" in repr(c)
    assert card.masked()["last4"] == "1111" and VISA_D not in json.dumps(card.masked())
    assert card.delete_card() is True and card.load_card() is None and card.masked() is None
    assert card.delete_card() is False


@pytest.mark.parametrize("number,name,expiry,zip_,msg", [
    ("4111 1111 1111 1112", "A B", "08/29", "", "doesn't look right"),
    (VISA, "", "08/29", "", "name"),
    (VISA, "A B", "08-2", "", "MM/YY"),
    (VISA, "A B", "08/29", "<script>", "ZIP"),
])
def test_save_rejects_bad_cards(number, name, expiry, zip_, msg):
    with pytest.raises(ValueError, match=msg):
        card.save_card(number, name, expiry, zip_)
    assert card.load_card() is None


def test_placeholders_and_substitution():
    card.save_card(VISA, "Zain Makim", "08/29", "94110")
    c = card.load_card()
    assert card.placeholders_in("{{card_number}}") == ["card_number"]
    assert card.placeholders_in("{{ card_exp_month }}/{{card_exp_year}}") == ["card_exp_month", "card_exp_year"]
    assert card.placeholders_in("{{name}} {{card_cvc}}") == [] and card.wants_cvc("{{card_cvc}}")
    assert card.wants_cvc("{{CVC}}") and not card.wants_cvc("{{card_number}}")
    real, label = card.substitute("{{card_number}}", c)
    assert real == VISA_D and label == "card number (•••• 1111)"
    real, label = card.substitute("{{card_exp_month}} / {{card_exp_year}}", c)
    assert real == "08 / 2029" and label == "card expiry month, card expiry year (•••• 1111)"
    assert card.substitute("{{card_expiry}}", c)[0] == "08/29"
    assert card.substitute("{{card_name}}", c)[0] == "Zain Makim"
    assert card.substitute("{{card_zip}}", c)[0] == "94110"


def test_profile_entries_are_placeholders_only():
    assert card.profile_entries() == {}
    card.save_card(VISA, "Zain Makim", "08/29", "94110")
    entries = card.profile_entries()
    blob = json.dumps(entries)
    assert "{{card_number}}" in blob and VISA_D not in blob and "1111" not in blob and "94110" not in blob


def test_mask_text():
    assert card.mask_text(f"value=\"{VISA}\"") == 'value="•••• 1111"'
    assert card.mask_text("4242-4242-4242-4242 and 4111111111111111") == "•••• 4242 and •••• 1111"
    assert card.mask_text("Order 123456789012 total") == "Order 123456789012 total"     # not a card (Luhn)
    assert card.mask_text("Call 415 555 0100") == "Call 415 555 0100"
    # a half-typed saved number is masked too
    assert VISA_D[:10] not in card.mask_text("value=\"4111111111\"", [VISA_D])
    assert card.mask_text("", [VISA_D]) == ""


# ---------------------------------------------------------------- the real adapter, with subprocess faked

def test_security_cli_keeps_the_secret_out_of_argv(monkeypatch):
    calls = []

    def fake_run(args, **kw):
        calls.append((list(args), kw.get("input")))
        if args[1] == "find-generic-password":
            return subprocess.CompletedProcess(args, 0, '{"v": 1}\n', "")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(card.subprocess, "run", fake_run)
    kc = card.SecurityCLI()
    kc.allow_in_tests = True
    kc.set("Jarvis test item", "default", '{"number": "4111111111111111"}')
    argv, stdin = calls[-1]
    assert argv == ["/usr/bin/security", "-i"]
    assert "4111111111111111" not in " ".join(argv) and "4111111111111111" not in stdin
    assert '{"number": "4111111111111111"}'.encode().hex() in stdin and '-s "Jarvis test item"' in stdin
    assert kc.get("Jarvis test item", "default") == '{"v": 1}'
    assert "-w" in calls[-1][0]


def test_security_cli_not_found_and_errors(monkeypatch):
    monkeypatch.setattr(card.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 44, "", ""))
    kc = card.SecurityCLI()
    kc.allow_in_tests = True
    assert kc.get("Jarvis test item", "default") is None and kc.delete("Jarvis test item", "default") is False
    monkeypatch.setattr(card.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 51, "", "x"))
    with pytest.raises(card.KeychainError):
        kc.get("Jarvis test item", "default")
    with pytest.raises(card.KeychainError):
        kc.set('bad"name', "default", "x")


def test_tests_can_never_reach_the_real_keychain(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("subprocess was called")
    monkeypatch.setattr(card.subprocess, "run", boom)
    with pytest.raises(card.KeychainError, match="never touch the real Keychain"):
        card.SecurityCLI().get(card.SERVICE, card.ACCOUNT)
    assert isinstance(card.keychain(), card.MemoryKeychain)       # the autouse fixture


def test_keychain_item_trusts_no_app(monkeypatch):
    from jarvis.fill import card as C
    seen = {}

    class R:
        returncode = 0
        stdout = ""
    cli = C.SecurityCLI()
    monkeypatch.setattr(cli, "_run", lambda args, **kw: (seen.update(args=args, input=kw.get("input")), R())[1])
    cli.set(C.SERVICE, C.ACCOUNT, "secret")
    assert ' -T "" ' in seen["input"] and "secret" not in seen["input"]   # hex-encoded on stdin


def test_showing_the_card_never_reads_the_keychain():
    from jarvis.fill import card as C
    C.save_card("4242 4242 4242 4242", "Zain Test", "08/29", "94103")

    class Boom:
        def get(self, *a):
            raise AssertionError("the Keychain must not be read just to show or check the card")
        set = delete = get
    saved = C.keychain()
    C.set_keychain(Boom())
    try:
        assert C.masked()["last4"] == "4242" and C.has_card()
        assert "{{card_number}}" in C.profile_entries()["card_number"]
    finally:
        C.set_keychain(saved)
    C.delete_card()
    assert C.masked() is None and not C.has_card()
