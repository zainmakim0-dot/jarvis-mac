"""Regression tests for approval-gate and network-guard findings from security review."""
from sentient.agent import policy
from sentient.agent.web import WebExecutor
from sentient.intel.extract import _manage_url, _public_https


# ---------------------------------------------------------------- policy URL parsing

def test_backslash_url_is_parsed_like_a_browser():
    el = {"role": "link", "tag": "a", "name": "Continue", "href": "https://shop.example.com\\checkout"}
    assert policy.needs_approval({"type": "click"}, el)


def test_percent_encoded_path_is_decoded():
    assert policy.needs_approval({"type": "goto", "url": "https://shop.example.com/%63heckout"}, None)


def test_form_action_with_backslash_is_gated():
    el = {"role": "button", "tag": "button", "name": "Next", "submit": True,
          "form": {"method": "get", "action": "https://shop.example.com\\confirm", "submit_name": "Next"}}
    assert policy.needs_approval({"type": "click"}, el)


def test_navigational_link_still_free():
    el = {"role": "link", "tag": "a", "name": "View details", "href": "https://hotels.example.com/rooms/12"}
    assert policy.needs_approval({"type": "click"}, el) is None


# ---------------------------------------------------------------- press fails closed

def test_enter_with_unknown_focus_needs_approval_on_web():
    assert policy.needs_approval({"type": "press", "key": "Enter"}, None)
    assert policy.needs_approval({"type": "press", "key": " "}, None)


def test_other_keys_with_unknown_focus_are_free():
    assert policy.needs_approval({"type": "press", "key": "Tab"}, None) is None
    assert policy.needs_approval({"type": "press", "key": "ArrowDown"}, None) is None


def test_enter_in_plain_text_field_without_form_is_free():
    el = {"role": "textbox", "tag": "input", "type": "text", "name": "Search"}
    assert policy.needs_approval({"type": "press", "key": "Enter"}, el) is None


# ---------------------------------------------------------------- network guard on every request

class _Req:
    def __init__(self, url, nav):
        self.url, self._nav = url, nav

    def is_navigation_request(self):
        return self._nav


class _Route:
    def __init__(self, url, nav=False):
        self.request = _Req(url, nav)
        self.aborted = self.continued = False

    def abort(self, *_):
        self.aborted = True

    def continue_(self):
        self.continued = True


def test_subresource_to_local_network_is_blocked():
    ex = WebExecutor(start_url="https://shop.example.com/")
    for url in ("http://192.168.1.1/admin", "http://127.0.0.1:9999/x", "http://169.254.169.254/latest/meta-data"):
        r = _Route(url, nav=False)
        ex._route(r)
        assert r.aborted and not r.continued, url


def test_subresource_to_dashboard_is_blocked():
    ex = WebExecutor(start_url="http://127.0.0.1:5000/")
    r = _Route("http://127.0.0.1:8777/api/tasks/1/approve")
    ex._route(r)
    assert r.aborted


def test_subresource_to_trusted_start_host_is_allowed():
    ex = WebExecutor(start_url="http://127.0.0.1:5000/")
    r = _Route("http://127.0.0.1:5000/app.js")
    ex._route(r)
    assert r.continued and not r.aborted


def test_untrusted_start_host_does_not_open_local_network():
    ex = WebExecutor(start_url="http://192.168.1.1/", trust_start_host=False)
    assert ex.allowed_hosts == set()
    r = _Route("http://192.168.1.1/style.css")
    ex._route(r)
    assert r.aborted


def test_card_tasks_do_not_trust_their_start_host():
    from sentient import store
    from sentient.agent import runner
    from sentient.agent.workflows import create_workflow_task
    card = store.upsert_card("subscription", "sub:x", "X renews")
    tid = create_workflow_task("cancel_subscription", {"service": "X", "manage_url": "http://10.0.0.5/account"},
                               card_id=card)
    ex = runner._make_executor(store.get_task(tid))
    assert ex.trust_start_host is False and ex.allowed_hosts == set()
    own = runner._make_executor(store.get_task(create_workflow_task("fill_form", {"url": "http://10.0.0.5/form"})))
    assert own.trust_start_host is True and "10.0.0.5" in own.allowed_hosts


# ---------------------------------------------------------------- manage URLs from email

def test_manage_url_must_be_public_https():
    assert _public_https("https://www.netflix.com/YourAccount")
    for bad in ("http://www.netflix.com/YourAccount", "https://192.168.1.1/account", "https://localhost/billing",
                "https://router.local/manage", "https://[::1]/x", "https://user:pw@netflix.com/x",
                "https://netflix.com:8443/x", "https://intranet/billing"):
        assert not _public_https(bad), bad


def test_manage_url_ignores_local_links_in_email():
    text = "Manage your membership: http://192.168.0.10/cancel"
    assert _manage_url(text, "Mystery Service") is None
    text = "Manage your membership: https://www.netflix.com/YourAccount"
    assert _manage_url(text, "Netflix") == "https://www.netflix.com/YourAccount"


# ---------------------------------------------------------------- SOCKS proxy under the agent's browser

import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sentient.agent import netproxy


def _socks_connect(proxy_port: int, host: str, port: int) -> int:
    s = socket.create_connection(("127.0.0.1", proxy_port), timeout=5)
    s.sendall(b"\x05\x01\x00")
    assert s.recv(2) == b"\x05\x00"
    h = host.encode()
    s.sendall(b"\x05\x01\x00\x03" + bytes([len(h)]) + h + struct.pack("!H", port))
    rep = s.recv(10)
    s.close()
    return rep[1]


def test_decide_rules():
    assert netproxy.decide("127.0.0.1", 5000, {"127.0.0.1"})[0] == ["127.0.0.1"]
    assert netproxy.decide("localhost", 5000, {"127.0.0.1"})[0] is None
    assert netproxy.decide("192.168.1.1", 80, set())[0] is None
    assert netproxy.decide("169.254.169.254", 80, set())[0] is None
    assert netproxy.decide("127.0.0.1", 8777, {"127.0.0.1"})[1] == "Sentient's own dashboard"


def test_proxy_handshake_allows_and_refuses():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    p = netproxy.GuardProxy(lambda: {"127.0.0.1"})
    try:
        assert _socks_connect(p.port, "127.0.0.1", srv.server_address[1]) == netproxy.REP_OK
        assert _socks_connect(p.port, "localhost", srv.server_address[1]) == netproxy.REP_NOT_ALLOWED
        assert p.blocked and "localhost" in p.blocked[-1][0]
    finally:
        p.stop()
        srv.shutdown()


def test_browser_redirects_and_websockets_cannot_reach_local_network():
    """A page on the task's own host bounces an image, a fetch() and a WebSocket to another local
    server; route handlers never see those hops, the proxy must refuse them."""
    hits = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits.append((self.server.server_address[1], self.path))
            if self.path == "/":
                b = (b'<title>A</title><img src="/img"><script>fetch("/api");'
                     b'new WebSocket("ws://localhost:%d/ws")</script><p>hello</p>' % other.server_address[1])
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b)
            elif self.path in ("/img", "/api"):
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{other.server_address[1]}/secret")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()

    site = ThreadingHTTPServer(("127.0.0.1", 0), H)
    other = ThreadingHTTPServer(("127.0.0.1", 0), H)
    for s in (site, other):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    start = f"http://127.0.0.1:{site.server_address[1]}/"
    ex = WebExecutor(headless=True, start_url=start)
    try:
        try:
            ex.start(start)
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no browser: {e}")
        ex.page.wait_for_timeout(1500)
        assert "hello" in ex.observe()[0]
        assert not [h for h in hits if h[0] == other.server_address[1]]
        assert ex._proxy.blocked
    finally:
        ex.close()
        site.shutdown()
        other.shutdown()


def test_browser_launch_disables_unproxied_udp(monkeypatch):
    seen = {}

    class Ctx:
        pages = []

        def on(self, *a):
            pass

        def route(self, *a):
            pass

        def new_page(self):
            raise RuntimeError("stop here")

    class Chromium:
        def launch_persistent_context(self, profile, **kw):
            seen.update(kw)
            return Ctx()

    ex = WebExecutor(headless=True)
    ex._pw = type("PW", (), {"chromium": Chromium(), "stop": lambda self: None})()
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: type("S", (), {"start": lambda self: ex._pw})())
    try:
        ex.start(None)
    except Exception:  # noqa: BLE001 — the fake context stops the start early
        pass
    finally:
        ex.close()
    args = " ".join(seen.get("args", []))
    assert "disable_non_proxied_udp" in args and "--disable-quic" in args
    assert seen.get("proxy", {}).get("server", "").startswith("socks5://127.0.0.1:")
