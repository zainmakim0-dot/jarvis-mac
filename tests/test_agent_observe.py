"""Web executor units in a real headless browser: observation extraction, the injected virtual
cursor, and the navigation guard. Skips cleanly if Playwright can't launch."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fixtures" / "agent_site"))
from agent_site import Site  # noqa: E402

from sentient import config  # noqa: E402
from sentient.agent.executor import ActionError, ExecutorError  # noqa: E402
from sentient.agent.web import WebExecutor  # noqa: E402


@pytest.fixture
def site():
    s = Site().start()
    yield s
    s.stop()


@pytest.fixture
def web(site):
    config.save_settings({"agent": {"headless": True, "cursor_glide_ms": 0}})
    ex = WebExecutor(task_id=1, start_url=site.url("/"))
    try:
        ex.start(None)
    except ExecutorError as e:
        pytest.skip(f"Playwright can't launch a browser here: {e}")
    yield ex
    ex.close()


def test_observation_of_signup_form(web, site):
    web.act({"type": "goto", "url": site.url("/signup")}, None)
    text, els = web.observe()
    by_name = {e["name"]: e for e in els.values()}
    assert text.startswith(f"URL: {site.url('/signup')}\nTITLE: Create your account")
    assert "Join the Lisbon Design Meetup" in text
    assert "United Kingdom\n" not in text.split("ELEMENTS")[0]          # options aren't repeated as page text
    e = by_name["Email address"]
    assert e["role"] == "textbox" and e["type"] == "email" and e["placeholder"] == "you@example.com"
    assert e["required"] and e["value"] == "" and e["form"]["method"] == "post"
    c = by_name["Country"]
    assert c["role"] == "select" and c["options"] == ["Choose…", "United States", "Portugal", "United Kingdom", "Germany"]
    assert by_name["Send me the monthly newsletter"]["role"] == "checkbox"
    assert by_name["Send me the monthly newsletter"]["checked"] is False
    assert by_name["Tell us about yourself"]["role"] == "textarea"
    b = by_name["Create account"]
    assert b["submit"] and b["form"] == {"method": "post", "action": site.url("/signup"), "submit_name": "Create account"}
    assert by_name["Home"]["role"] == "link" and by_name["Home"]["href"] == site.url("/")
    assert '-> /help' in text                                          # same-origin links shown short
    # refs are stable across observations of the same page
    _, els2 = web.observe()
    assert {r: e["name"] for r, e in els.items()} == {r: e["name"] for r, e in els2.items()}
    # values show up after acting
    ref = next(r for r, e in els.items() if e["name"] == "Full name")
    web.act({"type": "type", "ref": ref, "text": "Ada"}, els[ref])
    _, els3 = web.observe()
    assert els3[ref]["value"] == "Ada"


def test_kind_mismatches_are_action_errors(web, site):
    web.act({"type": "goto", "url": site.url("/signup")}, None)
    _, els = web.observe()
    sel = next(e for e in els.values() if e["role"] == "select")
    btn = next(e for e in els.values() if e["name"] == "Create account")
    with pytest.raises(ActionError, match="Use select"):
        web.act({"type": "type", "ref": sel["ref"], "text": "x"}, sel)
    with pytest.raises(ActionError, match="no option"):
        web.act({"type": "select", "ref": sel["ref"], "option": "Narnia"}, sel)
    with pytest.raises(ActionError, match="not a checkbox"):
        web.act({"type": "check", "ref": btn["ref"]}, btn)
    assert "Portugal" in web.act({"type": "select", "ref": sel["ref"], "option": "portugal"}, sel)
    assert site.posted("/signup") == []


def test_cursor_is_injected_and_survives_navigation(web, site):
    page = web.page
    web.act({"type": "goto", "url": site.url("/signup")}, None)
    assert page.evaluate("() => typeof window.__sentientCursor") == "object"
    assert page.evaluate("() => !!document.querySelector('sentient-cursor')")
    host_style = page.evaluate("() => getComputedStyle(document.querySelector('sentient-cursor')).pointerEvents")
    assert host_style == "none"
    _, els = web.observe()
    ref = next(r for r, e in els.items() if e["name"] == "Email address")
    web.act({"type": "type", "ref": ref, "text": "ada@lovelace.dev"}, els[ref])
    pos = page.evaluate("() => window.__sentientCursor.position()")
    box = page.locator(f'[data-sentient-ref="{ref}"]').bounding_box()
    assert box["x"] <= pos["x"] <= box["x"] + box["width"] and box["y"] <= pos["y"] <= box["y"] + box["height"]
    web.act({"type": "goto", "url": site.url("/hotel")}, None)          # new document: cursor re-created...
    assert page.evaluate("() => !!document.querySelector('sentient-cursor')")
    pos2 = page.evaluate("() => window.__sentientCursor.position()")
    assert abs(pos2["x"] - pos["x"]) < 1 and abs(pos2["y"] - pos["y"]) < 1   # ...where it was (sessionStorage)
    # the cursor is not an element the agent sees, and glide resolves
    text, _ = web.observe()
    assert "sentient-cursor" not in text
    assert page.evaluate("() => window.__sentientCursor.glide(10, 10, 'Testing', 120)") is True


def test_cursor_respects_reduced_motion(web, site):
    page = web.page
    page.emulate_media(reduced_motion="reduce")
    web.act({"type": "goto", "url": site.url("/signup")}, None)
    import time
    t = time.time()
    page.evaluate("() => window.__sentientCursor.glide(400, 300, 'x', 2000)")
    assert time.time() - t < 1.0                                        # jumps instead of a 2 s glide


def test_navigation_guard_in_the_browser(web, site):
    dash = Site().start()                                               # stands in for Sentient's dashboard
    try:
        config.save_settings({"server": {"port": dash._srv.server_address[1]}})
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi", "chrome://version",
                    dash.url("/api/tasks"), "http://localhost:" + str(site._srv.server_address[1]) + "/",
                    "http://192.168.1.1/"):
            with pytest.raises(ActionError, match="Can't open"):
                web.act({"type": "goto", "url": bad}, None)
        # a link on an allowed page that points at the dashboard: blocked, the agent stays put
        web.act({"type": "goto", "url": site.url("/link?to=" + dash.url("/api/tasks/1/approve"))}, None)
        _, els = web.observe()
        go = next(e for e in els.values() if e["name"] == "Go there")
        note = web.act({"type": "click", "ref": go["ref"]}, go)
        assert "Sentient blocked" in note and "dashboard" in note
        assert web.page.url.startswith(site.url("/link"))
        # ...or opens it in a new tab
        _, els = web.observe()
        pop = next(e for e in els.values() if e["name"] == "Go there in a new tab")
        note = web.act({"type": "click", "ref": pop["ref"]}, pop)
        assert "Sentient blocked" in note
        assert web.page.url.startswith(site.url("/link")) and len(web.ctx.pages) == 1
        # ...or fetch()es it in the background
        _, els = web.observe()
        b = next(e for e in els.values() if e["name"] == "Send beacon")
        web.act({"type": "click", "ref": b["ref"]}, b)
        # a redirect into the local network from an allowed page
        with pytest.raises(ActionError, match="Sentient blocked .*dashboard"):
            web.act({"type": "goto", "url": site.url("/redirect?to=" + dash.url("/"))}, None)
        with pytest.raises(ActionError, match="local network"):
            web.act({"type": "goto", "url": site.url("/redirect?to=http://10.0.0.1/admin")}, None)
        # an allowed redirect still works (fulfilled through the guard)
        web.act({"type": "goto", "url": site.url("/redirect?to=/help")}, None)
        assert web.page.url == site.url("/help")
        assert not web.page.url.startswith(dash.url("/"))
        assert dash.requests == []                                      # nothing ever reached the "dashboard"
    finally:
        dash.stop()


def test_start_url_that_is_blocked_fails_to_start(site):
    config.save_settings({"agent": {"headless": True}, "server": {"port": site._srv.server_address[1]}})
    ex = WebExecutor(task_id=2, start_url=site.url("/"))
    try:
        with pytest.raises(ExecutorError, match="dashboard"):
            ex.start(site.url("/"))
    finally:
        ex.close()
