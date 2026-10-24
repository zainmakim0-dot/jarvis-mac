"""Web executor: Playwright (sync API) driving Jarvis's *own* Chrome window.

- Persistent profile in home()/browser-profile (logins survive between tasks). Only one browser
  can use a profile at a time, so a second concurrent task gets a throwaway per-task profile.
- channel=settings.agent.browser_channel ("chrome"); falls back to Playwright's bundled
  Chromium, then to any Chromium in the Playwright cache.
- The virtual cursor (cursor.js) is injected with add_init_script so it survives navigation;
  every pointer action first glides the cursor to the target and waits for it.
- Observation = title, URL, numbered visible interactive elements (observe.js assigns stable
  data-jarvis-ref attributes), a bounded visible-text excerpt, and dialog/alert text.
- Dialogs: alerts are dismissed and reported. confirm()/prompt() are *never* accepted on the
  agent's own initiative: they are dismissed and the element that raised them is marked
  `confirms`, which makes the next click on it need approval; an approved action accepts them.
- New tabs / popups: the executor switches to the newest page.
- Background (settings.agent.background, the default for a visible browser): the browser is launched by
  bgchrome — never activated, its window parked off-screen, the focus handed back if it ever takes it —
  so you keep working while it does. show_window() / hide_window() ("Watch" in Jarvis › Tasks) bring it
  on-screen and park it again; they work from any thread.

All Playwright objects belong to the thread that called start(); the runner keeps each task's
executor on that task's worker thread.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from .. import config
from . import bgchrome
from .netproxy import GuardProxy
from .netguard import hosts_for, is_dashboard, url_problem
from .policy import normalize_key
from .executor import (CHECK_ROLES, ActionError, Executor, ExecutorError, compact, descriptor, format_element,
                       match_element, short_label)

log = logging.getLogger("jarvis.agent.web")

HERE = Path(__file__).resolve().parent
CURSOR_JS = (HERE / "cursor.js").read_text()
OBSERVE_JS = (HERE / "observe.js").read_text()
TEXT_LIMIT = 3000
MAX_ELEMENTS = 120
VIEWPORT = {"width": 1280, "height": 860}

_profile_lock = threading.Lock()


def _agent_settings() -> dict:
    try:
        return config.load_settings().get("agent", {})
    except Exception:  # noqa: BLE001
        return dict(config.DEFAULTS["agent"])


def _cached_chromium() -> list[str]:
    base = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / "Library/Caches/ms-playwright")
    pats = ["chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
            "chromium-*/chrome-linux*/chrome"]
    out: list[str] = []
    for p in pats:
        out += sorted(glob.glob(str(base / p)), reverse=True)
    return out


PROFILE_WORDS = ("email", "e-mail", "name", "first name", "last name", "full name", "phone", "mobile", "address",
                 "city", "zip", "postcode", "postal code", "company", "country", "birthday", "date of birth")


def cursor_label(action: dict, el: dict | None) -> str:
    t = action.get("type")
    name = ((el or {}).get("name") or (el or {}).get("placeholder") or "").strip()
    short = name if len(name) <= 40 else name[:38] + "…"
    if t == "click":
        return f"Clicking “{short}”" if short else "Clicking…"
    if t == "type":
        low = name.lower().rstrip(":* ")
        if low in PROFILE_WORDS or (len(low) < 24 and any(w in low for w in ("email", "phone"))):
            return f"Typing your {low}…"
        return f"Typing into “{short}”…" if short else "Typing…"
    if t == "select":
        return f"Choosing “{str(action.get('option'))[:40]}”"
    if t == "check":
        return f"{'Ticking' if action.get('checked', True) else 'Unticking'} “{short}”"
    if t == "press":
        return f"Pressing {action.get('key')}"
    if t == "goto":
        return f"Opening {urlparse(str(action.get('url'))).netloc or action.get('url')}"
    return t or ""


def _iso_date(text: str) -> str:
    s = str(text).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    try:
        from dateutil import parser as dp
        return dp.parse(s).date().isoformat()
    except Exception:  # noqa: BLE001
        return s


class WebExecutor(Executor):
    kind = "web"

    def __init__(self, task_id: int | None = None, headless: bool | None = None, channel: str | None = None,
                 glide_ms: int | None = None, start_url: str | None = None, trust_start_host: bool = True,
                 background: bool | None = None, launcher: str | None = None):
        s = _agent_settings()
        self.task_id = task_id
        self.headless = s.get("headless", False) if headless is None else headless
        if background is None:
            background = str(s.get("background", True)).lower() not in ("false", "0", "no", "off")
        # "cdp": bgchrome (background, never takes the focus); "playwright": Playwright's own launcher
        self.launcher = launcher or ("cdp" if background and not self.headless else "playwright")
        self.background = self.launcher == "cdp"
        self._chrome: bgchrome.LaunchedChrome | None = None
        self._browser = None
        self._bs = None                  # browser-level CDP session (worker thread)
        self._window_id: int | None = None
        self._windows: set[int] = set()  # windows already parked off-screen
        self._keeper: bgchrome.FocusKeeper | None = None
        self.watching = False
        self.channel = s.get("browser_channel", "chrome") if channel is None else channel
        self.glide_ms = s.get("cursor_glide_ms") if glide_ms is None else glide_ms  # None = distance-based
        self._pw = None
        self.ctx = None
        self.page = None
        self._owns_main_profile = False
        self._profile_dir: Path | None = None
        self._next_ref = 1
        self._elements: dict[int, dict] = {}
        self._frames: dict[int, object] = {}
        self._dialogs: list[dict] = []
        self._accept_dialogs = False
        self._acting: dict | None = None
        self._confirms: dict[str, str] = {}
        self._fields: dict[str, dict] = {}
        self._new_pages: list = []
        self._blocked: list[tuple[str, str]] = []
        # local / private hosts are only reachable when the task itself starts there (netguard)
        # ...but only for a start URL the user gave. Tasks Sidekick made from a card carry URLs taken
        # from email (a manage-subscription link), which must not open the door to the local network.
        self.trust_start_host = trust_start_host
        self.allowed_hosts: set[str] = hosts_for(start_url) if trust_start_host else set()
        self.browser_label = ""

    # ------------------------------------------------------------ lifecycle

    @property
    def browser_pid(self) -> int | None:
        return self._chrome.pid if self._chrome is not None else None

    def _deny_ports(self) -> set[int]:
        return {self._chrome.port} if self._chrome is not None else set()

    def start(self, start_url: str | None = None) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:  # pragma: no cover
            raise ExecutorError(f"Playwright isn't installed ({e})") from e
        try:
            self._pw = sync_playwright().start()
        except Exception as e:  # noqa: BLE001
            raise ExecutorError(f"Couldn't start Playwright: {e}") from e
        errors = []
        # every connection the browser makes goes through netproxy, which enforces netguard
        # (redirects, subresources, WebSockets and DNS rebinding included)
        self._proxy = GuardProxy(lambda: self.allowed_hosts,
                                 on_block=lambda where, why: self._blocked.append((where, why)),
                                 deny_loopback_ports=self._deny_ports)
        if self.launcher == "cdp":
            self._start_cdp(errors)
        else:
            self._start_playwright(errors)
        self._after_start(start_url)

    def _start_playwright(self, errors: list[str]) -> None:
        for profile in self._profiles():
            for label, kw in self._launch_options():
                try:
                    self.ctx = self._pw.chromium.launch_persistent_context(
                        str(profile), headless=bool(self.headless), viewport=VIEWPORT, accept_downloads=False,
                        args=["--no-first-run", "--no-default-browser-check", "--disable-features=Translate",
                              # UDP never goes through the SOCKS guard: no WebRTC UDP, no QUIC
                              "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                              "--webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic"],
                        proxy=self._proxy.chrome_proxy(), **kw)
                    self.browser_label = label
                    break
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{label}: {str(e).splitlines()[0][:200]}")
            if self.ctx:
                break
            self._release_profile()
        if not self.ctx:
            self._stop_pw()
            raise ExecutorError("Couldn't start a browser for the agent (" + "; ".join(errors[:4]) + ")")

    def _start_cdp(self, errors: list[str]) -> None:
        """Background launch (bgchrome): not activated, no startup window, its one window off-screen."""
        self._keeper = bgchrome.FocusKeeper()
        bundled = None
        try:
            bundled = self._pw.chromium.executable_path
        except Exception:  # noqa: BLE001
            pass
        for profile in self._profiles():
            for label, app in bgchrome.chrome_apps(self.channel, bundled, _cached_chromium()):
                try:
                    self._chrome = bgchrome.launch(app, profile, self._proxy.port, headless=bool(self.headless))
                    self._browser = self._pw.chromium.connect_over_cdp(self._chrome.endpoint, timeout=30000)
                    self.ctx = self._browser.contexts[0] if self._browser.contexts else None
                    if self.ctx is None:
                        raise RuntimeError("no browser context")
                    self._bs = self._browser.new_browser_cdp_session()
                    try:
                        self._bs.send("Browser.setDownloadBehavior", {"behavior": "deny"})
                    except Exception:  # noqa: BLE001
                        pass
                    self.page = self._new_window()
                    self.browser_label = label + " (in the background)"
                    break
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{label}: {str(e).splitlines()[0][:200]}")
                    self._end_chrome()
            if self.ctx:
                break
            self._release_profile()
        if not self.ctx:
            self._stop_pw()
            raise ExecutorError("Couldn't start a browser for the agent (" + "; ".join(errors[:4]) + ")")
        self._keep_focus()

    def _new_window(self):
        """The agent's window: created inactive (no activation) and parked off-screen."""
        bounds = bgchrome.offscreen_bounds(bgchrome.displays())
        params = {"url": "about:blank", "newWindow": True, "background": True, **bounds}
        with self.ctx.expect_page(timeout=20000) as info:
            target = self._bs.send("Target.createTarget", params)
        page = info.value
        try:
            w = self._bs.send("Browser.getWindowForTarget", {"targetId": target["targetId"]})
            self._window_id = int(w["windowId"])
            self._windows.add(self._window_id)
            got = w.get("bounds") or {}
            if got.get("left") is not None and int(got["left"]) != bounds["left"]:
                self._bs.send("Browser.setWindowBounds", {"windowId": self._window_id, "bounds": bounds})
        except Exception as e:  # noqa: BLE001  (headless has no real window)
            log.debug("window placement: %s", e)
        return page

    def _keep_focus(self) -> None:
        if self._keeper is not None and not self.watching:
            self._keeper.restore(self.browser_pid)

    def _tuck_new_windows(self) -> None:
        """Popups / new windows a page opened: park them off-screen too (unless you're watching)."""
        if self._bs is None or self.watching:
            return
        for page in list(self.ctx.pages if self.ctx else []):
            try:
                cdp = self.ctx.new_cdp_session(page)
                try:
                    wid = int(cdp.send("Browser.getWindowForTarget")["windowId"])
                finally:
                    cdp.detach()
                if wid in self._windows:
                    continue
                self._windows.add(wid)
                self._bs.send("Browser.setWindowBounds",
                              {"windowId": wid, "bounds": bgchrome.offscreen_bounds(bgchrome.displays())})
            except Exception as e:  # noqa: BLE001
                log.debug("couldn't park a new window: %s", e)

    # -- Watch (any thread)
    def show_window(self, activate: bool = True) -> bool:
        """Bring the agent's window on-screen (and to the front when activate)."""
        if self._chrome is None or self._window_id is None:
            return False
        self.watching = True
        try:
            bgchrome.cdp_call(self._chrome.port, "Browser.setWindowBounds",
                              {"windowId": self._window_id, "bounds": {"windowState": "normal"}})
            bgchrome.cdp_call(self._chrome.port, "Browser.setWindowBounds",
                              {"windowId": self._window_id, "bounds": bgchrome.onscreen_bounds(bgchrome.displays())})
        except Exception as e:  # noqa: BLE001
            log.info("couldn't show the agent's browser: %s", e)
            return False
        if activate:
            bgchrome.activate(self.browser_pid)
        return True

    def hide_window(self) -> bool:
        """Park the agent's window off-screen again (it keeps working)."""
        if self._chrome is None or self._window_id is None:
            return False
        self.watching = False
        try:
            bgchrome.cdp_call(self._chrome.port, "Browser.setWindowBounds",
                              {"windowId": self._window_id, "bounds": {"windowState": "normal"}})
            bgchrome.cdp_call(self._chrome.port, "Browser.setWindowBounds",
                              {"windowId": self._window_id, "bounds": bgchrome.offscreen_bounds(bgchrome.displays())})
            return True
        except Exception as e:  # noqa: BLE001
            log.info("couldn't park the agent's browser: %s", e)
            return False

    def _end_chrome(self) -> None:
        """Close the background browser for good (and make sure its process is gone)."""
        if self._bs is not None:
            try:
                self._bs.send("Browser.close")
            except Exception:  # noqa: BLE001
                pass
            self._bs = None
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:  # noqa: BLE001
                pass
            self._browser = None
        if self._chrome is not None:
            prof = self._chrome.profile
            end = time.monotonic() + 3
            while time.monotonic() < end and bgchrome.profile_pids(prof, main_only=False):
                time.sleep(0.1)
            bgchrome.kill_profile(prof, wait=2)
            self._chrome = None
        self.ctx = None
        self._window_id = None
        self._windows.clear()

    def _after_start(self, start_url: str | None) -> None:
        self.ctx.add_init_script(script=CURSOR_JS)
        try:
            self.ctx.route("**/*", self._route)
        except Exception as e:  # noqa: BLE001
            self.close()
            raise ExecutorError(f"Couldn't install the browser's navigation guard: {e}") from e
        self.ctx.on("page", self._on_page)
        pages = list(self.ctx.pages)
        if self.launcher == "cdp" and self.page is not None and self.page in pages:
            pages.remove(self.page)
            pages.insert(0, self.page)
        self.page = pages[0] if pages else self.ctx.new_page()
        for p in pages[1:]:  # tabs restored from a previous session of the agent's own profile
            try:
                p.close()
            except Exception:  # noqa: BLE001
                pass
        self._attach(self.page)
        self._new_pages.clear()
        if start_url:
            if self.trust_start_host:
                self.allowed_hosts |= hosts_for(start_url)
            try:
                self._goto(start_url)
            except ActionError as e:
                self.close()
                raise ExecutorError(f"Can't start the task there: {e}") from e

    def _launch_options(self):
        if self.channel:
            yield f"channel {self.channel}", {"channel": self.channel}
        yield "bundled Chromium", {}
        for exe in _cached_chromium():
            yield f"Chromium at {exe.split('/ms-playwright/')[-1][:40]}", {"executable_path": exe}

    def _profiles(self):
        """The shared persistent profile if free, else a per-task throwaway one."""
        main = config.home() / "browser-profile"
        if _profile_lock.acquire(blocking=False):
            self._owns_main_profile = True
            self._profile_dir = main
            yield main
            if self.ctx:
                return
            self._release_profile()
        tmp = config.home() / "browser-profiles" / f"task-{self.task_id or os.getpid()}-{int(time.time() * 1000)}"
        tmp.mkdir(parents=True, exist_ok=True)
        self._profile_dir = tmp
        yield tmp

    def _release_profile(self):
        if self._owns_main_profile:
            self._owns_main_profile = False
            try:
                _profile_lock.release()
            except RuntimeError:
                pass
        elif self._profile_dir and self._profile_dir.parent.name == "browser-profiles":
            shutil.rmtree(self._profile_dir, ignore_errors=True)
        self._profile_dir = None

    def _stop_pw(self):
        if self._pw:
            try:
                self._pw.stop()
            except Exception:  # noqa: BLE001
                pass
            self._pw = None

    def close(self) -> None:
        if self.launcher == "cdp":
            self._end_chrome()
        elif self.ctx:
            try:
                self.ctx.close()
            except Exception:  # noqa: BLE001
                pass
            self.ctx = None
        self._stop_pw()
        self._release_profile()
        if getattr(self, "_proxy", None) is not None:
            self._proxy.stop()
            self._proxy = None

    # ------------------------------------------------------------ pages, dialogs

    def _attach(self, page) -> None:
        page.on("dialog", self._on_dialog)

    def _on_page(self, page) -> None:
        self._attach(page)
        self._new_pages.append(page)
        self.page = page

    def _live_page(self):
        if self.page is not None and not self.page.is_closed():
            return self.page
        pages = [p for p in (self.ctx.pages if self.ctx else []) if not p.is_closed()]
        if not pages:
            if not self.ctx:
                raise ExecutorError("The browser was closed")
            if self.launcher == "cdp":
                if self._bs is None:
                    raise ExecutorError("The browser was closed")
                try:
                    self.page = self._new_window()     # inactive and off-screen, like the first one
                except Exception as e:  # noqa: BLE001
                    raise ExecutorError(f"The browser window was closed ({str(e).splitlines()[0][:120]})") from e
                self._attach(self.page)
                return self.page
            self.page = self.ctx.new_page()
        else:
            self.page = pages[-1]
        return self.page

    def _route(self, route) -> None:
        """First line of defence, for clear messages to the model: the dashboard is always
        off-limits and navigations must pass netguard.url_problem. Everything is then sent by the
        browser itself (so its cookie / CORS rules apply) through netproxy, which re-checks every
        connection — including redirect hops and requests that never reach this handler."""
        try:
            req = route.request
            url = req.url
            prob = None
            if is_dashboard(url):
                prob = "That is Jarvis's own dashboard — the agent is never allowed to open it."
            elif self._is_control_port(url):
                prob = "That is the browser's own control port — the agent is never allowed to open it."
            elif url.startswith(("http://", "https://")):
                prob = url_problem(url, self.allowed_hosts)
            if prob:
                if req.is_navigation_request():
                    self._blocked.append((url, prob))
                route.abort("blockedbyclient")
                return
            route.continue_()
        except Exception as e:  # noqa: BLE001  (page closed mid-request etc.)
            log.debug("route handler: %s", e)

    def _is_control_port(self, url: str) -> bool:
        if self._chrome is None:
            return False
        try:
            p = urlparse(url)
            port = p.port
            host = (p.hostname or "").lower()
        except ValueError:
            return False
        from .netguard import _is_loopback
        return port == self._chrome.port and (_is_loopback(host) or host in ("0.0.0.0", "[::]", "::"))

    def _guard_current(self) -> str | None:
        """If the active page ended up somewhere it may not be (blocked / error page / a redirect
        into the local network), leave it. Returns a note for the model, or None."""
        page = self._live_page()
        url = page.url
        prob = url_problem(url, self.allowed_hosts) if not url.startswith("chrome-error://") else None
        if not prob and not url.startswith("chrome-error://"):
            return None
        blocked = next((b for b in reversed(self._blocked)), None)
        what = blocked[0] if blocked and url.startswith("chrome-error://") else url
        why = prob or (blocked[1] if blocked else "the page could not be loaded")
        try:
            if page in self._new_pages and len(self.ctx.pages) > 1:
                page.close()
                self.page = None
                self._live_page()
            else:
                try:
                    page.go_back(timeout=5000)
                except Exception:  # noqa: BLE001
                    pass
                now = self._live_page().url
                if now.startswith("chrome-error://") or url_problem(now, self.allowed_hosts):
                    self._live_page().goto("about:blank", timeout=5000)
        except Exception:  # noqa: BLE001
            pass
        return f"Jarvis blocked {what}: {why}"

    def _on_dialog(self, dialog) -> None:
        kind, msg = dialog.type, dialog.message
        entry = {"type": kind, "message": msg}
        try:
            if self._accept_dialogs:
                entry["handled"] = "accepted (you approved this action)"
                dialog.accept(dialog.default_value) if kind == "prompt" else dialog.accept()
            elif kind == "beforeunload":
                entry["handled"] = "accepted (leaving the page)"
                dialog.accept()
            elif kind == "alert":
                entry["handled"] = "dismissed"
                dialog.dismiss()
            else:  # confirm / prompt: never say yes on the agent's own initiative
                entry["handled"] = "dismissed — needs the user's approval"
                dialog.dismiss()
                if self._acting:
                    self._confirms[json.dumps(self._acting, sort_keys=True)] = msg
        except Exception as e:  # noqa: BLE001
            entry["handled"] = f"could not be handled: {e}"
        self._dialogs.append(entry)

    # ------------------------------------------------------------ observe

    def observe(self) -> tuple[str, dict[int, dict]]:
        page = self._live_page()
        for attempt in range(3):
            try:
                return self._observe(page)
            except Exception as e:  # noqa: BLE001  (navigation raced the evaluation)
                if attempt == 2:
                    raise ActionError(f"Couldn't read the page: {str(e).splitlines()[0][:200]}") from e
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(0.3)
                page = self._live_page()
        raise AssertionError("unreachable")

    def _observe(self, page) -> tuple[str, dict[int, dict]]:
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:  # noqa: BLE001
            pass
        guard = self._guard_current()
        page = self._live_page()
        elements: dict[int, dict] = {}
        frames: dict[int, object] = {}
        main = page.main_frame
        res_main = None
        frame_texts = []
        alerts = []
        for frame in page.frames:
            if frame is not main:
                try:
                    if frame.is_detached():
                        continue
                    box = frame.frame_element().bounding_box()
                    if not box or box["width"] < 20 or box["height"] < 20:
                        continue
                except Exception:  # noqa: BLE001
                    continue
            left = MAX_ELEMENTS - len(elements)
            if left <= 0:
                break
            try:
                res = frame.evaluate(OBSERVE_JS, {"start": self._next_ref, "max": left,
                                                  "maxText": TEXT_LIMIT + 1000})
            except Exception:
                if frame is main:
                    raise
                continue
            self._next_ref = max(self._next_ref, int(res.get("next") or 1))
            origin = _origin(res.get("url") or "")
            for e in res.get("elements", []):
                if e.get("href"):
                    e["_href_display"] = e["href"][len(origin):] if origin and e["href"].startswith(origin) else e["href"]
                key = json.dumps(descriptor(e), sort_keys=True)
                if key in self._confirms:
                    e["confirms"] = self._confirms[key]
                if frame is not main:
                    e["frame"] = (frame.name or urlparse(frame.url).path or "iframe")[:60]
                elements[e["ref"]] = e
                frames[e["ref"]] = frame
            if res.get("alerts"):
                alerts.append(res["alerts"])
            if frame is main:
                res_main = res
            elif res.get("text"):
                frame_texts.append(f"--- inside frame {(frame.name or urlparse(frame.url).path)[:60]}:\n"
                                   + res["text"][:800])
        # nth for descriptors is computed against everything on the page
        self._elements, self._frames = elements, frames
        res_main = res_main or {}
        lines = [f"URL: {page.url}", f"TITLE: {res_main.get('title') or page.title()}"]
        if len(self.ctx.pages) > 1:
            lines.append(f"(tab {self.ctx.pages.index(page) + 1} of {len(self.ctx.pages)} — you are on the newest)")
        if guard:
            lines.append("BLOCKED: " + guard)
        self._blocked.clear()
        if alerts:
            lines.append("ALERTS ON PAGE:\n" + "\n".join(alerts)[:800])
        if self._dialogs:
            for d in self._dialogs:
                lines.append(f"DIALOG: the page showed a {d['type']} saying {json.dumps(d['message'])} — {d['handled']}.")
            self._dialogs.clear()
        text = res_main.get("text") or ""
        more = (res_main.get("text_len") or len(text)) - TEXT_LIMIT
        lines.append("PAGE TEXT:")
        lines.append(text[:TEXT_LIMIT] + (f"\n…(+{more} more characters below — scroll down to read)" if more > 0 else ""))
        for ft in frame_texts[:3]:
            lines.append(ft)
        sc = res_main.get("scroll") or {}
        if sc and sc.get("h", 0) > sc.get("vh", 0) + 40:
            pct = int(100 * (sc["y"] + sc["vh"]) / max(1, sc["h"]))
            lines.append(f"(page is scrolled to {min(pct, 100)}% — scroll down for more)" if pct < 98
                         else "(scrolled to the bottom)")
        lines.append(f"ELEMENTS ({len(elements)}{'+' if (res_main.get('total') or 0) > len(elements) else ''}):")
        for ref in sorted(elements):
            e = elements[ref]
            shown = dict(e)
            if e.get("_href_display"):
                shown["href"] = e["_href_display"]
            lines.append(format_element(shown) + (f" (in frame {e['frame']})" if e.get("frame") else ""))
        if not elements:
            lines.append("(no interactive elements found)")
        return "\n".join(lines), {r: {k: v for k, v in e.items() if k != "_href_display"} for r, e in elements.items()}

    def focused(self) -> dict | None:
        try:
            # follow focus into (same-origin) frames; a cross-origin frame stays opaque → None,
            # and the policy then treats Enter/Space as needing approval
            ref = self._live_page().evaluate("""() => {
                let a = document.activeElement;
                for (let i = 0; i < 10 && a && (a.tagName === 'IFRAME' || a.tagName === 'FRAME'); i++) {
                    let doc = null;
                    try { doc = a.contentDocument; } catch (e) { doc = null; }
                    if (!doc) return null;
                    a = doc.activeElement;
                }
                return a ? a.getAttribute('data-jarvis-ref') : null }""")
            return self._elements.get(int(ref)) if ref else None
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------ act

    def _locator(self, ref: int):
        frame = self._frames.get(ref)
        if frame is None:
            raise ActionError(f"There is no element [{ref}] on this page.")
        return frame.locator(f'[data-jarvis-ref="{ref}"]').first

    def _cursor(self, js: str, arg=None):
        try:
            return self._live_page().evaluate(js, arg)
        except Exception:  # noqa: BLE001  (purely visual; never fail an action over it)
            return None

    def _glide(self, loc, label: str) -> None:
        try:
            loc.scroll_into_view_if_needed(timeout=3000)
            box = loc.bounding_box(timeout=3000)
        except Exception:  # noqa: BLE001
            box = None
        if not box:
            self._cursor("(t) => window.__jarvisCursor && window.__jarvisCursor.say(t)", label)
            return
        x = box["x"] + min(box["width"] / 2, 60 if box["width"] > 160 else box["width"] / 2)
        y = box["y"] + box["height"] / 2
        self._cursor("([x, y, t, ms]) => window.__jarvisCursor ? window.__jarvisCursor.glide(x, y, t, ms) : false",
                     [x, y, label, self.glide_ms])

    def _settle(self, page) -> None:
        # wait_for_timeout (unlike time.sleep) lets Playwright dispatch events: popups, dialogs, navigations
        try:
            page.wait_for_timeout(250)
        except Exception:  # noqa: BLE001  (the page closed itself)
            pass
        try:
            page = self._live_page()
            page.wait_for_load_state("domcontentloaded", timeout=10000)
            page.wait_for_load_state("networkidle", timeout=1500)
        except Exception:  # noqa: BLE001
            pass

    def act(self, action: dict, element: dict | None, approved: bool = False) -> str:
        t = action.get("type")
        page = self._live_page()
        before = (page.url, len(self.ctx.pages))
        if self._keeper is not None:
            self._keeper.note(exclude=self.browser_pid)
        self._accept_dialogs = approved
        self._acting = descriptor(element) if element else None
        self._new_pages.clear()
        try:
            note = self._do(t, action, element, page)
        except ActionError:
            raise
        except Exception as e:  # noqa: BLE001  (playwright timeouts etc. → feed back to the model)
            msg = str(e).splitlines()[0][:240]
            raise ActionError(f"{t} failed: {msg}") from e
        finally:
            self._accept_dialogs = False
            self._acting = None
        self._settle(page)
        if self.background:
            self._tuck_new_windows()
            self._keep_focus()
        guard = self._guard_current()
        if guard:
            note += " " + guard + "."
        elif self._blocked:
            note += " " + " ".join(f"Jarvis blocked {u}: {why}" for u, why in self._blocked[-2:])
        self._blocked.clear()
        page = self._live_page()
        if self._new_pages and not guard:
            note += f" A new tab opened and is now active: “{page.title()[:80]}” ({page.url})."
        elif page.url != before[0]:
            try:
                note += f" The page changed to “{page.title()[:80]}” ({page.url})."
            except Exception:  # noqa: BLE001
                note += f" The page changed to {page.url}."
        for d in self._dialogs:
            note += f" The page showed a {d['type']}: {json.dumps(d['message'])} ({d['handled']})."
        self._cursor("() => window.__jarvisCursor && window.__jarvisCursor.hide(900)")
        return note

    def _do(self, t: str, action: dict, el: dict | None, page) -> str:
        if t == "goto":
            return self._goto(str(action.get("url") or ""))
        if t == "scroll":
            d = str(action.get("direction") or "down").lower()
            js = {"up": "window.scrollBy(0, -innerHeight * 0.8)", "top": "window.scrollTo(0, 0)",
                  "bottom": "window.scrollTo(0, document.documentElement.scrollHeight)"}.get(
                d, "window.scrollBy(0, innerHeight * 0.8)")
            page.evaluate(f"() => {{ {js}; }}")
            time.sleep(0.2)
            return f"Scrolled {d}."
        if t == "wait":
            s = max(0.2, min(float(action.get("seconds") or 1), 10))
            page.wait_for_timeout(s * 1000)
            return f"Waited {s:g}s."
        if t == "press" and action.get("ref") is None:
            key = normalize_key(action.get("key"))
            self._cursor("(t) => window.__jarvisCursor && window.__jarvisCursor.say(t)", f"Pressing {key}")
            page.keyboard.press(key)
            return f"Pressed {key}."

        ref = action.get("ref")
        if el is None:
            raise ActionError(f"There is no element [{ref}] on this page.")
        loc = self._locator(int(ref))
        label = cursor_label(action, el)
        role = el.get("role")
        if t == "hover":
            self._glide(loc, label)
            loc.hover(timeout=5000)
            return f"Hovered {short_label(el)}."
        if t == "click":
            self._glide(loc, label)
            self._cursor("() => window.__jarvisCursor && window.__jarvisCursor.click()")
            if el.get("via_label"):
                loc.set_checked(not el.get("checked"), force=True, timeout=8000)
            else:
                try:
                    loc.click(timeout=8000)
                except Exception as e:  # noqa: BLE001
                    if "intercepts pointer events" in str(e) or "not visible" in str(e):
                        loc.click(timeout=4000, force=True)  # an overlay covers it (cookie banner...)
                    else:
                        raise
            if role in CHECK_ROLES:  # clicking a checkbox/radio toggles it: remember for replay
                self._remember(el, "check", True if role == "radio" else not el.get("checked"))
            return f"Clicked {short_label(el)}."
        if t == "type":
            text = action.get("text")
            text = "" if text is None else str(text)
            if role not in ("textbox", "searchbox", "textarea", "combobox", "spinbutton", "slider") or el.get("tag") == "select":
                hint = " Use select for dropdowns." if role in ("select", "listbox") else (
                    " Use check for checkboxes." if role in CHECK_ROLES else "")
                raise ActionError(f"{short_label(el)} is a {role}, not a text field — you can't type into it.{hint}")
            if el.get("disabled") or el.get("readonly"):
                raise ActionError(f"{short_label(el)} is {'disabled' if el.get('disabled') else 'read-only'}.")
            if (el.get("type") or "") == "date":
                text = _iso_date(text)
            self._glide(loc, label)
            self._cursor("() => window.__jarvisCursor && window.__jarvisCursor.typing(true)")
            loc.fill(text, timeout=8000)
            self._remember(el, "type", text)
            shown = "••••••" if (el.get("type") == "password") else text
            return f"Typed {json.dumps(shown[:120])} into {short_label(el)}."
        if t == "select":
            if role not in ("select", "listbox", "combobox") or el.get("tag") != "select":
                raise ActionError(f"{short_label(el)} is a {role}, not a dropdown." +
                                  (" Use type for text fields." if role in ("textbox", "textarea") else ""))
            want = str(action.get("option") if action.get("option") is not None else action.get("value", ""))
            options = loc.evaluate("(s) => Array.from(s.options).map(o => ({label: (o.label || o.text).trim(), value: o.value}))")
            match = _pick_option(want, options)
            if not match:
                raise ActionError(f"{short_label(el)} has no option {json.dumps(want)}. Options: "
                                  + ", ".join(json.dumps(o["label"]) for o in options[:20]))
            self._glide(loc, label)
            self._cursor("() => window.__jarvisCursor && window.__jarvisCursor.click()")
            loc.select_option(value=match["value"], timeout=8000)
            self._remember(el, "select", match["value"])
            return f"Selected {json.dumps(match['label'])} in {short_label(el)}."
        if t == "check":
            if role not in CHECK_ROLES:
                raise ActionError(f"{short_label(el)} is a {role}, not a checkbox or radio button."
                                  + (" Use click for buttons." if role in ("button", "link") else ""))
            want = action.get("checked", True)
            want = not (str(want).lower() in ("false", "0", "no", "off")) if not isinstance(want, bool) else want
            self._glide(loc, label)
            self._cursor("() => window.__jarvisCursor && window.__jarvisCursor.click()")
            loc.set_checked(want, timeout=8000, force=bool(el.get("via_label")))
            self._remember(el, "check", want)
            return f"{'Ticked' if want else 'Unticked'} {short_label(el)}."
        if t == "press":
            key = normalize_key(action.get("key"))
            self._glide(loc, label)
            loc.press(key, timeout=8000)
            return f"Pressed {key} in {short_label(el)}."
        raise ActionError(f"The web browser can't do {t!r}.")

    def _goto(self, url: str) -> str:
        url = url.strip()
        if not url:
            raise ActionError("goto needs a url")
        if not re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I):
            url = "https://" + url
        prob = url_problem(url, self.allowed_hosts)
        if prob:
            raise ActionError(f"Can't open {url[:120]}: {prob}")
        page = self._live_page()
        self._cursor("(t) => window.__jarvisCursor && window.__jarvisCursor.say(t)",
                     f"Opening {urlparse(url).netloc or url}")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:  # noqa: BLE001
            if self._blocked:
                where, why = self._blocked[-1]
                self._blocked.clear()
                self._guard_current()
                raise ActionError(f"Jarvis blocked {where[:120]} (reached from {url[:120]}): {why}") from e
            raise ActionError(f"Couldn't open {url}: {str(e).splitlines()[0][:200]}") from e
        return f"Opened {url}."

    def _remember(self, el: dict, kind: str, value) -> None:
        d = descriptor(el, self._elements)
        url = self._live_page().url
        self._fields[json.dumps([url, d], sort_keys=True)] = {"url": url, "desc": d, "kind": kind, "value": value}

    # ------------------------------------------------------------ screenshots, resume

    def screenshot(self, path) -> str | None:
        try:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            self._live_page().screenshot(path=str(p), type="jpeg", quality=60, timeout=5000 if self.background else 10000)
            return str(p)
        except Exception as e:  # noqa: BLE001
            log.info("screenshot failed: %s", e)
            return None

    def current_url(self) -> str | None:
        try:
            return self._live_page().url
        except Exception:  # noqa: BLE001
            return None

    def point_at(self, el: dict, label: str) -> None:
        """Glide the cursor to `el` and show `label` (used before an approval screenshot)."""
        if el and el.get("ref") in self._frames:
            self._glide(self._locator(int(el["ref"])), label)

    def descriptor_for(self, el: dict | None) -> dict | None:
        return descriptor(el, self._elements)

    def resume_state(self) -> dict:
        try:
            url = self._live_page().url
        except Exception:  # noqa: BLE001
            url = None
        return {"executor": "web", "url": url,
                "fields": [f for f in self._fields.values() if f["url"] == url]}

    def restore(self, state: dict) -> str:
        url = (state or {}).get("url")
        if not url or url == "about:blank":
            return "Nothing to re-open."
        self._goto(url)
        _, elements = self.observe()
        done, missed = 0, 0
        for f in (state.get("fields") or []):
            el = match_element(f.get("desc"), elements)
            if not el:
                missed += 1
                continue
            try:
                kind, val = f.get("kind"), f.get("value")
                if kind == "type":
                    self._do("type", {"type": "type", "ref": el["ref"], "text": val}, el, self._live_page())
                elif kind == "select":
                    self._locator(el["ref"]).select_option(value=str(val), timeout=8000)
                    self._remember(el, "select", val)
                elif kind == "check":
                    self._locator(el["ref"]).set_checked(bool(val), timeout=8000, force=bool(el.get("via_label")))
                    self._remember(el, "check", val)
                done += 1
            except Exception:  # noqa: BLE001
                missed += 1
        note = f"Re-opened {url}" + (f" and re-entered {done} field(s)" if done else "")
        if missed:
            note += f"; {missed} field(s) could not be restored"
        return note + "."


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}" if p.scheme and p.netloc else ""


def _pick_option(want: str, options: list[dict]) -> dict | None:
    w = " ".join(str(want).lower().split())
    if not options:
        return None
    for o in options:  # exact label / value
        if o["label"].lower() == w or str(o["value"]).lower() == w:
            return o
    starts = [o for o in options if o["label"].lower().startswith(w) and w]
    if len(starts) == 1:
        return starts[0]
    contains = [o for o in options if w and (w in o["label"].lower())]
    if len(contains) == 1:
        return contains[0]
    rev = [o for o in options if o["label"] and o["label"].lower() in w and len(o["label"]) > 2]
    if len(rev) == 1:
        return rev[0]
    return (starts or contains or [None])[0]
