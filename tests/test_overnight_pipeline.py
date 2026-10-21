import pytest

from sentient import config, store
from sentient.overnight import pipeline
from test_intel_kb import NOW, build_kb


@pytest.fixture
def no_sources(monkeypatch, fake_llm):
    monkeypatch.setenv("SENTIENT_NOW", str(NOW))
    config.save_settings({"sources": {k: False for k in config.DEFAULTS["sources"]}})
    return fake_llm


def test_full_run_on_kb(no_sources):
    build_kb()
    store.rows("SELECT 1")  # warm connection
    lines = []
    run = pipeline.run_overnight(force=True, progress=lines.append)
    assert run["id"] and run["kind"] == "overnight" and run["finished"]
    st = run["stats"]["stages"]
    assert list(st) == ["ingest", "index", "extract", "entities", "voice", "sidekick", "prep", "briefing"]
    for name in ("ingest", "index", "sidekick", "prep", "briefing"):
        assert st[name]["status"] == "ok", (name, st[name])
        assert isinstance(st[name]["seconds"], float)
    assert st["index"]["items"] == 24 and st["index"]["pending"] == 0
    assert st["sidekick"]["cards"] >= 6
    assert store.latest_briefing()
    # modules owned by others may be missing: that's "not available", not a failure
    for name in ("extract", "entities", "voice"):
        assert st[name]["status"] in ("ok", "not available")
    assert run["status"] == "ok"
    assert any("— index" in ln for ln in lines)
    assert store.last_run()["id"] == run["id"]


def test_stage_failure_makes_run_partial(no_sources, monkeypatch):
    def boom(ctx):
        raise RuntimeError("disk on fire")

    stages = dict(pipeline.STAGES)
    stages["index"] = boom
    monkeypatch.setattr(pipeline, "STAGES", list(stages.items()))
    run = pipeline.run_overnight(force=True)
    assert run["status"] == "partial"
    assert run["stats"]["stages"]["index"]["status"] == "error"
    assert "disk on fire" in run["stats"]["stages"]["index"]["errors"][0]
    assert run["stats"]["stages"]["briefing"]["status"] == "ok"   # later stages still ran


def test_should_stop_stops_the_run(no_sources, monkeypatch):
    calls = {"n": 0}
    seen = []

    def stage(name):
        def fn(ctx):
            seen.append(name)
            if name == "index":
                calls["stop"] = True
                assert ctx.stop()
            return {}
        return fn

    monkeypatch.setattr(pipeline, "STAGES", [(n, stage(n)) for n, _ in pipeline.STAGES])
    run = pipeline.run_overnight(force=True, should_stop=lambda: calls.get("stop", False))
    assert run["status"] == "stopped"
    assert seen == ["ingest", "index"]
    st = run["stats"]["stages"]
    assert st["index"]["status"] == "stopped" and st["extract"]["status"] == "skipped"


def test_stage_deadline_times_out(no_sources, monkeypatch):
    def slow(ctx):
        n = 0
        while not ctx.stop():
            n += 1
        return {"batches": n}

    monkeypatch.setattr(pipeline, "STAGES", [("index", slow), ("briefing", pipeline.stage_briefing)])
    config.save_settings({"overnight": {"stage_minutes": {"index": 0.0005}}})
    run = pipeline.run_overnight(force=True)
    assert run["stats"]["stages"]["index"]["status"] == "timed out"
    assert run["stats"]["stages"]["briefing"]["status"] == "ok"
    assert run["status"] == "partial"


def test_not_forced_respects_scheduler(no_sources, monkeypatch):
    from sentient.overnight import scheduler
    monkeypatch.setattr(scheduler, "should_run", lambda now=None: (False, "outside the overnight window"))
    run = pipeline.run_overnight()
    assert run["status"] == "skipped" and run["reason"] == "outside the overnight window"
    assert store.last_run() is None
    monkeypatch.setattr(scheduler, "should_run", lambda now=None: (True, "ok"))
    monkeypatch.setattr(pipeline, "STAGES", [("briefing", pipeline.stage_briefing)])
    assert pipeline.run_overnight()["status"] == "ok"


def test_missing_module_is_not_available(no_sources, monkeypatch):
    def needs_missing(ctx):
        pipeline._optional("sentient.intel.does_not_exist")

    monkeypatch.setattr(pipeline, "STAGES", [("extract", needs_missing)])
    run = pipeline.run_overnight(force=True)
    assert run["stats"]["stages"]["extract"]["status"] == "not available"
    assert run["status"] == "ok"


def test_one_run_at_a_time(no_sources, monkeypatch):
    inner = {}

    def nested(ctx):
        inner["run"] = pipeline.run_overnight(force=True)
        return {}

    monkeypatch.setattr(pipeline, "STAGES", [("ingest", nested)])
    pipeline.run_overnight(force=True)
    assert inner["run"]["status"] == "skipped" and "already" in inner["run"]["reason"]
