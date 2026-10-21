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


class _Resp:
    def __init__(self, status, location=None):
        self.status, self.headers = status, ({"location": location} if location else {})


class _FetchRoute(_Route):
    def __init__(self, url, resp, nav=False):
        super().__init__(url, nav)
        self.resp, self.fulfilled = resp, False

    def fetch(self, **_):
        return self.resp

    def fulfill(self, **_):
        self.fulfilled = True


def test_subresource_redirect_into_local_network_is_blocked():
    ex = WebExecutor(start_url="https://shop.example.com/")
    r = _FetchRoute("https://cdn.example.com/x.js", _Resp(302, "http://192.168.1.1/admin"))
    ex._route(r)
    assert r.aborted and not r.fulfilled


def test_subresource_normal_response_is_passed_through():
    ex = WebExecutor(start_url="https://shop.example.com/")
    r = _FetchRoute("https://cdn.example.com/x.js", _Resp(200))
    ex._route(r)
    assert r.fulfilled and not r.aborted
