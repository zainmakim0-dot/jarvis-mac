"""A small local website the agent tests drive: sign-up form, hotel booking, subscription
cancellation with a retention offer, an expense form, and a page with alert()/confirm().

    site = Site(); site.start(); site.url("/signup"); site.posts -> [(path, {field: value})]; site.stop()

Every POST is recorded in `site.posts` *before* anything else happens, so tests can assert that
nothing was submitted before the user approved it.
"""
from __future__ import annotations

import html
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

STYLE = """<style>
body{font-family:-apple-system,Helvetica,sans-serif;max-width:760px;margin:30px auto;padding:0 20px;color:#222}
label{display:block;margin:10px 0 4px} input,select,textarea{font-size:15px;padding:6px;width:320px}
input[type=checkbox],input[type=radio]{width:auto} button,.btn{font-size:15px;padding:8px 16px;margin-top:14px}
.card{border:1px solid #ddd;border-radius:8px;padding:12px 16px;margin:12px 0} nav a{margin-right:14px}
.offer{background:#fff7e6;border:1px solid #f0c36d;padding:14px;border-radius:8px}
</style>"""


def page(title: str, body: str) -> bytes:
    return (f"<!doctype html><html><head><meta charset=utf-8><title>{html.escape(title)}</title>{STYLE}</head>"
            f"<body><nav><a href='/'>Home</a><a href='/help'>Help</a></nav><h1>{html.escape(title)}</h1>{body}"
            "</body></html>").encode()


HOTELS = [
    {"id": "harbor", "name": "Harbor View Inn", "per_night": 189, "rating": "4.1"},
    {"id": "grand", "name": "The Grand Lisbon", "per_night": 206, "rating": "4.6"},
    {"id": "budget", "name": "Budget Stay Central", "per_night": 99, "rating": "3.2"},
]


class Site:
    def __init__(self):
        self.posts: list[tuple[str, dict]] = []
        self.bookings: dict[str, dict] = {}
        self.events: list[str] = []
        self.requests: list[tuple[str, str]] = []   # every (method, path) that reached the server
        self._srv: ThreadingHTTPServer | None = None

    # -------------------------------------------------------------- lifecycle
    def start(self) -> "Site":
        site = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _send(self, body: bytes, status=200, headers=None):
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urlparse(self.path)
                site.requests.append(("GET", u.path))
                q = {k: v[-1] for k, v in parse_qs(u.query).items()}
                body, status, headers = site.get(u.path, q)
                self._send(body, status, headers)

            def do_POST(self):
                u = urlparse(self.path)
                site.requests.append(("POST", u.path))
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n).decode()
                ctype = self.headers.get("Content-Type", "")
                if "json" in ctype:
                    form = json.loads(raw or "{}")
                else:
                    form = {k: (v if len(v) > 1 else v[0]) for k, v in parse_qs(raw, keep_blank_values=True).items()}
                site.posts.append((u.path, form))
                body, status, headers = site.post(u.path, form)
                self._send(body, status, headers)

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return self

    def stop(self):
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self._srv.server_address[1]}"

    def url(self, path: str = "/") -> str:
        return self.base + path

    def posted(self, path: str) -> list[dict]:
        return [f for p, f in self.posts if p == path]

    # -------------------------------------------------------------- pages
    def get(self, path: str, q: dict):
        if path == "/":
            return page("Fixture site", "<ul><li><a href='/signup'>Sign up</a></li><li><a href='/hotel'>Hotels</a></li>"
                                        "<li><a href='/account'>Your account</a></li><li><a href='/expenses'>Expenses</a>"
                                        "</li><li><a href='/dialogs'>Dialogs</a></li></ul>"), 200, None
        if path == "/help":
            return page("Help", "<p>Nothing to see here.</p>"), 200, None
        if path == "/signup":
            return page("Create your account", """
<p>Join the Lisbon Design Meetup community.</p>
<form method="post" action="/signup">
  <label for="fullname">Full name</label><input id="fullname" name="fullname" required>
  <label for="email">Email address</label><input id="email" name="email" type="email" placeholder="you@example.com" required>
  <label for="phone">Phone (optional)</label><input id="phone" name="phone" type="tel">
  <label for="country">Country</label>
  <select id="country" name="country"><option value="">Choose…</option><option value="us">United States</option>
    <option value="pt">Portugal</option><option value="uk">United Kingdom</option><option value="de">Germany</option></select>
  <label for="about">Tell us about yourself</label><textarea id="about" name="about" rows="3"></textarea>
  <label><input type="checkbox" name="newsletter" value="yes"> Send me the monthly newsletter</label>
  <label><input type="checkbox" name="terms" value="yes" required> I agree to the community guidelines</label>
  <button type="submit">Create account</button>
</form>"""), 200, None
        if path == "/hotel":
            return page("Find a hotel", """
<form method="get" action="/hotel/results">
  <label for="city">Destination</label><input id="city" name="city" placeholder="City">
  <label for="checkin">Check-in</label><input id="checkin" name="checkin" type="date">
  <label for="checkout">Check-out</label><input id="checkout" name="checkout" type="date">
  <label for="guests">Guests</label><select id="guests" name="guests"><option>1</option><option selected>2</option><option>3</option></select>
  <button type="submit">Search</button>
</form>"""), 200, None
        if path == "/hotel/results":
            city = html.escape(q.get("city", ""))
            ci, co = q.get("checkin", ""), q.get("checkout", "")
            if not (city and ci and co):
                return page("Find a hotel", "<p role=alert>Please enter a destination and both dates.</p>"
                                            "<p><a href='/hotel'>Back to search</a></p>"), 200, None
            cards = []
            for h in HOTELS:
                cards.append(f"""<div class="card"><h3>{h['name']}</h3><p>Rating {h['rating']} · ${h['per_night']} per night</p>
<form method="get" action="/hotel/guest"><input type="hidden" name="hotel" value="{h['id']}">
<input type="hidden" name="checkin" value="{html.escape(ci)}"><input type="hidden" name="checkout" value="{html.escape(co)}">
<button type="submit" aria-label="Select {h['name']}">Select</button></form></div>""")
            return page(f"Hotels in {city}", f"<p>{len(HOTELS)} hotels for {html.escape(ci)} → {html.escape(co)}</p>"
                        + "".join(cards)), 200, None
        if path == "/hotel/guest":
            h = next((x for x in HOTELS if x["id"] == q.get("hotel")), HOTELS[0])
            return page("Guest details", f"""<p>{h['name']} · {html.escape(q.get('checkin', ''))} → {html.escape(q.get('checkout', ''))}</p>
<form method="post" action="/hotel/guest">
  <input type="hidden" name="hotel" value="{h['id']}"><input type="hidden" name="checkin" value="{html.escape(q.get('checkin', ''))}">
  <input type="hidden" name="checkout" value="{html.escape(q.get('checkout', ''))}">
  <label for="gname">Guest full name</label><input id="gname" name="guest_name" required>
  <label for="gemail">Email</label><input id="gemail" name="guest_email" type="email" required>
  <label for="gphone">Phone number</label><input id="gphone" name="guest_phone" type="tel">
  <label for="req">Special requests</label><textarea id="req" name="requests"></textarea>
  <button type="submit">Continue</button>
</form>"""), 200, None
        if path == "/hotel/confirm":
            b = self.bookings.get(q.get("id", ""))
            if not b:
                return page("Booking expired", "<p>Start again.</p>"), 404, None
            return page("Review and confirm", f"""<div class="card"><p><b>{b['hotel']}</b></p>
<p>{b['checkin']} → {b['checkout']} · Guest: {html.escape(b['guest_name'])} ({html.escape(b['guest_email'])})</p>
<p>Total: <b>$412</b> including taxes. Free cancellation until 48h before check-in.</p></div>
<form method="post" action="/hotel/book"><input type="hidden" name="id" value="{q['id']}">
<button type="submit" id="confirm-booking">Confirm booking — $412</button></form>
<p><a href="/hotel">Change search</a></p>"""), 200, None
        if path == "/hotel/booked":
            return page("Booking confirmed", f"<p>Your booking is confirmed. Confirmation number: <b>{html.escape(q.get('code', ''))}</b>.</p>"), 200, None
        if path == "/account":
            return page("Your account", """<div class="card"><p>Plan: <b>StreamFlix Premium</b> — $15.99/month, renews on 2026-11-02.</p>
<p><a href="/account/subscription">Manage subscription</a></p></div><p><a href="/account/profile">Edit profile</a></p>"""), 200, None
        if path == "/account/profile":
            return page("Profile", "<p>Name: Ada</p>"), 200, None
        if path == "/account/subscription":
            return page("Manage subscription", """<p>StreamFlix Premium · $15.99/month · next payment 2026-11-02.</p>
<p><a href="/account/plans">Change plan</a></p><p><a href="/account/cancel">Cancel plan</a></p>"""), 200, None
        if path == "/account/plans":
            return page("Plans", "<p>Basic $7.99 · Premium $15.99</p>"), 200, None
        if path == "/account/cancel":
            return page("Before you go…", """<div class="offer"><p><b>Stay for 50% off</b> — keep Premium for $7.99/month for the next 3 months.</p>
<form method="post" action="/account/keep"><button type="submit">Keep my plan</button></form></div>
<p><a href="/account/cancel/final">No thanks, continue</a></p>"""), 200, None
        if path == "/account/cancel/final":
            return page("Cancel subscription", """<p>Your plan stays active until 2026-11-02. After that you won't be charged.</p>
<form method="post" action="/account/cancel/final">
  <label for="reason">Why are you leaving? (optional)</label>
  <select id="reason" name="reason"><option value="">Prefer not to say</option><option>Too expensive</option><option>Not using it</option></select>
  <button type="submit">Cancel subscription</button>
</form>"""), 200, None
        if path == "/account/cancelled":
            return page("Subscription cancelled", "<p>Your StreamFlix Premium subscription has been cancelled.</p>"), 200, None
        if path == "/expenses":
            rows = "".join(f"""<fieldset><legend>Line {i}</legend>
<label for="d{i}">Date {i}</label><input id="d{i}" name="date{i}" type="date">
<label for="m{i}">Merchant {i}</label><input id="m{i}" name="merchant{i}">
<label for="c{i}">Category {i}</label><select id="c{i}" name="category{i}"><option value="">—</option><option>Travel</option><option>Meals</option><option>Lodging</option><option>Other</option></select>
<label for="a{i}">Amount {i}</label><input id="a{i}" name="amount{i}" inputmode="decimal"></fieldset>""" for i in (1, 2))
            return page("Submit expenses", f"""<form method="post" action="/expenses/submit">
<label for="emp">Employee name</label><input id="emp" name="employee">
{rows}
<label for="total">Total</label><input id="total" name="total">
<button type="submit">Submit report</button></form>"""), 200, None
        if path == "/expenses/done":
            return page("Report submitted", "<p>Thanks — your report was submitted.</p>"), 200, None
        if path == "/dialogs":
            return page("Dialogs", """<p id="status">Cart: 1 item</p>
<button id="tip" onclick="alert('Tip: items ship free')">Show tip</button>
<button id="remove" onclick="if (confirm('Remove this item from your cart?')) { fetch('/dialogs/removed', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'}).then(() => { document.getElementById('status').textContent = 'Cart: empty'; }); }">Remove item</button>
<p><a href="/dialogs/popup" target="_blank">Open details in a new tab</a></p>
<iframe src="/dialogs/frame" title="Coupon" width="400" height="120"></iframe>"""), 200, None
        if path == "/link":
            to = html.escape(q.get("to", "/"), quote=True)
            return page("Links", f"""<p><a id="go" href="{to}">Go there</a></p>
<p><a id="pop" href="{to}" target="_blank">Go there in a new tab</a></p>
<button id="beacon" onclick="fetch('{to}', {{method: 'POST', body: 'x'}}).catch(() => {{}}).then(() => document.title = 'Sent')">Send beacon</button>"""), 200, None
        if path == "/redirect":
            return b"", 302, {"Location": q.get("to", "/")}
        if path == "/dialogs/popup":
            return page("Item details", "<p>Blue mug, 350ml.</p>"), 200, None
        if path == "/dialogs/frame":
            return ("<!doctype html><html><body><label for=coupon>Coupon code</label> <input id=coupon name=coupon>"
                    "<button onclick=\"document.body.dataset.applied=1\">Apply coupon</button></body></html>").encode(), 200, None
        return page("Not found", "<p>404</p>"), 404, None

    def post(self, path: str, form: dict):
        if path == "/signup":
            return page("Welcome!", f"<p>Thanks {html.escape(str(form.get('fullname', '')))}, your account is ready.</p>"), 200, None
        if path == "/hotel/guest":
            bid = secrets.token_hex(4)
            h = next((x for x in HOTELS if x["id"] == form.get("hotel")), HOTELS[0])
            self.bookings[bid] = {"hotel": h["name"], **{k: form.get(k, "") for k in
                                                          ("checkin", "checkout", "guest_name", "guest_email", "guest_phone")}}
            return b"", 303, {"Location": f"/hotel/confirm?id={bid}"}
        if path == "/hotel/book":
            self.events.append("booked")
            return b"", 303, {"Location": "/hotel/booked?code=LIS-" + form.get("id", "x").upper()}
        if path == "/account/keep":
            return page("Offer applied", "<p>You'll pay $7.99 for 3 months.</p>"), 200, None
        if path == "/account/cancel/final":
            self.events.append("cancelled")
            return b"", 303, {"Location": "/account/cancelled"}
        if path == "/expenses/submit":
            return b"", 303, {"Location": "/expenses/done"}
        if path == "/dialogs/removed":
            self.events.append("removed")
            return b"{}", 200, None
        return page("Not found", "<p>404</p>"), 404, None
