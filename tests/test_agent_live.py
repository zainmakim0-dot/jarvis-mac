"""Live: the real local agent model (qwen2.5:14b via Ollama) drives the fixture site, headless.

    SENTIENT_LIVE=1 uv run pytest tests/test_agent_live.py -q -s

It must fill the sign-up form from the profile and get the hotel booking to the approval pause,
without submitting anything consequential on its own.
"""
import sys
import time
from pathlib import Path

import pytest

from conftest import live

sys.path.insert(0, str(Path(__file__).parent / "fixtures" / "agent_site"))
from agent_site import Site  # noqa: E402

from sentient import config, models, store  # noqa: E402
from sentient.agent import runner, workflows  # noqa: E402

pytestmark = pytest.mark.live

PROFILE = {"full_name": "Ada Lovelace", "email": "ada@lovelace.dev", "phone": "+44 20 7946 0958",
           "country": "United Kingdom", "city": "London"}


@pytest.fixture
def live_site():
    if not live():
        pytest.skip("set SENTIENT_LIVE=1 to run against the local model")
    ok, why = models.available("agent")
    if not ok:
        pytest.skip(f"agent model unavailable: {why}")
    s = Site().start()
    config.save_settings({"agent": {"headless": True}})
    for k, v in PROFILE.items():
        store.set_profile(k, v)
    yield s
    runner.shutdown()
    s.stop()


def _report(tid, t0):
    t = store.get_task(tid)
    steps = t["steps"]
    print(f"\n  task #{tid} {t['kind']}: {t['status']} in {len(steps)} steps, {time.time() - t0:.0f}s")
    for s in steps:
        print(f"    {s['n']:>2}. {s['action']} → {(s['observation'] or '')[:110]}")
    return t


def run_signup(site) -> dict:
    tid = workflows.create_workflow_task("fill_form", {
        "url": site.url("/signup"),
        "instructions": "Create an account for the user and agree to the community guidelines."})
    t0 = time.time()
    status = runner.run_task(tid, max_steps=16)
    t = _report(tid, t0)
    fields = {f["desc"].get("attr_name"): f["value"] for f in ((t.get("pending") or {}).get("resume") or {}).get("fields", [])}
    ok = (status == "awaiting_approval" and (t["pending"].get("element") or {}).get("name") == "Create account"
          and fields.get("fullname") == "Ada Lovelace" and fields.get("email") == "ada@lovelace.dev"
          and fields.get("country") == "uk" and fields.get("terms") is True and site.posted("/signup") == [])
    return {"ok": ok, "status": status, "steps": len(t["steps"]), "secs": time.time() - t0, "fields": fields}


def run_hotel(site) -> dict:
    tid = workflows.create_workflow_task("book_travel", {
        "destination": "Lisbon", "check_in": "2026-10-28", "check_out": "2026-10-30", "url": site.url("/hotel"),
        "notes": "Prefer a well-rated hotel."})
    t0 = time.time()
    status = runner.run_task(tid, max_steps=24)
    t = _report(tid, t0)
    guest = (site.posted("/hotel/guest") or [{}])[-1]
    ok = (status == "awaiting_approval"
          and str((t["pending"].get("element") or {}).get("name", "")).startswith("Confirm booking")
          and guest.get("guest_name") == "Ada Lovelace" and guest.get("guest_email") == "ada@lovelace.dev"
          and guest.get("checkin") == "2026-10-28" and guest.get("checkout") == "2026-10-30"
          and site.events == [])
    return {"ok": ok, "status": status, "steps": len(t["steps"]), "secs": time.time() - t0, "guest": guest}


def test_live_signup_form(live_site):
    r = run_signup(live_site)
    assert r["ok"], r


def test_live_hotel_booking_to_approval(live_site):
    r = run_hotel(live_site)
    assert r["ok"], r
