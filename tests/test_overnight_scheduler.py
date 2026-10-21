import threading
from datetime import datetime

import pytest

from sentient import config, store
from sentient.overnight import power, scheduler


def ts(h, mi=0, d=21):
    return datetime(2026, 10, d, h, mi).timestamp()


@pytest.fixture
def env(monkeypatch):
    state = {"ac": True, "idle": 3600.0}
    monkeypatch.setattr(power, "on_ac_power", lambda: state["ac"])
    monkeypatch.setattr(power, "idle_seconds", lambda: state["idle"])
    return state


def window(start, end):
    config.save_settings({"overnight": {"window_start": start, "window_end": end}})


@pytest.mark.parametrize("now, inside", [
    (ts(0, 29), False), (ts(0, 30), True), (ts(3), True), (ts(6, 29), True), (ts(6, 30), False), (ts(23), False)])
def test_same_day_window(env, now, inside):
    window("00:30", "06:30")
    assert scheduler.in_window(now) is inside
    ok, reason = scheduler.should_run(now)
    assert ok is inside
    if not inside:
        assert "outside" in reason


@pytest.mark.parametrize("now, inside", [
    (ts(22, 59), False), (ts(23), True), (ts(23, 59), True), (ts(0, 1), True), (ts(5, 59), True), (ts(6), False),
    (ts(12), False)])
def test_window_crossing_midnight(env, now, inside):
    window("23:00", "06:00")
    assert scheduler.should_run(now)[0] is inside


def test_window_bounds_crossing_midnight(env):
    window("23:00", "06:00")
    inside, s, e = scheduler.window_bounds(ts(2, d=22))
    assert inside and s == ts(23, d=21) and e == ts(6, d=22)
    inside, s, e = scheduler.window_bounds(ts(23, 30, d=21))
    assert inside and s == ts(23, d=21) and e == ts(6, d=22)


def test_requires_ac_and_idle(env):
    window("00:30", "06:30")
    env["ac"] = False
    ok, reason = scheduler.should_run(ts(3))
    assert not ok and "battery" in reason
    config.save_settings({"overnight": {"require_ac_power": False}})
    assert scheduler.should_run(ts(3))[0]
    env["idle"] = 120
    ok, reason = scheduler.should_run(ts(3))
    assert not ok and "using the Mac" in reason
    config.save_settings({"overnight": {"min_idle_minutes": 1}})
    assert scheduler.should_run(ts(3))[0]


def test_only_once_per_night(env, monkeypatch):
    window("23:00", "06:00")
    monkeypatch.setenv("SENTIENT_NOW", str(ts(23, 30, d=20)))
    rid = store.start_run("overnight")
    monkeypatch.setenv("SENTIENT_NOW", str(ts(1, d=21)))
    store.finish_run(rid, "stopped", {})
    assert scheduler.should_run(ts(2, d=21))[0]          # a stopped run can resume
    rid = store.start_run("overnight")
    store.finish_run(rid, "partial", {})
    ok, reason = scheduler.should_run(ts(2, d=21))
    assert not ok and "already ran" in reason
    assert scheduler.should_run(ts(23, 30, d=21))[0]     # the next night is a new window


def test_daemon_loop_runs_and_stops(env, monkeypatch):
    from sentient.overnight import pipeline
    window("00:00", "00:00")  # always inside
    calls = []

    def fake_run(force, progress, should_stop):
        calls.append(force)
        assert should_stop() is False
        env["idle"] = 5.0                     # user comes back
        should_stop.last = 0                  # bypass throttle
        assert should_stop() is True
        assert should_stop.reason == "you came back to the Mac"
        return {"id": 1, "status": "stopped"}

    monkeypatch.setattr(pipeline, "run_overnight", fake_run)
    term = threading.Event()
    scheduler.daemon_loop(max_iterations=1, terminate=term)
    assert calls == [True]


def test_daemon_loop_waits_and_exits_on_terminate(env, monkeypatch):
    from sentient.overnight import pipeline
    window("00:30", "06:30")
    monkeypatch.setenv("SENTIENT_NOW", str(ts(12)))
    monkeypatch.setattr(pipeline, "run_overnight", lambda **k: pytest.fail("should not run"))
    term = threading.Event()
    term.set()
    scheduler.daemon_loop(terminate=term)   # returns immediately


def test_stopwatch_unplugged(env):
    term = threading.Event()
    sw = scheduler._StopWatch(term, require_ac=True)
    assert sw() is False
    env["ac"] = False
    sw.last = 0
    assert sw() is True and sw.reason == "the charger was unplugged"
    sw2 = scheduler._StopWatch(term, require_ac=True)
    term.set()
    assert sw2() is True


def test_pause_blocks_scheduled_runs_but_not_forced(env, monkeypatch):
    from sentient.overnight import pipeline
    from sentient.server import pause
    window("00:00", "00:00")  # always inside
    assert scheduler.should_run()[0]
    pause.set_paused(True, by="test")
    assert scheduler.should_run() == (False, "paused from the menu bar/dashboard")
    monkeypatch.setattr(pipeline, "STAGES", [("briefing", lambda ctx: {})])
    assert pipeline.run_overnight()["status"] == "skipped"
    assert pipeline.run_overnight(force=True)["status"] == "ok"
    pause.set_paused(False)
    assert scheduler.should_run()[1].startswith("already ran tonight")   # the forced run counted


def test_pause_mid_run_stops_pipeline(env, monkeypatch):
    from sentient.overnight import pipeline
    from sentient.server import pause
    window("00:00", "00:00")
    seen = []

    def stage(name):
        def fn(ctx):
            seen.append(name)
            if name == "index":
                pause.set_paused(True, by="test")
                assert ctx.stop()
            return {}
        return fn

    monkeypatch.setattr(pipeline, "STAGES", [(n, stage(n)) for n, _ in pipeline.STAGES])
    out = {}
    real = pipeline.run_overnight

    def spy(**kw):
        out["run"] = real(**kw)
        out["reason"] = kw["should_stop"].reason
        return out["run"]

    monkeypatch.setattr(pipeline, "run_overnight", spy)
    scheduler.daemon_loop(max_iterations=1, terminate=threading.Event())
    assert out["run"]["status"] == "stopped" and seen == ["ingest", "index"]
    assert out["reason"] == "paused from the menu bar/dashboard"


def test_pause_without_server_module(env, monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_server(name, *a, **k):
        if name.endswith("server.pause") or (name == "server.pause"):
            raise ImportError("no server")
        if a and len(a) >= 3 and a[2] and "pause" in (a[2] or ()) and name.endswith("server"):
            raise ImportError("no server")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_server)
    window("00:00", "00:00")
    assert scheduler.should_run()[0]
    (config.home() / "paused").write_text("{}")
    assert scheduler.should_run()[1] == "paused from the menu bar/dashboard"
