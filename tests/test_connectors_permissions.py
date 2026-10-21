import os
import time

import pytest

import importlib

from sentient import connectors

perm = importlib.import_module("sentient.connectors.permissions")

KEYS = ["full_disk_access", "accessibility", "screen_recording", "calendars", "automation_notes", "ollama"]


@pytest.fixture(autouse=True)
def no_real_probes(monkeypatch):
    """Probes read only harmless system state, but keep tests independent of this Mac."""
    monkeypatch.setattr(perm, "PROBES", {k: (lambda k=k: (True, f"{k} fine")) for k in KEYS})
    perm._cache.update(t=0.0, ttl=0.0, items=None)
    yield
    perm._cache.update(t=0.0, ttl=0.0, items=None)


def test_shape_and_order():
    out = perm.checklist(force=True)
    assert [x["key"] for x in out] == KEYS
    for x in out:
        assert set(x) >= {"key", "name", "ok", "detail", "settings_url"}
        assert x["ok"] is True and x["status"] == "granted"
    urls = {x["key"]: x["settings_url"] for x in out}
    base = "x-apple.systempreferences:com.apple.preference.security?"
    assert urls["full_disk_access"] == base + "Privacy_AllFiles"
    assert urls["accessibility"] == base + "Privacy_Accessibility"
    assert urls["screen_recording"] == base + "Privacy_ScreenCapture"
    assert urls["calendars"] == base + "Privacy_Calendars"
    assert urls["automation_notes"] == base + "Privacy_Automation"


def test_failing_probe_never_raises(monkeypatch):
    def boom():
        raise RuntimeError("framework missing")
    monkeypatch.setitem(perm.PROBES, "accessibility", boom)
    monkeypatch.setitem(perm.PROBES, "calendars", lambda: (None, "not asked yet"))
    monkeypatch.setitem(perm.PROBES, "ollama", lambda: (False, "Ollama isn't running"))
    out = {x["key"]: x for x in perm.checklist(force=True)}
    assert out["accessibility"]["ok"] is False and "framework missing" in out["accessibility"]["detail"]
    assert out["calendars"]["status"] == "unknown" and out["calendars"]["ok"] is False
    assert out["ollama"]["status"] == "missing"


def test_slow_probe_hits_deadline(monkeypatch):
    monkeypatch.setitem(perm.PROBES, "automation_notes", lambda: time.sleep(4) or (True, "late"))
    t = time.time()
    out = {x["key"]: x for x in perm.checklist(force=True)}
    assert time.time() - t < 2.5
    assert out["automation_notes"]["status"] == "unknown" and "checking" in out["automation_notes"]["detail"]
    assert out["ollama"]["ok"] is True


def test_cached(monkeypatch):
    calls = []
    monkeypatch.setitem(perm.PROBES, "ollama", lambda: calls.append(1) or (True, "ok"))
    perm.checklist(force=True)
    perm.checklist()
    perm.checklist()
    assert len(calls) == 1


def test_package_permissions_callable_repeatedly():
    # importing the submodule must not break connectors.permissions()
    import sentient.connectors.permissions  # noqa: F401
    assert [x["key"] for x in connectors.permissions()] == KEYS
    assert [x["key"] for x in connectors.permissions()] == KEYS


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_fda_probe_detects_denied(tmp_path, monkeypatch):
    f = tmp_path / "chat.db"
    f.write_bytes(b"SQLite format 3\x00")
    os.chmod(f, 0)
    monkeypatch.setattr(perm, "FDA_PROBES", [f])
    monkeypatch.setattr(perm, "MAIL_ROOT", tmp_path / "noMail")
    try:
        ok, detail = perm._probe_fda()
    finally:
        os.chmod(f, 0o644)
    assert ok is False and "Full Disk Access" in detail


def test_fda_probe_no_data(tmp_path, monkeypatch):
    monkeypatch.setattr(perm, "FDA_PROBES", [tmp_path / "none.db"])
    monkeypatch.setattr(perm, "MAIL_ROOT", tmp_path / "noMail")
    ok, detail = perm._probe_fda()
    assert ok is None


def test_real_checklist_is_fast_and_safe(monkeypatch):
    """The real probes (read-only, non-prompting) finish within the deadline and never raise."""
    monkeypatch.setattr(perm, "PROBES", {
        "full_disk_access": perm._probe_fda, "accessibility": perm._probe_accessibility,
        "screen_recording": perm._probe_screen, "calendars": perm._probe_calendars,
        "automation_notes": perm._probe_notes, "ollama": perm._probe_ollama})
    t = time.time()
    out = perm.checklist(force=True)
    assert time.time() - t < 2.2
    assert [x["key"] for x in out] == KEYS and all(isinstance(x["ok"], bool) for x in out)
