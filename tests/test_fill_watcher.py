"""The form watcher on fake accessibility trees: detection, bounds, Chromium exposure, button visibility rules."""
from __future__ import annotations

import pytest

from jarvis import config
from jarvis.fill import watcher
from jarvis.fill.watcher import FormWatcher, button_origin, scan_window


class FakeAX:
    """Elements are dicts of AX attributes; AXChildren holds child dicts."""

    def __init__(self, front, app):
        self.front = front
        self.app = app
        self.sets: list[tuple[str, object]] = []
        self.reads: list[str] = []

    def frontmost(self):
        return dict(self.front) if self.front else {}

    def app_element(self, pid):
        return self.app

    def attr(self, el, name):
        self.reads.append(name)
        return el.get(name) if isinstance(el, dict) else None

    def set_attr(self, el, name, value):
        self.sets.append((name, value))
        return True


def field(label=None, value="", role="AXTextField", subrole=None, placeholder=None, pos=(100, 300), size=(300, 30),
          **extra):
    d = {"AXRole": role, "AXTitle": label, "AXValue": value, "AXPosition": pos, "AXSize": size,
         "AXPlaceholderValue": placeholder, "AXEnabled": True}
    if subrole:
        d["AXSubrole"] = subrole
    d.update(extra)
    return d


def page(fields, url="https://shop.example.com/checkout?step=2", title="Checkout — Example Shop", extra_nodes=()):
    web = {"AXRole": "AXWebArea", "AXURL": url,
           "AXChildren": [{"AXRole": "AXGroup", "AXChildren": [
               {"AXRole": "AXStaticText", "AXValue": "Contact"}, *fields]}, *extra_nodes]}
    toolbar = {"AXRole": "AXToolbar", "AXChildren": [field("Address and search bar", "shop.example.com")]}
    win = {"AXRole": "AXWindow", "AXTitle": title, "AXPosition": (50, 40), "AXSize": (1200, 800),
           "AXChildren": [toolbar, {"AXRole": "AXGroup", "AXChildren": [web]}]}
    return {"AXRole": "AXApplication", "AXFocusedWindow": win}


CHECKOUT = [field("Email"), field("First name"), field("Last name"), field("Address"), field("City"),
            field("ZIP code"), field("Card number"), field(None, placeholder="MM / YY"), field("CVC"),
            field("Password", subrole="AXSecureTextField"), field("Search", subrole="AXSearchField")]
CHROME = {"pid": 777, "name": "Google Chrome", "bundle_id": "com.google.Chrome"}


class FakeButton:
    def __init__(self):
        self.shown: list[dict] = []
        self.hidden = 0

    def show(self, st):
        self.shown.append(st)

    def hide(self):
        self.hidden += 1

    hide_now = hide

    def flash_error(self, text):
        self.error = text


@pytest.fixture
def no_takeover(monkeypatch):
    from jarvis.agent import runner
    monkeypatch.setattr(runner, "active_takeover", lambda: None)


def make(front=CHROME, fields=CHECKOUT, **kw):
    ax = FakeAX(front, page(fields, **kw))
    btn = FakeButton()
    return FormWatcher(button=btn, ax=ax), ax, btn


def test_scan_finds_web_fields_only():
    ax = FakeAX(CHROME, page(CHECKOUT))
    out = scan_window(ax, ax.app["AXFocusedWindow"])
    kinds = [f["kind"] for f in out["fields"]]
    assert kinds == ["email", "first_name", "last_name", "address_line1", "city", "zip", "card_number",
                     "card_expiry", "cvc", "password"]        # not the address bar, not the search field
    assert out["url"].startswith("https://shop.example.com") and out["web"]
    assert all(set(f) == {"kind", "label", "empty", "visible", "frame", "secure"} for f in out["fields"])
    assert out["fields"][-1]["secure"] is True


def test_scan_is_bounded():
    many = [{"AXRole": "AXGroup", "AXChildren": [{"AXRole": "AXStaticText", "AXValue": "x"}] * 5}] * 2000
    ax = FakeAX(CHROME, page([field("Email"), field("Name")], extra_nodes=many))
    out = scan_window(ax, ax.app["AXFocusedWindow"], max_nodes=300)
    assert out["truncated"] and len(ax.reads) < 300 * 8


def test_detects_the_checkout_form(no_takeover):
    w, ax, btn = make()
    st = w.tick()
    assert st["app"] == "Google Chrome" and st["host"] == "shop.example.com" and st["count"] == 9
    assert st["has_card"] and st["has_cvc"] and st["title"] == "Checkout — Example Shop"
    assert btn.shown and btn.shown[-1]["count"] == 9
    assert ("AXManualAccessibility", True) in ax.sets          # Chromium: expose the web content
    s = watcher.status()
    assert s == {"enabled": True, "button": True, "form_detected": True, "app": "Google Chrome",
                 "fields": {"count": 9, "kinds": {"email": 1, "first_name": 1, "last_name": 1, "address_line1": 1,
                                                  "city": 1, "zip": 1, "card_number": 1, "card_expiry": 1, "cvc": 1}},
                 "card": True, "cvc": True, "dismissed": False}
    assert "Checkout" not in str(s) and "shop.example.com" not in str(s)      # counts and kinds only


def test_values_are_only_tested_for_emptiness(no_takeover):
    fields = [field("Email", "me@private.example"), field("First name"), field("Last name")]
    w, ax, btn = make(fields=fields)
    st = w.tick()
    assert st["count"] == 2 and "private" not in repr(st) and "private" not in repr(w._fields)


def test_safari_needs_no_chromium_switch(no_takeover):
    w, ax, btn = make(front={"pid": 5, "name": "Safari", "bundle_id": "com.apple.Safari"})
    assert w.tick()["app"] == "Safari" and ax.sets == []


def test_not_a_browser_or_no_form(no_takeover):
    w, ax, btn = make(front={"pid": 9, "name": "Notes", "bundle_id": "com.apple.Notes"})
    assert w.tick() is None and not btn.shown and watcher.current() is None
    w, ax, btn = make(fields=[field("Email"), field("Password", subrole="AXSecureTextField")])     # a login form
    assert w.tick() is None and not btn.shown


def test_form_disappears_hides_the_button(no_takeover):
    w, ax, btn = make()
    assert w.tick()
    ax.app = page([])
    w._key = None
    assert w.tick() is None and btn.hidden >= 1 and watcher.current() is None


def test_fields_filled_meanwhile_quick_recheck(no_takeover):
    fields = [field("Email"), field("First name"), field("Last name")]
    w, ax, btn = make(fields=fields)
    assert w.tick()["count"] == 3
    fields[0]["AXValue"] = "typed"
    fields[1]["AXValue"] = "typed"
    assert w.tick() is None          # same page: only the known fields are re-read; 1 empty left → no form


def test_disabled_settings_and_takeover(no_takeover, monkeypatch):
    w, ax, btn = make()
    config.save_settings({"fill": {"button": False}})
    st = w.tick()
    assert st and not btn.shown                        # still detected (menu bar "Fill this form"), no button
    config.save_settings({"fill": {"enabled": False, "button": True}})
    assert w.tick() is None and watcher.current() is None
    config.save_settings({"fill": {"enabled": True}})
    from jarvis.agent import runner
    monkeypatch.setattr(runner, "active_takeover", lambda: 12)
    assert w.tick() is None and not btn.shown           # never while Jarvis is in control


def test_dismiss_for_this_page(no_takeover):
    w, ax, btn = make()
    st = w.tick()
    w.clicked_dismiss(st)
    btn.shown.clear()
    assert w.tick() and not btn.shown and watcher.status()["dismissed"] is True
    ax.app = page(CHECKOUT, url="https://other.example.org/pay", title="Pay — Other")      # another page
    w._key = None
    assert w.tick() and btn.shown


def test_last_for_app_remembers_the_form(no_takeover):
    w, ax, btn = make()
    w.tick()
    ax.front = {"pid": 1, "name": "Jarvis", "bundle_id": "local.jarvis"}
    assert w.tick() is None and watcher.current() is None
    assert watcher.last_for("Google Chrome")["count"] == 9
    assert watcher.last_for("com.google.chrome")["count"] == 9 and watcher.last_for("Safari") is None


def test_button_origin_top_right_of_page():
    # window at x=50, y=40 (top-left), 1200×800 on a 1000-pt-tall primary screen
    x, y = button_origin((50, 40, 1200, 800), (260, 50), 1000)
    assert x == 50 + 1200 - 260 - 22
    assert y == 1000 - (40 + 128 + 12) - 50               # just under the browser toolbar, away from Pay
    x, y = button_origin((0, 0, 100, 60), (260, 50), 1000)    # tiny window: stays inside the margin
    assert x == 22


def test_browser_names():
    assert watcher.is_browser("com.google.Chrome") and watcher.is_browser("company.thebrowser.Browser")
    assert watcher.is_browser("com.kagi.kagimacOS") and not watcher.is_browser("com.apple.Notes")
    assert watcher.is_browser_name("Google Chrome") and watcher.is_browser_name("Arc")
    assert watcher.is_browser_name("Safari") and not watcher.is_browser_name("Notes")
    assert watcher.host_of("https://Shop.Example.com./x") == "shop.example.com" and watcher.host_of(None) == ""
