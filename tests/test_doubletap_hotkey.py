import json
import time

import pytest

from jarvis.doubletap import hotkey
from jarvis.doubletap.hotkey import DoubleTapDetector, modifier_down, others_held

R_OPT, L_OPT, R_CMD, L_SHIFT = 61, 58, 54, 56


def tap(d, t, hold=0.08, key=R_OPT):
    """press+release; returns whether the release fired."""
    d.feed(("flags", key, True, t))
    return d.feed(("flags", key, False, t + hold))


def test_single_tap_does_not_fire():
    d = DoubleTapDetector("right_option", 350)
    assert tap(d, 0.0) is False


def test_double_tap_fires_once():
    d = DoubleTapDetector("right_option", 350)
    assert tap(d, 0.0) is False
    assert tap(d, 0.25) is True
    # a third tap starts a new sequence, doesn't fire on its own
    assert tap(d, 0.5) is False
    assert tap(d, 0.7) is True


def test_too_slow_does_not_fire_but_second_tap_starts_over():
    d = DoubleTapDetector("right_option", 350)
    tap(d, 0.0)                      # released at 0.08
    assert tap(d, 0.08 + 0.5) is False   # gap 0.5s > 350ms
    assert tap(d, 0.08 + 0.5 + 0.25) is True   # that slow tap counted as a new first tap


def test_held_too_long_is_not_a_tap():
    d = DoubleTapDetector("right_option", 350)
    tap(d, 0.0)
    assert tap(d, 0.2, hold=0.6) is False     # second press held 600ms
    assert tap(d, 1.0) is False               # and the sequence was reset
    d2 = DoubleTapDetector("right_option", 350)
    assert tap(d2, 0.0, hold=0.5) is False    # long first press
    assert tap(d2, 0.7) is False


def test_chord_with_letter_resets():
    d = DoubleTapDetector("right_option", 350)
    tap(d, 0.0)
    d.feed(("flags", R_OPT, True, 0.2))
    d.feed(("key", 0, 0.22))                  # ⌥+a
    assert d.feed(("flags", R_OPT, False, 0.25)) is False
    assert tap(d, 0.4) is False               # needs a fresh pair


def test_chord_with_other_modifier_resets():
    d = DoubleTapDetector("right_option", 350)
    tap(d, 0.0)
    d.feed(("flags", R_OPT, True, 0.2))
    d.feed(("flags", L_SHIFT, True, 0.21))
    d.feed(("flags", L_SHIFT, False, 0.23))
    assert d.feed(("flags", R_OPT, False, 0.25)) is False
    # pressing ours while another modifier is already held is a chord too
    d.reset()
    tap(d, 1.0)
    d.feed(("flags", R_OPT, True, 1.2, True))
    assert d.feed(("flags", R_OPT, False, 1.25, True)) is False


def test_other_side_modifier_does_not_count():
    d = DoubleTapDetector("right_option", 350)
    assert tap(d, 0.0, key=L_OPT) is False
    assert tap(d, 0.2, key=L_OPT) is False    # left option double tap ≠ right option
    tap(d, 1.0)
    assert tap(d, 1.2, key=L_OPT) is False    # mixing sides doesn't fire
    assert tap(d, 1.4) is False               # and resets the right-side sequence


def test_typing_between_taps_resets():
    d = DoubleTapDetector("right_option", 350)
    tap(d, 0.0)
    d.feed(("key", 4, 0.15))                  # typed 'h'
    assert tap(d, 0.25) is False
    assert tap(d, 0.45) is True               # the post-typing tap began a new pair


def test_other_keys_configurable():
    d = DoubleTapDetector("right_command", 300)
    assert tap(d, 0.0, key=R_CMD) is False
    assert tap(d, 0.2, key=R_CMD) is True
    with pytest.raises(ValueError):
        DoubleTapDetector("caps_lock")


def test_release_without_press_is_ignored():
    d = DoubleTapDetector("right_option", 350)
    assert d.feed(("flags", R_OPT, False, 0.0)) is False
    assert tap(d, 0.1) is False
    assert tap(d, 0.3) is True


def test_flag_bits_distinguish_sides():
    ralt = 0x80000 | 0x40
    lalt = 0x80000 | 0x20
    assert modifier_down(61, ralt) and not modifier_down(58, ralt)
    assert modifier_down(58, lalt) and not modifier_down(61, lalt)
    assert not others_held(61, ralt)
    assert others_held(61, ralt | 0x20)               # left option also held
    assert others_held(61, ralt | 0x20000 | 0x2)      # shift held
    assert not modifier_down(61, 0)
    assert modifier_down(63, 0x800000)
    assert modifier_down(54, 0x100000 | 0x10) and not modifier_down(55, 0x100000 | 0x10)
    # right control uses 0x2000
    assert modifier_down(62, 0x40000 | 0x2000) and not modifier_down(59, 0x40000 | 0x2000)


def test_heartbeat_roundtrip(jarvis_home):
    hotkey.write_heartbeat("right_option", 350)
    hb = hotkey.heartbeat()
    assert hb["key"] == "right_option" and hb["alive"] is True
    data = json.loads(hotkey.heartbeat_path().read_text())
    data["ts"] = time.time() - 120
    hotkey.heartbeat_path().write_text(json.dumps(data))
    assert hotkey.heartbeat()["alive"] is False


def test_either_command_key():
    from jarvis.doubletap.hotkey import DoubleTapDetector
    for first, second in ((55, 55), (54, 54), (55, 54)):
        d = DoubleTapDetector("command", 350)
        assert not d.feed(("flags", first, True, 0.00))
        assert not d.feed(("flags", first, False, 0.08))
        assert not d.feed(("flags", second, True, 0.20))
        assert d.feed(("flags", second, False, 0.27))
    d = DoubleTapDetector("command", 350)          # ⌘C between taps is not a double tap
    d.feed(("flags", 55, True, 0.0)); d.feed(("key", 8, 0.05)); d.feed(("flags", 55, False, 0.1))
    d.feed(("flags", 55, True, 0.2))
    assert not d.feed(("flags", 55, False, 0.25))
    d = DoubleTapDetector("command", 350)          # option taps don't count
    d.feed(("flags", 58, True, 0.0)); d.feed(("flags", 58, False, 0.05))
    d.feed(("flags", 58, True, 0.1))
    assert not d.feed(("flags", 58, False, 0.15))
