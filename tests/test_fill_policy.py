"""Policy rules added for Fill with Jarvis: card placeholders need approval naming the site; passwords are refused."""
from __future__ import annotations

from jarvis.agent import policy


def test_card_placeholders_need_approval_naming_the_host():
    a = {"type": "type", "ref": 3, "text": "{{card_number}}", "card_last4": "4242", "card_host": "shop.example.com"}
    assert policy.needs_approval(a, {"name": "Card number"}, executor="screen") == \
        "Enter your card ending 4242 on shop.example.com?"
    a = {"type": "type", "text": "{{card_expiry}}", "card_last4": "4242", "app": "Safari"}
    assert policy.needs_approval(a, None, executor="screen") == "Enter your card ending 4242 on this page in Safari?"
    assert policy.needs_approval({"type": "type", "text": "{{card_name}}"}, None) == \
        "Enter your saved card on this page?"


def test_ordinary_typing_and_other_braces_stay_ungated():
    assert policy.needs_approval({"type": "type", "text": "zain@example.com"}, {"name": "Email"}) is None
    assert policy.needs_approval({"type": "type", "text": "{{name}}"}, None) is None
    assert policy.card_reason({"type": "click", "text": "{{card_number}}"}) is None


def test_submits_and_pays_are_still_gated():
    assert "matches “pay”" in policy.needs_approval({"type": "click", "ref": 9},
                                                    {"role": "button", "name": "Pay $42.00", "ax_role": "AXButton"},
                                                    executor="screen")
    assert policy.needs_approval({"type": "press", "key": "Return"}, {"role": "textbox", "ax_role": "AXTextField"},
                                 executor="screen")


def test_password_fields_are_refused():
    q = policy.typing_refusal({"type": "type", "text": "x"}, {"name": "Password", "ax_role": "AXTextField"})
    assert "doesn't type passwords" in q and "“Password”" in q
    assert policy.typing_refusal({"type": "type", "text": "x"}, {"name": "PIN", "secure": True})
    assert policy.typing_refusal({"type": "type", "text": "x"}, {"name": "Email", "ax_role": "AXTextField"}) is None
    assert policy.typing_refusal({"type": "click"}, {"name": "Password"}) is None
