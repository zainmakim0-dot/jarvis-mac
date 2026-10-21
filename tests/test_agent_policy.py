"""Approval policy: what pauses for the user, and regression tests for known bypasses."""
import pytest

from sentient.agent import policy
from sentient.agent.policy import needs_approval

PAY_BUTTON = {"role": "button", "tag": "button", "name": "Pay now", "type": "button"}
SUBMIT_INPUT = {"role": "button", "tag": "input", "type": "submit", "value": "Place order", "submit": True,
                "form": {"method": "post", "action": "http://shop.test/cart", "submit_name": "Place order"}}
NEXT_SUBMIT = {"role": "button", "tag": "button", "name": "Continue", "type": "submit", "submit": True,
               "form": {"method": "post", "action": "http://hotel.test/guest", "submit_name": "Continue"}}


def link(name, href):
    return {"role": "link", "tag": "a", "name": name, "href": href}


# ------------------------------------------------------------- basics

def test_non_consequential_actions_never_gated():
    for kind in ("type", "select", "check", "scroll", "wait", "extract", "ask_user", "done", "fail"):
        assert needs_approval({"type": kind}, PAY_BUTTON) is None


def test_keyword_button_gated_and_safe_submit_not():
    assert "pay" in needs_approval({"type": "click", "ref": 1}, PAY_BUTTON)
    assert needs_approval({"type": "click", "ref": 1}, SUBMIT_INPUT)
    assert needs_approval({"type": "click", "ref": 1}, NEXT_SUBMIT) is None


def test_post_form_submit_gated_even_without_keyword():
    el = dict(NEXT_SUBMIT, name="Create account", form={"method": "post", "action": "http://x.test/signup",
                                                        "submit_name": "Create account"})
    assert "submits a form" in needs_approval({"type": "click"}, el)


def test_goto_checkout_gated():
    assert needs_approval({"type": "goto", "url": "https://shop.test/checkout"}, None)
    assert needs_approval({"type": "goto", "url": "https://shop.test/products"}, None) is None


# ------------------------------------------------------------- bypass 1: keyboard activation

@pytest.mark.parametrize("key", ["Space", " ", "space", "Spacebar", "Enter", "Return", "NumpadEnter"])
def test_activation_keys_on_focused_button_judged_like_click(key):
    assert needs_approval({"type": "press", "key": key}, PAY_BUTTON) == needs_approval({"type": "click"}, PAY_BUTTON)
    assert needs_approval({"type": "press", "key": key}, PAY_BUTTON) is not None
    assert needs_approval({"type": "press", "key": key}, SUBMIT_INPUT) is not None


@pytest.mark.parametrize("el", [
    {"tag": "button", "name": "Confirm booking — $412"},
    {"tag": "input", "type": "image", "name": "Buy"},
    {"tag": "input", "type": "button", "value": "Send"},
    {"role": "button", "name": "Delete account"},
])
def test_space_on_any_button_like_element(el):
    assert needs_approval({"type": "press", "key": "Space"}, el) is not None


def test_activation_keys_on_links_judged_like_click():
    buy = link("Buy now", "https://shop.test/p/12")
    for key in ("Enter", "Space"):
        assert needs_approval({"type": "press", "key": key}, buy) is not None
    nxt = link("Next", "https://shop.test/p/13")
    assert needs_approval({"type": "press", "key": "Enter"}, nxt) is None


def test_space_and_enter_in_text_fields():
    field = {"role": "textbox", "tag": "input", "type": "text", "name": "Search",
             "form": {"method": "get", "action": "https://x.test/search", "submit_name": "Search"}}
    assert needs_approval({"type": "press", "key": "Space"}, field) is None
    assert needs_approval({"type": "press", "key": "Enter"}, field) is None
    post_field = dict(field, form={"method": "post", "action": "https://x.test/pay", "submit_name": "Pay"})
    assert needs_approval({"type": "press", "key": "Enter"}, post_field) is not None
    assert needs_approval({"type": "press", "key": "Enter"}, {"tag": "textarea", "name": "Notes"}) is None


def test_safe_button_space_not_gated():
    assert needs_approval({"type": "press", "key": "Space"}, NEXT_SUBMIT) is None


# ------------------------------------------------------------- bypass 2: links

@pytest.mark.parametrize("name", ["Buy now", "Confirm booking", "Cancel subscription", "Pay $20", "Delete"])
def test_keyword_labelled_links_gated_even_with_innocent_href(name):
    for href in ("https://site.test/app?step=3", "/app?step=3", "https://site.test/next"):
        assert needs_approval({"type": "click"}, link(name, href)) is not None, (name, href)


@pytest.mark.parametrize("href", [
    "https://shop.test/buy", "https://hotel.test/book?room=2", "/subscription/cancel",
    "https://site.test/account/subscriptions/cancel", "https://site.test/form?action=submit",
    "https://site.test/order/place", "https://shop.test/checkout/step2",
])
def test_keyword_urls_gated(href):
    assert needs_approval({"type": "click"}, link("Continue", href)) is not None
    assert needs_approval({"type": "goto", "url": href}, None) is not None


@pytest.mark.parametrize("name,href", [
    ("Next", "https://site.test/app?step=3"), ("View details", "https://hotel.test/rooms/7"),
    ("Sign up", "https://site.test/sign-up"), ("Sign in", "https://site.test/sign-in"),
    ("Account", "https://site.test/account"), ("Cancel plan", "https://site.test/account/cancel"),
    ("Booking.com", "https://book.example.com/"), ("No thanks, continue", "/account/cancel/final"),
])
def test_navigational_links_not_gated(name, href):
    assert needs_approval({"type": "click"}, link(name, href)) is None


def test_url_reason_ignores_host():
    assert policy.url_reason("https://buy.example.com/") is None
    assert policy.url_reason("https://example.com/buy") is not None


# ------------------------------------------------------------- key normalisation (shared with the executor)

@pytest.mark.parametrize("raw,norm", [
    (" ", "Space"), ("Spacebar", "Space"), ("space", "Space"), ("return", "Enter"), ("ENTER", "Enter"),
    ("Shift+Enter", "Shift+Enter"), ("cmd + return", "Meta+Enter"), ("ctrl+space", "Control+Space"),
    ("numpadenter", "NumpadEnter"), ("a", "a"), ("Shift++", "Shift++"), ("f5", "F5"), ("", ""),
])
def test_normalize_key(raw, norm):
    assert policy.normalize_key(raw) == norm


def test_web_executor_uses_the_policy_normaliser():
    from sentient.agent import web
    assert web.normalize_key is policy.normalize_key


@pytest.mark.parametrize("key", ["Shift+Enter", "Control+Space", "Alt+Enter", "Meta+Space", " ", "Spacebar",
                                 "shift + return", "Control+NumpadEnter"])
def test_modified_activation_keys_on_buttons_judged_like_click(key):
    assert needs_approval({"type": "press", "key": key}, PAY_BUTTON) is not None
    assert needs_approval({"type": "press", "key": key}, link("Buy now", "https://shop.test/p/1")) is not None
    assert needs_approval({"type": "press", "key": key}, NEXT_SUBMIT) is None   # still judged like the click


@pytest.mark.parametrize("key", ["", "Unidentified", "Hyper+Enter", "Activate", "Foo+Bar", None])
def test_unknown_or_empty_keys_on_buttons_need_approval(key):
    assert needs_approval({"type": "press", "key": key}, PAY_BUTTON) is not None


def test_ordinary_keys_on_buttons_and_fields():
    assert needs_approval({"type": "press", "key": "Tab"}, PAY_BUTTON) is None
    assert needs_approval({"type": "press", "key": "Escape"}, PAY_BUTTON) is None
    field = {"role": "textbox", "tag": "input", "type": "text", "name": "Card",
             "form": {"method": "post", "action": "https://x.test/pay", "submit_name": "Pay"}}
    assert needs_approval({"type": "press", "key": "Control+Space"}, field) is None   # types / IME, no submit
    for key in ("Enter", "Shift+Enter", "Alt+Enter", "Control+Enter", "NumpadEnter"):
        assert needs_approval({"type": "press", "key": key}, field) is not None, key
    ta = {"tag": "textarea", "role": "textarea", "name": "Message",
          "form": {"method": "post", "action": "https://x.test/msg", "submit_name": "Send"}}
    assert needs_approval({"type": "press", "key": "Enter"}, ta) is None
    assert needs_approval({"type": "press", "key": "Shift+Enter"}, ta) is None
    assert needs_approval({"type": "press", "key": "Control+Enter"}, ta) is not None
    assert needs_approval({"type": "press", "key": "cmd+enter"}, ta) is not None
    assert needs_approval({"type": "press", "key": "cmd+s"}, None) is not None
