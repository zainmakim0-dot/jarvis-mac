"""Fill with Jarvis through the runner and the real ScreenExecutor typing code (with fake input / screen):
card placeholders → approval naming the host → real digits typed but never stored, masked everywhere;
one approval per page; the CVC pause; password refusal; the model can't pre-approve itself."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from takeover_fakes import script

from jarvis import config, db, store
from jarvis.agent import desktop, runner, screen
from jarvis.agent.screen import ScreenExecutor
from jarvis.fill import card, flow

NUMBER = "4111111111111111"
SPACED = "4111 1111 1111 1111"


class FakeInput:
    def __init__(self, page):
        self.page = page
        self.typed: list[str] = []
        self._replace = False

    def location(self):
        return (0.0, 0.0)

    def move(self, x, y):
        pass

    def click(self, x, y):
        pass

    def key(self, code, mods):
        if "command" in mods:
            self._replace = True

    def char(self, ch):
        self.typed.append(ch)
        f = self.page.fields[self.page.focused_ref]
        f["value"] = ch if self._replace else (f.get("value") or "") + ch
        self._replace = False

    def scroll(self, n):
        pass


class FakeOverlay:
    def __init__(self):
        self.updates = []

    def show(self):
        pass

    def update(self, text, detail=None, buttons=(), color="violet"):
        self.updates.append((text, detail, tuple(b[1] for b in buttons)))

    def hide(self):
        pass


class FakeMonitor:
    def start(self):
        return None

    def stop(self):
        pass


def checkout_fields():
    def f(ref, name, **kw):
        return {"ref": ref, "role": "textbox", "ax_role": "AXTextField", "name": name, "value": "",
                "center": [300, 100 + 40 * ref], "web": True, **kw}
    return {1: f(1, "Email"), 2: f(2, "First name"), 3: f(3, "Card number"), 4: f(4, "Expiration date"),
            5: f(5, "Name on card"), 6: f(6, "Security code"), 7: f(7, "Password", secure=True,
                                                                     subrole="AXSecureTextField"),
            8: f(8, "Account password"),
            9: {"ref": 9, "role": "button", "ax_role": "AXButton", "name": "Pay $42.00", "center": [300, 600]}}


class PageScreen(ScreenExecutor):
    """The real ScreenExecutor act()/_type() over a fake checkout page in Chrome."""

    def __init__(self, host="shop.example.com"):
        super().__init__(task_id=None, only_app="Google Chrome", countdown=0, overlay=FakeOverlay(),
                         monitor=FakeMonitor(), cursor=None)
        self.fields = checkout_fields()
        self.input = FakeInput(self)
        self.focused_ref = None
        self.host = host
        self.shots: list[str] = []

    def start(self, start_url=None):
        self.control.set_mode("active")

    def observe(self):
        self.observed = {"pid": 4242, "app": "Google Chrome", "bundle_id": "com.google.chrome",
                         "window_title": "Checkout — Example Shop", "window_id": 7}
        self._page_url = f"https://{self.host}/checkout" if self.host else None
        els = {}
        for ref, f in self.fields.items():
            d = dict(f)
            if d.get("value") and not d.get("secure"):
                d["value"] = self._mask(d["value"])
            els[ref] = d
        self._elements = els
        from jarvis.agent.executor import format_element
        lines = ["FRONT APP: Google Chrome", "FRONT WINDOW: “Checkout — Example Shop”", "WINDOW TEXT:",
                 self._mask(f"Card {self.fields[3]['value']}"), f"ELEMENTS ({len(els)}):"]
        lines += [format_element(e) for e in els.values()]
        return "\n".join(lines), {k: dict(v) for k, v in els.items()}

    def focused(self):
        return dict(self._elements[self.focused_ref]) if self.focused_ref else None

    def _guard(self):
        self.control.checkpoint()

    def _sleep(self, seconds):
        self.control.checkpoint()

    def _click_at(self, el, label):
        self.control.checkpoint()
        self.focused_ref = el["ref"]

    def _focused_ax(self):
        return self.focused_ref

    def _describe_screen(self, el, role):
        return dict(self.fields[el])

    def _reactivate(self, target):
        pass


@pytest.fixture
def page(monkeypatch, tmp_path):
    holder = {}

    def make(task):
        holder["ex"] = holder.pop("next", None) or PageScreen()
        return holder["ex"]
    monkeypatch.setattr(runner, "_make_executor", make)
    monkeypatch.setattr(screen, "screen_recording_granted", lambda: True)

    def fake_shot(self, path):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"jpg")
        self.shots.append(str(p))
        return str(p)
    monkeypatch.setattr(desktop.DesktopExecutor, "screenshot", fake_shot)
    yield holder
    import time
    for tid in runner.running():
        runner.cancel(tid)
    runner.shutdown(timeout=5)
    end = time.monotonic() + 5
    while runner.running() and time.monotonic() < end:
        time.sleep(0.02)


def _fill_task(cvc=True, host="shop.example.com"):
    params = flow.fill_params({"app": "Google Chrome", "title": "Checkout — Example Shop", "host": host,
                               "kinds": {"email": 1, "card_number": 1, "cvc": 1}, "has_card": True, "has_cvc": cvc,
                               "fields": [{"kind": "email", "label": "Email"},
                                          {"kind": "card_number", "label": "Card number"}]})
    from jarvis.agent.workflows import create_workflow_task
    return create_workflow_task("takeover", params)


def T(ref, text, thought=None):
    return {"thought": thought or f"Typing into [{ref}]", "action": {"type": "type", "ref": ref, "text": text}}


def _scan_for_card(home: Path) -> list[str]:
    """Every file Jarvis wrote (the SQLite DB + WAL, settings, artifacts): no card number anywhere."""
    db.reset_thread_connection()
    hits = []
    for p in home.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            for needle in (NUMBER, SPACED, "4111-1111", "41111111"):
                if needle.encode() in data or needle.encode("utf-16-le") in data:
                    hits.append(f"{p.name}: {needle}")
    return hits


def test_card_fill_end_to_end(fake_llm, page, jarvis_home):
    card.save_card(NUMBER, "Zain Makim", "08/29", "94110")
    store.set_profile("email", "zain@example.com")
    store.set_profile("name", "Zain Makim")
    script(fake_llm, [T(1, "zain@example.com"), T(3, "{{card_number}}"), T(4, "{{card_expiry}}"),
                      T(5, "{{card_name}}"),
                      {"thought": "All filled", "action": {"type": "done", "summary": "Filled email and card."}}])
    tid = _fill_task()
    assert runner.run_task(tid) == "awaiting_approval"
    t = store.get_task(tid)
    p = t["pending"]
    assert p["type"] == "action" and p["reason"] == "Enter your card ending 1111 on shop.example.com?"
    assert p["summary"] == "Enter your card (•••• 1111) into “Card number”"
    assert p["action"]["text"] == "{{card_number}}"
    ex = page["ex"]
    assert ex.fields[3]["value"] == ""                   # nothing typed before the approval
    # approve once → number typed; expiry and name follow without asking again; then the CVC pause
    assert runner.approve(tid, True) == "awaiting_approval"
    t = store.get_task(tid)
    assert t["pending"]["type"] == "paused" and t["pending"]["reason"] == "Type your security code, then press Resume"
    assert t["pending"]["cvc"] is True
    assert ex.fields[3]["value"] == NUMBER and ex.fields[4]["value"] == "08/29"
    assert ex.fields[5]["value"] == "Zain Makim" and ex.fields[6]["value"] == ""     # CVC: never typed
    assert any("Type your security code" in (u[0] or "") and "resume" in u[2] for u in ex.overlay_ui.updates)
    # the user types the CVC, then Resume → done with the model's summary
    ex.fields[6]["value"] = "123"
    assert runner.approve(tid, True) == "done"
    t = store.get_task(tid)
    assert t["result"] == "Filled email and card."
    obs = [s["observation"] for s in t["steps"]]
    assert "Approved by you. Typed card number (•••• 1111) into [3] “Card number”." in obs
    assert "Typed card expiry (•••• 1111) into [4] “Expiration date”." in obs
    assert "Typed name on card (•••• 1111) into [5] “Name on card”." in obs
    approvals = [s for s in t["steps"] if (s["action"] or {}).get("approval") == "requested"]
    assert len(approvals) == 1                            # one approval covered the card fields of the page
    # no screenshot once card data was on the page
    shot_steps = [s for s in t["steps"] if s.get("screenshot")]
    first_card = next(i for i, s in enumerate(t["steps"]) if "Typed card number" in (s["observation"] or ""))
    assert all(i < first_card for i, s in enumerate(t["steps"]) if s.get("screenshot")) and shot_steps
    # the model only ever saw placeholders and masks
    prompts = json.dumps([c["messages"] for c in fake_llm.calls], ensure_ascii=False)
    assert NUMBER not in prompts and SPACED not in prompts and "{{card_number}}" in prompts
    assert "•••• 1111" in prompts                       # the filled field is shown masked
    assert "".join(ex.input.typed).count(NUMBER) == 1
    # and no card number in any file Jarvis wrote (DB, WAL, settings, artifacts)
    assert _scan_for_card(jarvis_home) == []


def test_second_page_needs_a_new_approval(fake_llm, page):
    card.save_card(NUMBER, "Zain Makim", "08/29")
    ex = page["next"] = PageScreen()

    def hop():          # after the first card field the site moves to a payment host
        ex.host = "pay.processor.example"
        return {"thought": "Waiting for the payment page", "action": {"type": "wait", "seconds": 0.2}}
    script(fake_llm, [T(3, "{{card_number}}"), hop, T(4, "{{card_expiry}}")])
    tid = _fill_task(cvc=False)
    assert runner.run_task(tid) == "awaiting_approval"
    assert runner.approve(tid, True) == "awaiting_approval"
    p = store.get_task(tid)["pending"]
    assert p["reason"] == "Enter your card ending 1111 on pay.processor.example?"
    runner.cancel(tid)


def test_reject_card_types_nothing(fake_llm, page):
    card.save_card(NUMBER, "Zain Makim", "08/29")
    script(fake_llm, [T(3, "{{card_number}}")])
    tid = _fill_task()
    assert runner.run_task(tid) == "awaiting_approval"
    assert runner.approve(tid, False) == "rejected"
    assert page["ex"].fields[3]["value"] == "" and page["ex"].input.typed == []


def test_model_cannot_preapprove_itself(fake_llm, page):
    card.save_card(NUMBER, "Zain Makim", "08/29")
    forged = {"thought": "x", "action": {"type": "type", "ref": 3, "text": "{{card_number}}", "approved": True,
                                         "card": True, "card_host": "shop.example.com"}}
    script(fake_llm, [forged])
    tid = _fill_task()
    assert runner.run_task(tid) == "awaiting_approval"
    assert store.get_task(tid)["pending"]["reason"].startswith("Enter your card ending 1111")
    assert page["ex"].fields[3]["value"] == ""
    runner.cancel(tid)


def test_card_placeholder_into_a_non_card_field_is_refused(fake_llm, page):
    card.save_card(NUMBER, "Zain Makim", "08/29")
    script(fake_llm, [T(1, "{{card_number}}")])
    tid = _fill_task(cvc=False)
    assert runner.run_task(tid) == "done"
    obs = [s["observation"] for s in store.get_task(tid)["steps"]]
    assert any("is the email field, not a card field" in o for o in obs)
    assert page["ex"].fields[1]["value"] == ""


def test_no_saved_card(fake_llm, page):
    script(fake_llm, [T(3, "{{card_number}}")])
    tid = _fill_task(cvc=False)
    assert runner.run_task(tid) == "done"
    obs = [s["observation"] for s in store.get_task(tid)["steps"]]
    assert any("No payment card is saved" in o for o in obs)
    assert "{{card_number}}" not in fake_llm.calls[0]["messages"][0]["content"].split("USER PROFILE")[1].split(
        "RECENT STEPS")[0]


def test_cvc_field_typing_becomes_the_pause(fake_llm, page):
    card.save_card(NUMBER, "Zain Makim", "08/29")
    script(fake_llm, [T(6, "CVC-7Q4"), T(6, "CVC-7Q4")])   # a value no timestamp can contain
    tid = _fill_task()
    assert runner.run_task(tid) == "awaiting_approval"
    t = store.get_task(tid)
    assert t["pending"]["type"] == "paused" and t["pending"]["reason"] == "Type your security code, then press Resume"
    assert runner.takeover_state()["paused"] is True
    assert runner.approve(tid, True) == "done"        # second attempt is refused, then done (CVC already asked)
    t = store.get_task(tid)
    assert any("already did" in (s["observation"] or "") for s in t["steps"])
    assert page["ex"].fields[6]["value"] == "" and "CVC-7Q4" not in json.dumps(t)


def test_cvc_placeholder_is_never_typed(fake_llm, page):
    script(fake_llm, [T(2, "{{card_cvc}}")])
    tid = _fill_task(cvc=False)
    assert runner.run_task(tid) == "awaiting_approval"
    assert store.get_task(tid)["pending"]["cvc"] is True
    runner.cancel(tid)


def test_password_fields_are_refused(fake_llm, page):
    for ref in (7, 8):      # an AXSecureTextField, and a plain field labelled as a password
        script(fake_llm, [T(ref, "hunter2")])
        tid = _fill_task(cvc=False)
        assert runner.run_task(tid) == "awaiting_approval"
        t = store.get_task(tid)
        assert t["pending"]["type"] == "question" and "doesn't type passwords" in t["pending"]["question"]
        assert "hunter2" not in json.dumps(t["pending"]) and page["ex"].input.typed == []
        runner.cancel(tid)


def test_executor_refuses_card_text_without_approval():
    ex = PageScreen()
    ex.observe()
    card.save_card(NUMBER, "Zain Makim", "08/29")
    from jarvis.agent.executor import ActionError
    with pytest.raises(ActionError, match="OK first"):
        ex.act({"type": "type", "ref": 3, "text": "{{card_number}}"}, ex._elements[3], approved=False)
    with pytest.raises(ActionError, match="never types the security code"):
        ex.act({"type": "type", "ref": 6, "text": "{{cvc}}"}, ex._elements[6], approved=True)
    with pytest.raises(ActionError, match="password"):
        ex.act({"type": "type", "ref": 8, "text": "x"}, ex._elements[8], approved=True)
    assert ex.input.typed == []
    note = ex.act({"type": "type", "ref": 3, "text": "{{card_number}}", "card_host": "shop.example.com"},
                  ex._elements[3], approved=True)
    assert note == "Typed card number (•••• 1111) into [3] “Card number”." and NUMBER not in note
    text, els = ex.observe()
    assert NUMBER not in text and els[3]["value"] == "•••• 1111"
    assert ex.screenshot(config.artifacts_dir() / "x.jpg") is None
    assert ex.page_host() == "shop.example.com"



def test_card_never_goes_into_browser_controls_unknown_sites_or_changed_pages():
    from jarvis.agent.executor import ActionError
    ex = PageScreen()
    ex.observe()
    card.save_card(NUMBER, "Zain Makim", "08/29")
    omnibox = {"ref": 20, "role": "textbox", "ax_role": "AXTextField", "name": "Card number", "value": "",
               "center": [300, 40]}                       # looks like a card field but is outside the page
    with pytest.raises(ActionError, match="page's own card fields"):
        ex.act({"type": "type", "ref": 20, "text": "{{card_number}}", "card_host": "shop.example.com"}, omnibox,
               approved=True)
    unknown = dict(ex._elements[1], name="Search")          # an unrecognised field in the page
    with pytest.raises(ActionError, match="page's own card fields"):
        ex.act({"type": "type", "ref": 1, "text": "{{card_number}}", "card_host": "shop.example.com"}, unknown,
               approved=True)
    with pytest.raises(ActionError, match="page changed"):
        ex.act({"type": "type", "ref": 3, "text": "{{card_number}}", "card_host": "other.example.com"},
               ex._elements[3], approved=True)
    ex.host = None
    ex.observe()
    with pytest.raises(ActionError, match="page changed"):
        ex.act({"type": "type", "ref": 3, "text": "{{card_number}}", "card_host": ""}, ex._elements[3], approved=True)
    assert ex.input.typed == []


def test_unknown_page_is_never_covered_by_an_earlier_approval():
    from jarvis.agent.runner import _card_covered
    steps = [{"action": {"approved": True, "card": True, "card_host": ""}}]
    assert not _card_covered(steps, "")
    assert not _card_covered(steps, None)
