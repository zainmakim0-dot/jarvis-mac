"""Take Over: approval policy additions, the workflow kind and the screen action vocabulary."""
from __future__ import annotations

import pytest

from jarvis.agent import policy, prompt, workflows
from jarvis.agent.policy import app_reason, needs_approval


def _btn(name, **kw):
    return {"role": "button", "ax_role": "AXButton", "name": name, **kw}


@pytest.mark.parametrize("key", ["Return", "enter", "cmd+return", "shift+Enter", "cmd+q", "Cmd+W", "cmd+shift+w",
                                 "cmd+backspace", "cmd+delete", "cmd+alt+escape", "cmd+s", "cmd+d"])
def test_screen_shortcuts_that_send_quit_close_or_trash(key):
    assert needs_approval({"type": "press", "key": key}, None, executor="screen"), key


@pytest.mark.parametrize("key", ["cmd+c", "cmd+v", "cmd+n", "cmd+t", "Tab", "Escape", "Down", "1", "cmd+a", "space"])
def test_ordinary_shortcuts_are_fine(key):
    assert needs_approval({"type": "press", "key": key}, None, executor="screen") is None, key


@pytest.mark.parametrize("label", ["Don’t Save", "Don't Save", "Quit Calculator", "Move to Trash", "Erase",
                                   "Close Window", "Allow", "Delete", "Send", "Buy now", "Empty Trash", "Log Out…"])
def test_mac_buttons_that_discard_quit_or_grant(label):
    assert needs_approval({"type": "click", "ref": 1}, _btn(label), executor="screen"), label


@pytest.mark.parametrize("label", ["7", "Multiply", "Equals", "All Clear", "New Document", "Bold", "Next"])
def test_plain_buttons_are_fine(label):
    assert needs_approval({"type": "click", "ref": 1}, _btn(label), executor="screen") is None, label


def test_window_close_button_needs_approval():
    el = _btn("close button", subrole="AXCloseButton")
    assert "unsaved" in needs_approval({"type": "click", "ref": 1}, el, executor="screen")
    assert needs_approval({"type": "click", "ref": 1}, _btn("minimise", subrole="AXMinimizeButton"),
                          executor="screen") is None


def test_switching_and_opening_apps_never_needs_approval():
    for t in ("switch_app", "open_app", "wait", "scroll", "type"):
        assert needs_approval({"type": t, "app": "Terminal"}, None, executor="screen") is None


def test_app_reasons():
    assert app_reason("Jarvis", "local.jarvis")["every"]
    assert app_reason("1Password", "com.1password.1password")["every"]
    assert app_reason("Keychain Access", "com.apple.keychainaccess")["every"]
    assert app_reason("Passwords", "com.apple.Passwords")["every"]
    assert app_reason("System Settings", "com.apple.systempreferences", "Privacy & Security")["every"]
    general = app_reason("System Settings", "com.apple.systempreferences", "General")
    assert general and not general["every"]
    term = app_reason("Terminal", "com.apple.Terminal", "zsh")
    assert term and term["every"] and "every action" in term["reason"]   # terminals: ask every time
    assert app_reason("Calculator", "com.apple.calculator", "Calculator") is None
    assert app_reason(None) is None


def test_web_policy_unchanged_by_mac_rules():
    # "Close" / "Remove" on a web page stay as before (only approval_keywords apply there)
    assert needs_approval({"type": "click", "ref": 1}, {"role": "button", "tag": "button", "name": "Close"}) is None
    assert policy.mac_keyword_hit("Remove item") == "remove" and policy.mac_keyword_hit("Removed") is None


def test_takeover_workflow():
    w = workflows.WORKFLOWS["takeover"]
    assert w["params"] == ["goal"] and w["executor"] == "screen"
    assert workflows.title_for("takeover", {"goal": "In Calculator, compute 12 × 7"}) == \
        "Take over: In Calculator, compute 12 × 7"
    goal = workflows.goal_for("takeover", {"goal": "Open Notes"})
    assert goal.startswith("Open Notes") and "real Mac" in goal and "announce each step" in goal
    assert "approval" in goal
    with pytest.raises(ValueError):
        workflows.create_workflow_task("takeover", {"goal": "   "})
    with pytest.raises(ValueError):
        workflows.create_workflow_task("takeover", {"goal": "x" * 1200})


def test_screen_vocabulary():
    _, a = prompt.parse_decision({"action": {"type": "switch_to", "app": "Safari"}}, kind="screen")
    assert a == {"type": "switch_app", "app": "Safari"}
    _, a = prompt.parse_decision({"action": {"type": "open_app", "name": "Notes"}}, kind="screen")
    assert a["app"] == "Notes"
    for bad in ("goto", "select", "check"):
        with pytest.raises(prompt.InvalidAction):
            prompt.parse_decision({"action": {"type": bad, "ref": 1, "url": "x", "option": "y"}}, kind="screen")
    els = {1: {"ref": 1, "role": "textbox", "name": "Search"}}
    assert prompt.validate({"type": "type", "text": "hi"}, els, "screen") is None      # types at the text cursor
    assert prompt.validate({"type": "type", "text": "hi"}, els, "desktop")             # desktop still needs a ref
    assert "needs \"app\"" in prompt.validate({"type": "switch_app", "app": ""}, els, "screen")
    assert prompt.describe_action({"type": "switch_app", "app": "Safari"}) == "switch_app Safari"
    assert "Take Over" in prompt.system_prompt("screen")


# ---- security review: code-capable apps and Return in disguise

from jarvis.agent import policy as _policy


def test_every_action_needs_approval_in_code_capable_apps():
    for app, bid in (("iTerm2", "com.googlecode.iterm2"), ("Visual Studio Code", "com.microsoft.VSCode"),
                     ("Cursor", ""), ("Xcode", "com.apple.dt.Xcode"), ("Ghostty", ""), ("Terminal", "")):
        r = _policy.app_reason(app, bid)
        assert r and r["every"] is True, app


def test_ordinary_apps_are_not_flagged():
    assert _policy.app_reason("Calculator", "com.apple.calculator") is None


def test_control_newline_chords_count_as_return_in_mac_apps():
    el = {"role": "textbox", "ax_role": "AXTextArea"}
    for key in ("Control+m", "Control+j", "Control+o", "ctrl+M"):
        assert _policy.needs_approval({"type": "press", "key": key}, el, executor="screen"), key
    assert _policy.needs_approval({"type": "press", "key": "Control+a"}, el, executor="screen") is None


def test_code_app_families_match():
    for app, bid in (("IntelliJ IDEA CE", "com.jetbrains.intellij.ce"), ("PyCharm Professional Edition", ""),
                     ("Visual Studio Code - Insiders", "com.microsoft.VSCodeInsiders"), ("", "com.jetbrains.goland"),
                     ("Sublime Text", "com.sublimetext.4"), ("Zed Preview", "dev.zed.Zed-Preview")):
        r = _policy.app_reason(app, bid)
        assert r and r["every"] is True, (app, bid)
    assert _policy.app_reason("Notes", "com.apple.Notes") is None
    assert _policy.app_reason("Codeshot", "com.example.codeshot") is None   # not "code -"
