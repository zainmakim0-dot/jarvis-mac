"""Take Over executor: human-override classification, focus guard, secure fields, input safety."""
from __future__ import annotations

import pytest

from jarvis.agent import screen
from jarvis.agent.executor import ActionError, FocusChanged, HumanOverride, StopRequested
from jarvis.agent.screen import (CLICK_TYPES, ESC_KEYCODE, FLAGS_CHANGED, KEY_DOWN, KEY_UP, LEFT_DOWN, LEFT_UP,
                                 MOUSE_MOVED, SCROLL_WHEEL, SYNTHETIC_TAG, OverrideClassifier, TakeoverControl,
                                 classify_event, focus_problem, is_secure, secure_field_question)

CMD = 0x100000


# ---------------------------------------------------------------- classification (pure)

@pytest.mark.parametrize("etype,keycode,flags,ud,expect", [
    (MOUSE_MOVED, 0, 0, SYNTHETIC_TAG, "synthetic"),
    (LEFT_DOWN, 0, 0, SYNTHETIC_TAG, "synthetic"),
    (KEY_DOWN, ESC_KEYCODE, 0, SYNTHETIC_TAG, "synthetic"),      # Jarvis's own Esc never stops it
    (KEY_DOWN, ESC_KEYCODE, 0, 0, "esc"),
    (KEY_DOWN, ESC_KEYCODE, 0x100, 0, "esc"),                    # device-dependent bits only: still plain Esc
    (KEY_DOWN, ESC_KEYCODE, CMD, 0, "human"),                    # ⌘Esc is not "stop"
    (KEY_DOWN, 0, 0, 0, "human"),
    (FLAGS_CHANGED, 58, 0x80000, 0, "human"),
    (MOUSE_MOVED, 0, 0, 0, "human"),
    (LEFT_DOWN, 0, 0, 0, "human"),
    (SCROLL_WHEEL, 0, 0, 0, "human"),
    (KEY_UP, 0, 0, 0, "ignore"),
    (LEFT_UP, 0, 0, 0, "ignore"),
    (MOUSE_MOVED, 0, 0, 12345, "human"),                         # someone else's tag is not ours
])
def test_classify_event(etype, keycode, flags, ud, expect):
    assert classify_event(etype, keycode, flags, ud) == expect


def test_classifier_modes():
    c = OverrideClassifier()
    assert c.mode == "countdown"
    assert c.feed(MOUSE_MOVED, dx=50, dy=0, t=1.0) is None          # letting go of the mouse is fine
    assert c.feed(LEFT_DOWN, t=1.1) is None
    assert c.feed(KEY_DOWN, ESC_KEYCODE, t=1.2) == ("esc", None)    # Esc cancels the countdown
    c.set_mode("active")
    assert c.feed(MOUSE_MOVED, dx=2, dy=1, t=2.0) is None           # jitter
    assert c.feed(MOUSE_MOVED, dx=2, dy=2, t=2.1) is None
    assert c.feed(MOUSE_MOVED, dx=3, dy=0, t=2.2) == ("pause", "mouse")
    assert c.feed(LEFT_DOWN, t=3.0) == ("pause", "click")
    assert c.feed(SCROLL_WHEEL, t=3.1) == ("pause", "scroll")
    assert c.feed(KEY_DOWN, 0, t=3.2) == ("pause", "key")
    assert c.feed(MOUSE_MOVED, dx=99, user_data=SYNTHETIC_TAG, t=3.3) is None
    c.set_mode("parked")                                            # waiting for you: your Mac is yours
    assert c.feed(MOUSE_MOVED, dx=99, t=4.0) is None and c.feed(LEFT_DOWN, t=4.1) is None
    assert c.feed(KEY_DOWN, ESC_KEYCODE, t=4.2) == ("esc", None)
    c.set_mode("off")
    assert c.feed(KEY_DOWN, ESC_KEYCODE, t=5.0) is None


def test_classifier_slow_drift_is_not_a_takeover():
    c = OverrideClassifier()
    c.set_mode("active")
    for i in range(10):     # 2 px every second never adds up to the threshold within the window
        assert c.feed(MOUSE_MOVED, dx=2, t=10.0 + i) is None


def test_classifier_ignores_echo_of_its_own_events():
    c = OverrideClassifier()
    c.set_mode("active")
    c.note_synthetic(500, 300, t=10.0)
    # untagged events right where / when Jarvis posted one are its own (e.g. if a tag got lost)
    assert c.feed(LEFT_DOWN, x=501, y=300, t=10.1) is None
    assert c.feed(MOUSE_MOVED, dx=40, x=500, y=301, t=10.1) is None
    assert c.feed(LEFT_DOWN, x=700, y=300, t=10.1) == ("pause", "click")       # elsewhere: a person
    assert c.feed(LEFT_DOWN, x=500, y=300, t=11.0) == ("pause", "click")       # later: a person
    c.note_synthetic(keycode=ESC_KEYCODE, t=20.0)
    assert c.feed(KEY_DOWN, ESC_KEYCODE, t=20.05) is None
    assert c.feed(KEY_DOWN, ESC_KEYCODE, t=21.0) == ("esc", None)


def test_control_esc_stops_once_and_pause_reason():
    calls = []
    ctl = TakeoverControl()
    ctl.on_stop = calls.append
    ctl.set_mode("active")
    assert ctl.handle_event(MOUSE_MOVED, dx=30, t=1.0) == ("pause", "mouse")
    assert ctl.pause_reason == "You moved the mouse — Jarvis paused"
    with pytest.raises(HumanOverride, match="moved the mouse"):
        ctl.checkpoint()
    ctl.clear_pause()
    ctl.checkpoint()
    ctl.handle_event(KEY_DOWN, ESC_KEYCODE, t=2.0)
    assert ctl.stop_reason == "Stopped — you pressed Esc" and calls == ["Stopped — you pressed Esc"]
    with pytest.raises(StopRequested):
        ctl.checkpoint()
    assert ctl.stop("again") is False and calls == ["Stopped — you pressed Esc"]   # idempotent
    assert ctl.mode == "off"
    assert ctl.handle_event(KEY_DOWN, ESC_KEYCODE, t=3.0) is None


def test_pause_only_while_acting():
    ctl = TakeoverControl()
    ctl.set_mode("parked")
    assert ctl.request_pause("x") is False
    ctl.set_mode("active")
    assert ctl.request_pause("You paused Jarvis") is True
    assert ctl.request_pause("again") is False and ctl.pause_reason == "You paused Jarvis"


# ---------------------------------------------------------------- focus guard (pure)

OBS = {"pid": 10, "app": "Calculator", "window_id": 5, "window_title": "Calculator"}


def test_focus_problem():
    assert focus_problem(OBS, dict(OBS)) is None
    assert focus_problem(OBS, dict(OBS, window_title="Calculator — 84")) is None     # same window, new title
    assert "Messages came to the front" in focus_problem(OBS, {"pid": 11, "app": "Messages", "window_id": 7})
    assert "different" in focus_problem(OBS, dict(OBS, window_id=6))
    assert "changed" in focus_problem(dict(OBS, window_id=None), dict(OBS, window_id=None, window_title="Save?"))
    assert focus_problem({}, OBS) and focus_problem(OBS, {})


def test_secure_fields():
    pw = {"role": "textbox", "ax_role": "AXTextField", "subrole": "AXSecureTextField", "name": "Password"}
    assert is_secure(pw) and is_secure({"ax_role": "AXSecureTextField"}) and is_secure({"secure": True})
    assert not is_secure({"role": "textbox", "ax_role": "AXTextField"}) and not is_secure(None)
    q = secure_field_question({"type": "type", "ref": 1, "text": "hunter2"}, pw)
    assert q and "doesn't type passwords" in q and "Password" in q and "hunter2" not in q
    assert secure_field_question({"type": "click", "ref": 1}, pw) is None
    assert secure_field_question({"type": "type", "ref": 2, "text": "x"}, {"role": "textbox"}) is None


def test_safe_app_name():
    assert screen.safe_app_name("Calculator.app") == "Calculator"
    assert screen.safe_app_name(" Google  Chrome ") == "Google Chrome"
    for bad in ("-n", "/Applications/Terminal.app", "Calc; rm -rf", "", "x" * 80):
        with pytest.raises(ActionError):
            screen.safe_app_name(bad)


# ---------------------------------------------------------------- the executor with fake input

class FakeInput:
    def __init__(self):
        self.events: list[tuple] = []
        self.pos = (0.0, 0.0)
        self.on_move = None

    def location(self):
        return self.pos

    def move(self, x, y):
        self.pos = (x, y)
        self.events.append(("move", round(x), round(y)))
        if self.on_move:
            self.on_move(len([e for e in self.events if e[0] == "move"]))

    def click(self, x, y):
        self.events.append(("click", round(x), round(y)))

    def key(self, code, mods):
        self.events.append(("key", code, tuple(mods)))

    def char(self, ch):
        self.events.append(("char", ch))

    def scroll(self, lines):
        self.events.append(("scroll", lines))


def _executor(monkeypatch, focus=None, owner=10, **kw):
    ex = screen.ScreenExecutor(task_id=1, input_=FakeInput(), **kw)
    ex.observed = dict(OBS)
    ex._screens = [(0.0, 0.0, 2000.0, 1200.0)]
    ex.control.set_mode("active")
    state = {"focus": dict(focus or OBS)}
    monkeypatch.setattr(screen, "current_focus", lambda: dict(state["focus"]))
    monkeypatch.setattr(screen, "owner_at", lambda x, y: owner)
    monkeypatch.setattr(screen, "frontmost_pid", lambda: state["focus"].get("pid"))
    monkeypatch.setattr(screen.time, "sleep", lambda s: None)
    return ex, state


BTN = {"ref": 3, "role": "button", "ax_role": "AXButton", "name": "7", "center": [400, 300]}


def test_click_moves_the_real_cursor_then_clicks(monkeypatch):
    ex, _ = _executor(monkeypatch)
    note = ex.act({"type": "click", "ref": 3}, BTN)
    moves = [e for e in ex.input.events if e[0] == "move"]
    assert len(moves) >= 10 and moves[-1] == ("move", 400, 300)       # a smooth glide, ending on the target
    assert ex.input.events[-1] == ("click", 400, 300)
    assert "7" in note


def test_focus_guard_blocks_when_another_window_came_up(monkeypatch):
    ex, state = _executor(monkeypatch)
    state["focus"] = {"pid": 77, "app": "Messages", "window_id": 1, "window_title": "Chat"}
    with pytest.raises(FocusChanged, match="Messages came to the front"):
        ex.act({"type": "click", "ref": 3}, BTN)
    with pytest.raises(FocusChanged):
        ex.act({"type": "type", "ref": 7, "text": "hello"}, ELEMENT_SEARCH)
    with pytest.raises(FocusChanged):
        ex.act({"type": "press", "key": "cmd+n"}, None)
    assert ex.input.events == []          # nothing was posted at all


def test_focus_guard_rechecks_right_before_the_click(monkeypatch):
    ex, state = _executor(monkeypatch)

    def on_move(n):        # a dialog of another app pops up while the cursor is gliding
        if n == 5:
            state["focus"] = {"pid": 88, "app": "Software Update", "window_id": 2, "window_title": "Update"}
    ex.input.on_move = on_move
    with pytest.raises(FocusChanged):
        ex.act({"type": "click", "ref": 3}, BTN)
    assert not [e for e in ex.input.events if e[0] == "click"]


def test_click_refused_when_something_else_covers_the_spot(monkeypatch):
    ex, _ = _executor(monkeypatch, owner=99)
    with pytest.raises(FocusChanged, match="covering"):
        ex.act({"type": "click", "ref": 3}, BTN)
    assert not [e for e in ex.input.events if e[0] == "click"]


def test_esc_mid_glide_stops_before_the_click(monkeypatch):
    ex, _ = _executor(monkeypatch)
    ex.input.on_move = lambda n: n == 4 and ex.control.handle_event(KEY_DOWN, ESC_KEYCODE)
    with pytest.raises(StopRequested, match="Esc"):
        ex.act({"type": "click", "ref": 3}, BTN)
    assert len([e for e in ex.input.events if e[0] == "move"]) == 4
    assert not [e for e in ex.input.events if e[0] == "click"]


def test_human_mouse_mid_glide_pauses_before_the_click(monkeypatch):
    ex, _ = _executor(monkeypatch)
    ex.input.on_move = lambda n: n == 3 and ex.control.handle_event(MOUSE_MOVED, dx=25, dy=0)
    with pytest.raises(HumanOverride, match="moved the mouse"):
        ex.act({"type": "click", "ref": 3}, BTN)
    assert not [e for e in ex.input.events if e[0] == "click"]


ELEMENT_SEARCH = {"ref": 7, "role": "textbox", "ax_role": "AXTextField", "name": "Search", "center": [300, 300],
                  "focused": True}
ELEMENT_PW = {"ref": 6, "role": "textbox", "ax_role": "AXTextField", "subrole": "AXSecureTextField", "secure": True,
              "name": "Password", "center": [300, 260]}


def test_type_refuses_password_fields(monkeypatch):
    ex, _ = _executor(monkeypatch)
    with pytest.raises(ActionError, match="password"):
        ex.act({"type": "type", "ref": 6, "text": "hunter2"}, ELEMENT_PW)
    # also when the field that actually has focus turns out to be a password field
    monkeypatch.setattr(ex, "_focused_ax", lambda: object())
    monkeypatch.setattr(ex, "_describe_screen", lambda el, role: dict(ELEMENT_PW))
    monkeypatch.setattr(screen, "_attr", lambda el, name: "AXTextField")
    with pytest.raises(ActionError, match="password"):
        ex.act({"type": "type", "ref": 7, "text": "hunter2"}, ELEMENT_SEARCH)
    assert not [e for e in ex.input.events if e[0] == "char"]


@pytest.mark.parametrize("text", ["hi\nthere", "a\rb", "tab\there", "x\x1b"])
def test_type_refuses_control_characters(monkeypatch, text):
    ex, _ = _executor(monkeypatch)
    with pytest.raises(ActionError, match="control character|line break"):
        ex.act({"type": "type", "ref": 7, "text": text}, ELEMENT_SEARCH)
    assert ex.input.events == []


def test_type_posts_real_key_events_to_the_focused_field(monkeypatch):
    ex, _ = _executor(monkeypatch)
    monkeypatch.setattr(ex, "_focused_ax", lambda: object())
    monkeypatch.setattr(ex, "_describe_screen", lambda el, role: {"ax_role": "AXTextField", "name": "Search",
                                                                   "value": ""})
    monkeypatch.setattr(screen, "_attr", lambda el, name: "AXTextField")
    ex.act({"type": "type", "ref": 7, "text": "café 7"}, ELEMENT_SEARCH)
    assert "".join(e[1] for e in ex.input.events if e[0] == "char") == "café 7"


def test_keyboard_can_be_turned_off(monkeypatch):
    ex, _ = _executor(monkeypatch, allow_keyboard=False)
    for a in ({"type": "type", "ref": 7, "text": "12"}, {"type": "press", "key": "1"}):
        with pytest.raises(ActionError, match="Keyboard input is turned off"):
            ex.act(a, ELEMENT_SEARCH if a["type"] == "type" else None)
    assert ex.input.events == []


def test_only_app_restriction(monkeypatch):
    ex, state = _executor(monkeypatch, only_app="Calculator")
    with pytest.raises(ActionError, match="may only use Calculator"):
        ex.act({"type": "switch_app", "app": "Terminal"}, None)
    with pytest.raises(ActionError, match="may only use Calculator"):
        ex.act({"type": "open_app", "app": "Messages"}, None)
    state["focus"] = {"pid": 10, "app": "Terminal", "window_id": 5, "window_title": "Calculator"}
    ex.observed = dict(state["focus"])
    with pytest.raises(ActionError, match="may only use Calculator"):
        ex.act({"type": "click", "ref": 3}, BTN)
    assert ex.input.events == []


def test_press_posts_key_with_modifiers(monkeypatch):
    ex, _ = _executor(monkeypatch)
    ex.act({"type": "press", "key": "cmd+shift+n"}, None)
    assert ex.input.events == [("key", 45, ("command", "shift"))]


def test_screenshot_skipped_without_screen_recording(monkeypatch, tmp_path):
    ex, _ = _executor(monkeypatch)
    monkeypatch.setattr(screen, "screen_recording_granted", lambda: False)
    assert ex.screenshot(tmp_path / "s.jpg") is None


def test_restore_is_refused():
    from jarvis.agent.executor import ExecutorError
    with pytest.raises(ExecutorError, match="can't be resumed"):
        screen.ScreenExecutor().restore({})


def test_host_not_ready_outside_the_engine():
    ok, why = screen.host_ready()
    assert not ok and "Jarvis" in why


def test_click_type_constants_are_watched():
    assert set(CLICK_TYPES) <= set(screen.WATCHED_TYPES) and KEY_DOWN in screen.WATCHED_TYPES
