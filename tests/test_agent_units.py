"""Unit tests for the agent's pieces that don't need a browser: reply parsing, validation,
invented-data guard, the navigation guard, the expense pre-approval scope, desktop helpers."""
import json
from types import SimpleNamespace

import pytest

from sentient import config, store
from sentient.agent import netguard, prompt, runner, workflows
from sentient.agent.executor import descriptor, format_element, match_element
from sentient.agent.prompt import InvalidAction, parse_decision, validate


# ------------------------------------------------------------- parsing

@pytest.mark.parametrize("out,expect", [
    ({"thought": "t", "action": {"type": "click", "ref": 3}}, {"type": "click", "ref": 3}),
    ({"thought": "t", "action": {"type": "click", "ref": "[3]"}}, {"type": "click", "ref": 3}),
    ({"thought": "t", "action": "click", "ref": 3}, {"type": "click", "ref": 3}),
    ({"type": "type", "ref": 2, "value": "Ada"}, {"type": "type", "ref": 2, "text": "Ada"}),
    ({"action": {"fill": {"element": 4, "text": "x"}}}, {"type": "type", "ref": 4, "text": "x"}),
    ({"action": {"type": "select_option", "ref": 5, "value": "Portugal"}}, {"type": "select", "ref": 5, "option": "Portugal"}),
    ({"action": {"type": "uncheck", "ref": 7}}, {"type": "check", "ref": 7, "checked": False}),
    ({"action": {"type": "tick", "ref": 7, "checked": "true"}}, {"type": "check", "ref": 7, "checked": True}),
    ({"action": {"type": "navigate", "href": "https://x.test"}}, {"type": "goto", "url": "https://x.test"}),
    ({"thought": "all good", "action": {"type": "finish"}}, {"type": "done", "summary": "all good"}),
    ([{"action": {"type": "scroll"}}], {"type": "scroll", "direction": "down"}),
])
def test_parse_decision_normalises(out, expect):
    _, a = parse_decision(out)
    for k, v in expect.items():
        assert a[k] == v, (k, a)


@pytest.mark.parametrize("out", ["text", 3, {"thought": "no action"}, {"action": {"type": "teleport"}}])
def test_parse_decision_rejects(out):
    with pytest.raises(InvalidAction):
        parse_decision(out)


def test_desktop_vocabulary():
    _, a = parse_decision({"action": {"type": "launch", "name": "TextEdit"}}, kind="desktop")
    assert a == {"type": "open_app", "app": "TextEdit"}
    with pytest.raises(InvalidAction):
        parse_decision({"action": {"type": "goto", "url": "x"}}, kind="desktop")


def test_validate():
    els = {3: {"ref": 3, "role": "textbox", "name": "Email"}, 4: {"ref": 4, "role": "button", "name": "Go", "disabled": True}}
    assert "no element [9]" in validate({"type": "click", "ref": 9}, els)
    assert "needs \"ref\"" in validate({"type": "click"}, els)
    assert "disabled" in validate({"type": "click", "ref": 4}, els)
    assert validate({"type": "type", "ref": 3, "text": "a@b.c"}, els) is None
    assert "needs \"text\"" in validate({"type": "type", "ref": 3}, els)
    assert "needs \"url\"" in validate({"type": "goto"}, els)
    assert validate({"type": "press", "key": "Enter"}, els) is None
    assert "question" in validate({"type": "ask_user", "question": " "}, els)


def test_invented_data_guard():
    known = "Profile email ada@lovelace.dev phone +44 20 7946 0958. Book for 2026-10-28."
    assert prompt.invented_data("ada@lovelace.dev", known) is None
    assert "email" in prompt.invented_data("ada@gmail.com", known)
    assert prompt.invented_data("+44 (20) 7946-0958", known) is None
    assert "number" in prompt.invented_data("4111 1111 1111 1111", known)
    assert prompt.invented_data("20261028", known) is None
    assert prompt.invented_data("Ada Lovelace", known) is None


def test_build_message_has_everything():
    steps = [{"n": 1, "action": {"type": "ask_user", "question": "Phone?"}, "observation": "Waiting"},
             {"n": 2, "action": {"type": "user_answer", "text": "+1 555 0100"}, "observation": "+1 555 0100"},
             {"n": 3, "action": {"type": "extract", "note": "Total is $412"}, "observation": "Saved"}]
    msg = prompt.build_message("Book it", {"email": "a@b.c"}, ["Trip email: Lisbon"], steps, "URL: x\nELEMENTS (0):",
                               4, 40, extra="careful")
    for part in ("GOAL: Book it", "- email: a@b.c", "Trip email: Lisbon", "Q: Phone?", "A: +1 555 0100",
                 "Total is $412", "RECENT STEPS", "NOTE FROM SENTIENT: careful", "step 4 of at most 40"):
        assert part in msg
    assert "ask_user" in prompt.SYSTEM_WEB and "Never make them up" in prompt.SYSTEM_WEB


def test_format_and_match_elements():
    a = {"ref": 7, "tag": "button", "role": "button", "name": "Select", "type": "submit", "submit": True,
         "form": {"method": "get", "action": "http://h/guest", "submit_name": "Select"}}
    b = dict(a, ref=9)
    els = {7: a, 9: b}
    d = descriptor(b, els)
    assert d["nth"] == 1
    fresh = {21: dict(a, ref=21), 22: dict(a, ref=22)}
    assert match_element(d, fresh)["ref"] == 22
    line = format_element({"ref": 3, "role": "select", "name": "Country", "value": "Portugal", "options": ["A", "Portugal"]})
    assert line == '[3] select "Country" selected="Portugal" options=["A", "Portugal"]'
    assert "type=date (format YYYY-MM-DD)" in format_element({"ref": 1, "role": "textbox", "name": "In", "type": "date",
                                                               "value": ""})


# ------------------------------------------------------------- navigation guard

@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi", "chrome://settings",
                                 "view-source:https://x.test", "blob:https://x.test/1", "ftp://x.test/f"])
def test_netguard_blocks_non_http_schemes(url):
    assert netguard.url_problem(url) is not None


def test_netguard_always_blocks_the_dashboard():
    config.save_settings({"server": {"port": 8777}})
    for u in ("http://127.0.0.1:8777/", "http://localhost:8777/api/tasks/1/approve", "http://[::1]:8777/",
              "http://0.0.0.0:8777/", "http://127.0.0.2:8777/"):
        assert "dashboard" in netguard.url_problem(u, {"127.0.0.1", "localhost", "::1", "0.0.0.0", "127.0.0.2"}), u
    assert netguard.url_problem("http://127.0.0.1:8778/", {"127.0.0.1"}) is None
    assert netguard.is_dashboard("ws://localhost:8777/") is True


@pytest.mark.parametrize("url", ["http://10.0.0.1/", "http://192.168.1.1/admin", "http://169.254.169.254/latest/",
                                 "http://localhost:3000/", "http://127.0.0.1:5000/", "http://[fe80::1]/",
                                 "http://[::ffff:192.168.0.1]/", "http://100.64.0.1/"])
def test_netguard_blocks_local_network_unless_task_starts_there(url):
    assert netguard.url_problem(url) is not None
    host = netguard._host_of(url)[1]
    assert netguard.url_problem(url, {host}) is None


def test_netguard_allows_public_and_about_blank(monkeypatch):
    monkeypatch.setattr(netguard, "_resolve", lambda h: ["93.184.216.34"])
    assert netguard.url_problem("https://example.com/book") is None
    assert netguard.url_problem("about:blank") is None
    monkeypatch.setattr(netguard, "_resolve", lambda h: ["10.1.2.3"])   # a public name that resolves privately
    netguard._dns_cache.clear()
    assert netguard.url_problem("https://intranet.example.com/") is not None


def test_runner_passes_start_host_to_the_web_executor():
    tid = workflows.create_workflow_task("fill_form", {"url": "http://127.0.0.1:5555/signup"})
    ex = runner._make_executor(store.get_task(tid))
    assert ex.allowed_hosts == {"127.0.0.1"}


# ------------------------------------------------------------- expense pre-approval scope

def _ctx(page_url, submit_url="https://expenses.acme.test/new"):
    tid = store.create_task("expense_report", "r", {"submit_url": submit_url})
    store.add_task_step(tid, None, {"type": "user_decision", "approved": True, "of": "report"}, "ok")
    c = SimpleNamespace(task=store.get_task(tid), params={"submit_url": submit_url},
                        ex=SimpleNamespace(current_url=lambda: page_url))
    return c, store.get_task(tid)["steps"]


SUBMIT = {"ref": 5, "tag": "button", "role": "button", "name": "Submit report", "type": "submit", "submit": True,
          "form": {"method": "post", "action": "/expenses/submit", "submit_name": "Submit report"}}


def test_preapproval_only_for_the_submit_form_on_the_submit_host():
    c, steps = _ctx("https://Expenses.Acme.test./new")
    assert runner._preapproved(c, {"type": "click", "ref": 5}, SUBMIT, steps) is True
    assert runner._preapproved(c, {"type": "press", "key": "Enter", "ref": 5}, SUBMIT, steps) is True
    # another host (live page), even with the same path
    c2, s2 = _ctx("https://evil.test/new")
    assert runner._preapproved(c2, {"type": "click", "ref": 5}, SUBMIT, s2) is False
    # the form posts elsewhere (absolute or protocol-relative action)
    for action in ("https://evil.test/collect", "//evil.test/collect"):
        el = dict(SUBMIT, form=dict(SUBMIT["form"], action=action))
        assert runner._preapproved(c, {"type": "click", "ref": 5}, el, steps) is False
    # no form → falls through to the normal policy
    nf = {k: v for k, v in SUBMIT.items() if k != "form"}
    assert runner._preapproved(c, {"type": "click", "ref": 5}, nf, steps) is False
    assert runner._preapproved(c, {"type": "click", "ref": 5}, dict(SUBMIT, submit=False), steps) is False
    # other consequential labels
    assert runner._preapproved(c, {"type": "click", "ref": 5}, dict(SUBMIT, name="Pay now"), steps) is False
    assert runner._preapproved(c, {"type": "press", "key": "Tab", "ref": 5}, SUBMIT, steps) is False
    # single use
    store.add_task_step(c.task["id"], None, {"type": "click", "ref": 5, "preapproved": True}, "done")
    assert runner._preapproved(c, {"type": "click", "ref": 5}, SUBMIT, store.get_task(c.task["id"])["steps"]) is False


def test_no_preapproval_before_the_report_is_approved():
    tid = store.create_task("expense_report", "r", {"submit_url": "https://e.test/"})
    c = SimpleNamespace(task=store.get_task(tid), params={"submit_url": "https://e.test/"},
                        ex=SimpleNamespace(current_url=lambda: "https://e.test/"))
    assert runner._preapproved(c, {"type": "click", "ref": 5}, SUBMIT, []) is False


# ------------------------------------------------------------- desktop

def test_desktop_parse_key_shares_normalisation():
    from sentient.agent.desktop import KEYCODES, parse_key
    assert parse_key("cmd+shift+n") == (KEYCODES["n"], ["command", "shift"])
    assert parse_key("Return") == (KEYCODES["return"], [])
    assert parse_key(" ") == (KEYCODES["space"], [])
    assert parse_key("ctrl + ArrowUp") == (KEYCODES["up"], ["control"])
    with pytest.raises(Exception):
        parse_key("hyper+q")


def test_desktop_task_without_accessibility_fails_cleanly(fake_llm, monkeypatch):
    from sentient.agent import desktop
    monkeypatch.setattr(desktop, "ax_trusted", lambda: False)
    tid = workflows.create_workflow_task("desktop", {"app": "TextEdit", "goal": "write hello"})
    assert runner.run_task(tid) == "failed"
    t = store.get_task(tid)
    assert "Accessibility permission" in t["result"] and "Privacy_Accessibility" in t["result"]
    assert fake_llm.calls == [] or all(c["role"] != "agent" for c in fake_llm.calls[-1:])


def test_desktop_walk_with_fake_ax_tree(monkeypatch):
    """The AX walker numbers interactive elements and collects static text (fake AX objects)."""
    from sentient.agent import desktop

    class N:
        def __init__(self, role, kids=(), **attrs):
            self.attrs = {"AXRole": role, "AXChildren": list(kids), **attrs}

    tree = N("AXWindow", [N("AXStaticText", AXValue="New note"),
                          N("AXGroup", [N("AXTextArea", AXValue="", AXDescription="Body"),
                                        N("AXButton", AXTitle="Save", AXEnabled=True),
                                        N("AXCheckBox", AXTitle="Pin", AXValue=1)])],
             AXTitle="Notes")
    monkeypatch.setattr(desktop, "_attr", lambda el, name: el.attrs.get(name))
    monkeypatch.setattr(desktop, "_point_size", lambda el: (10, 20, 100, 30))
    ex = desktop.DesktopExecutor(app="Notes")
    ex.app_el = N("AXApplication", AXFocusedWindow=tree)
    ex.app_name = "Notes"
    monkeypatch.setattr(ex, "_ref_for", lambda el, _c=iter(range(1, 99)): next(_c))
    text, els = ex.observe()
    assert "WINDOW: Notes" in text and "New note" in text
    roles = [(e["role"], e["name"]) for e in els.values()]
    assert roles == [("textarea", "Body"), ("button", "Save"), ("checkbox", "Pin")]
    assert els[3]["checked"] is True
    assert '[2] button "Save"' in text


# ------------------------------------------------------------- desktop safety

class _FakeAX:
    """Records every AX call the desktop executor makes."""

    def __init__(self, set_ok=True):
        self.calls = []
        self.set_ok = set_ok

    def AXUIElementSetAttributeValue(self, el, attr, value):  # noqa: N802
        self.calls.append(("set", attr, value))
        return 0 if self.set_ok or attr == "AXFocused" else -25205


def _desktop(monkeypatch, set_ok=True, app="TextEdit"):
    from sentient.agent import desktop
    fake = _FakeAX(set_ok)
    monkeypatch.setattr(desktop, "_ax", lambda: fake)
    ex = desktop.DesktopExecutor(app=app)
    ex.pid = 4242
    ex._els = {1: object()}
    ex._elements = {1: {"ref": 1, "role": "textarea", "ax_role": "AXTextArea", "tag": "AXTextArea", "name": "Body"}}
    keys = []
    monkeypatch.setattr(ex, "_post_key", lambda code, mods, down_up=True: keys.append((code, tuple(mods))))
    return ex, fake, keys


@pytest.mark.parametrize("text", ["hello\nrm -rf ~", "line\r", "a\tb", "x\x1b[A", "bell\x07", "sep x"])
@pytest.mark.parametrize("set_ok", [True, False])
def test_desktop_type_rejects_control_characters(monkeypatch, text, set_ok):
    from sentient.agent.desktop import ActionError
    ex, fake, keys = _desktop(monkeypatch, set_ok)
    typed = []
    monkeypatch.setattr(ex, "_type_text", lambda t: typed.append(t))
    with pytest.raises(ActionError, match="control character"):
        ex.act({"type": "type", "ref": 1, "text": text}, ex._elements[1])
    assert not any(c[1] == "AXValue" for c in fake.calls) and keys == [] and typed == []


def test_desktop_type_plain_text_and_keystroke_fallback(monkeypatch):
    ex, fake, keys = _desktop(monkeypatch, set_ok=False)
    typed = []
    monkeypatch.setattr(ex, "_type_text", lambda t: typed.append(t))
    ex.act({"type": "type", "ref": 1, "text": "Groceries: milk"}, ex._elements[1])
    assert typed == ["Groceries: milk"]
    from sentient.agent import desktop
    with pytest.raises(desktop.ActionError):
        desktop.DesktopExecutor._type_text(ex, "x\ny")        # the keystroke path refuses controls itself


def test_desktop_enter_always_needs_approval():
    from sentient.agent.policy import needs_approval
    ax_ta = {"role": "textarea", "ax_role": "AXTextArea", "tag": "AXTextArea", "name": "Message"}
    ax_btn = {"role": "button", "ax_role": "AXButton", "tag": "AXButton", "name": "OK"}
    for key in ("Enter", "Return", "Shift+Enter", "Alt+Return", "cmd+enter", "NumpadEnter", "ctrl+shift+return"):
        assert needs_approval({"type": "press", "key": key}, ax_ta) is not None, key
        assert needs_approval({"type": "press", "key": key}, ax_btn) is not None, key
        assert needs_approval({"type": "press", "key": key}, None, executor="desktop") is not None, key
    web_ta = {"role": "textarea", "tag": "textarea", "name": "Message"}
    assert needs_approval({"type": "press", "key": "Enter"}, web_ta) is None        # web newline stays free
    assert needs_approval({"type": "press", "key": "Tab"}, ax_ta) is None


def test_desktop_open_app_restricted_to_declared_app(monkeypatch):
    from sentient.agent import desktop
    ex, _, _ = _desktop(monkeypatch, app="TextEdit")
    opened = []
    monkeypatch.setattr(ex, "_attach", lambda name, launch=False: opened.append(name) or f"Opened {name}.")
    for ok in ("TextEdit", "textedit", "TextEdit.app", "/System/Applications/TextEdit.app"):
        ex.act({"type": "open_app", "app": ok}, None)
    assert opened == ["TextEdit"] * 4
    for bad in ("Terminal", "Script Editor", "System Settings", "Text", ""):
        with pytest.raises(desktop.ActionError, match="may only use TextEdit|declared"):
            ex.act({"type": "open_app", "app": bad}, None)
    none, _, _ = _desktop(monkeypatch, app=None)
    with pytest.raises(desktop.ActionError, match="no declared app"):
        none.act({"type": "open_app", "app": "TextEdit"}, None)
    monkeypatch.setattr(desktop, "_bundle_name", lambda b: "textedit" if b.lower() == "com.apple.textedit" else None)
    assert desktop.same_app("com.apple.TextEdit", "TextEdit") and not desktop.same_app("com.apple.Terminal", "TextEdit")


def test_sensitive_apps_need_approval_for_the_first_action():
    from sentient.agent import desktop
    assert desktop.is_sensitive_app("Terminal") and desktop.is_sensitive_app("iTerm.app")
    assert desktop.is_sensitive_app("com.apple.ScriptEditor2") and not desktop.is_sensitive_app("TextEdit")
    tid = workflows.create_workflow_task("desktop", {"app": "Terminal", "goal": "show the date"})
    c = SimpleNamespace(params={"app": "Terminal"})
    assert "Terminal" in runner._sensitive_app_reason(c, [])
    steps = [{"action": {"type": "click", "ref": 1, "approved": True}}]
    assert runner._sensitive_app_reason(c, steps) is None
    assert runner._sensitive_app_reason(SimpleNamespace(params={"app": "TextEdit"}), []) is None
    assert tid


def test_validation_errors_list_candidates():
    els = {18: {"ref": 18, "role": "link", "name": "Home"}, 23: {"ref": 23, "role": "textbox", "name": "Destination"},
           24: {"ref": 24, "role": "textbox", "name": "Check-in", "type": "date"},
           26: {"ref": 26, "role": "select", "tag": "select", "name": "Guests"},
           27: {"ref": 27, "role": "button", "name": "Search"}}
    e = validate({"type": "type", "ref": 1, "text": "Lisbon"}, els)
    assert "no element [1]" in e and "Text fields on this page: [23] “Destination”, [24] “Check-in”" in e
    e = validate({"type": "type", "ref": 18, "text": "Lisbon"}, els)
    assert "is a link, not a text field" in e and "[23] “Destination”" in e
    assert "Dropdowns on this page: [26] “Guests”" in validate({"type": "select", "ref": 27, "option": "2"}, els)
    assert "Buttons and links on this page: [18] “Home”, [27] “Search”" in validate({"type": "click", "ref": 7}, els)
    assert "no checkboxes" in validate({"type": "check", "ref": 23}, els)
