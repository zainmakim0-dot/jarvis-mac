"""Jarvis's browser in the background: it never takes the focus and never covers your work.

Playwright's own launcher starts Chrome as a child process with a startup window, and Chrome activates
itself when it shows that window — it jumps in front of whatever you're doing. So for background tasks
(settings.agent.background, the default) the web executor instead:

  1. remembers which app is in front (FocusKeeper),
  2. starts the agent's Chrome through Launch Services *without activating it* (`open -g -n -a`), with no
     startup window (`--no-startup-window`) and a DevTools port on 127.0.0.1 (random, read back from
     <profile>/DevToolsActivePort) — page traffic to that port is refused by the guard proxy and the
     route handler, so a page can never drive the browser,
  3. connects Playwright to it (connect_over_cdp) and creates the one window it works in with
     Target.createTarget {newWindow, background: true} — shown inactive, parked just off the left edge of
     the leftmost display, so it isn't on any screen. Chrome keeps it rendering (no occlusion / timer /
     renderer backgrounding), so clicks, typing, selects and screenshots work as usual,
  4. after the launch and after every action, gives the focus straight back if Chrome took it anyway
     (FocusKeeper.restore), unless you are watching.

"Watch" moves that window onto your screen and brings it forward (show_window) from any thread, over a
second DevTools connection (cdp_call), because Playwright's objects belong to the task's worker thread;
hiding parks it off-screen again. Everything here that touches macOS is a small function the tests fake.
"""
from __future__ import annotations

import base64
import http.client
import json
import logging
import os
import re
import shutil
import socket
import struct
import subprocess
import time
from pathlib import Path

log = logging.getLogger("jarvis.agent.bgchrome")

WINDOW_W, WINDOW_H = 1280, 960
PEEK = 2          # macOS keeps a couple of pixels of a window on a display; the rest is off every screen

# Chrome flags: the guard proxy and Playwright-like hygiene, plus "keep rendering while unseen"
BACKGROUND_FLAGS = ["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                    "--disable-background-timer-throttling"]
BASE_FLAGS = ["--no-first-run", "--no-default-browser-check", "--disable-features=Translate,MediaRouter",
              "--disable-background-networking", "--disable-component-update", "--disable-default-apps",
              "--disable-extensions", "--disable-component-extensions-with-background-pages", "--disable-sync",
              "--disable-client-side-phishing-detection", "--disable-breakpad", "--disable-hang-monitor",
              "--disable-prompt-on-repost", "--disable-popup-blocking", "--disable-search-engine-choice-screen",
              "--metrics-recording-only", "--no-service-autorun", "--password-store=basic", "--use-mock-keychain",
              "--hide-crash-restore-bubble", "--disable-session-crashed-bubble", "--force-color-profile=srgb",
              # UDP never goes through the SOCKS guard: no WebRTC UDP, no QUIC
              "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
              "--webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic"]


def chrome_args(profile: Path | str, proxy_port: int, headless: bool = False) -> list[str]:
    args = [f"--user-data-dir={profile}", "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
            "--no-startup-window", f"--proxy-server=socks5://127.0.0.1:{proxy_port}",
            "--proxy-bypass-list=<-loopback>", *BASE_FLAGS, *BACKGROUND_FLAGS]
    if headless:
        args.append("--headless=new")
    return args


# ---------------------------------------------------------------- displays and window places

def displays() -> list[tuple[float, float, float, float]]:
    """Every active display as (x, y, w, h) in global top-left coordinates (what DevTools uses)."""
    try:
        import Quartz as Q
        err, ids, n = Q.CGGetActiveDisplayList(16, None, None)
        out = []
        for d in (ids or [])[:n]:
            b = Q.CGDisplayBounds(d)
            out.append((float(b.origin.x), float(b.origin.y), float(b.size.width), float(b.size.height)))
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass
    return [(0.0, 0.0, 1440.0, 900.0)]


def offscreen_bounds(screens: list[tuple[float, float, float, float]], w: int = WINDOW_W, h: int = WINDOW_H) -> dict:
    """Just left of the leftmost display: nothing to the left of it is on any screen."""
    left = min(screens, key=lambda s: s[0])
    return {"left": int(left[0] - w + PEEK), "top": int(left[1] + 40), "width": w, "height": h}


def onscreen_bounds(screens: list[tuple[float, float, float, float]], w: int = WINDOW_W, h: int = WINDOW_H) -> dict:
    """Comfortably on the main display (the one at the origin), sized to fit it."""
    main = next((s for s in screens if s[0] == 0 and s[1] == 0), screens[0])
    ww, hh = int(min(w, main[2] - 80)), int(min(h, main[3] - 100))
    return {"left": int(main[0] + (main[2] - ww) / 2), "top": int(main[1] + 60), "width": ww, "height": hh}


# ---------------------------------------------------------------- focus

def frontmost_pid() -> int | None:
    try:
        from .screen import frontmost_pid as fp
        return fp()
    except Exception:  # noqa: BLE001
        return None


def activate(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        from AppKit import NSRunningApplication
        a = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        return bool(a is not None and a.activateWithOptions_(0))
    except Exception:  # noqa: BLE001
        return False


class FocusKeeper:
    """Remembers the app you were using and gives it the focus back if the agent's browser took it."""

    def __init__(self, front=None, activate_=None):
        self._front = front or frontmost_pid
        self._activate = activate_ or activate
        self.user_pid: int | None = None
        self.restored = 0
        self.note()

    def note(self, exclude: int | None = None) -> None:
        pid = self._front()
        if pid and pid != exclude:
            self.user_pid = pid

    def restore(self, browser_pid: int | None) -> bool:
        """If the browser is in front now, put the remembered app back in front. True if it did."""
        if not browser_pid or not self.user_pid or self.user_pid == browser_pid:
            return False
        if self._front() != browser_pid:
            return False
        ok = self._activate(self.user_pid)
        if ok:
            self.restored += 1
            log.info("the agent's browser took the focus; gave it back to pid %s", self.user_pid)
        return ok


# ---------------------------------------------------------------- launching

def app_bundle(executable: str | None) -> str | None:
    """'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' → '/Applications/Google Chrome.app'."""
    if not executable:
        return None
    m = re.match(r"^(.*?\.app)(/|$)", str(executable))
    return m.group(1) if m and Path(m.group(1)).exists() else None


def chrome_apps(channel: str | None, bundled_executable: str | None = None, cached: list[str] | None = None):
    """(label, .app path) candidates in order of preference."""
    seen = set()
    if channel in (None, "", "chrome"):
        for p in ("/Applications/Google Chrome.app", str(Path.home() / "Applications/Google Chrome.app")):
            if Path(p).exists() and p not in seen:
                seen.add(p)
                yield "Google Chrome", p
    for exe in [bundled_executable, *(cached or [])]:
        app = app_bundle(exe)
        if app and app not in seen:
            seen.add(app)
            yield f"Chromium at {Path(app).name}", app


def _ps() -> list[tuple[int, str]]:
    try:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        line = line.strip()
        pid, _, cmd = line.partition(" ")
        if pid.isdigit():
            rows.append((int(pid), cmd))
    return rows


def profile_pids(profile: Path | str, main_only: bool = True) -> list[int]:
    """Chrome processes using exactly this profile (the main browser process unless main_only=False)."""
    rx = re.compile(r"--user-data-dir=" + re.escape(str(profile)) + r"(?=\s|$)")
    return [pid for pid, cmd in _ps() if rx.search(cmd) and not (main_only and "--type=" in cmd)]


def kill_profile(profile: Path | str, wait: float = 3.0) -> None:
    """End any Chrome still using this (agent-only) profile: a leftover from a crash would otherwise get
    the new window and show it in front."""
    pids = profile_pids(profile, main_only=False)
    if not pids:
        return
    for sig in ("-TERM", "-KILL"):
        subprocess.run(["kill", sig, *map(str, pids)], capture_output=True)
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if not profile_pids(profile, main_only=False):
                return
            time.sleep(0.1)


def spawn(app: str, args: list[str]) -> None:
    """Launch Services, in the background (-g: not activated), as a new instance (-n) next to your own Chrome."""
    r = subprocess.run(["open", "-g", "-n", "-a", app, "--args", *args], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"open failed: {(r.stderr or r.stdout).strip()[:200]}")


class LaunchedChrome:
    def __init__(self, profile: Path, port: int, ws_path: str, pid: int | None):
        self.profile, self.port, self.ws_path, self.pid = profile, port, ws_path, pid

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def launch(app: str, profile: Path, proxy_port: int, headless: bool = False, timeout: float = 30.0,
           spawn_=None) -> LaunchedChrome:
    profile = Path(profile)
    profile.mkdir(parents=True, exist_ok=True)
    os.chmod(profile, 0o700)            # holds the agent's sessions and the DevToolsActivePort file
    kill_profile(profile)
    port_file = profile / "DevToolsActivePort"
    try:
        port_file.unlink()
    except FileNotFoundError:
        pass
    (spawn_ or spawn)(app, chrome_args(profile, proxy_port, headless))
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            lines = port_file.read_text().split()
            if lines and lines[0].isdigit():
                pid = next(iter(profile_pids(profile)), None)
                return LaunchedChrome(profile, int(lines[0]), lines[1] if len(lines) > 1 else "", pid)
        except FileNotFoundError:
            pass
        time.sleep(0.1)
    kill_profile(profile)
    raise RuntimeError("the browser didn't open its control port in time")


def remove_profile(profile: Path) -> None:
    shutil.rmtree(profile, ignore_errors=True)


# ---------------------------------------------------------------- a tiny DevTools client (any thread)

def cdp_call(port: int, method: str, params: dict | None = None, timeout: float = 5.0):
    """One browser-level DevTools command over its own WebSocket. Returns the result dict."""
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        conn.request("GET", "/json/version", headers={"Host": f"127.0.0.1:{port}"})
        info = json.loads(conn.getresponse().read() or b"{}")
    finally:
        conn.close()
    ws = str(info.get("webSocketDebuggerUrl") or "")
    m = re.match(r"^ws://[^/]+(/.*)$", ws)
    if not m:
        raise RuntimeError("the browser has no DevTools endpoint")
    s = socket.create_connection(("127.0.0.1", int(port)), timeout=timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET {m.group(1)} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                raise RuntimeError("DevTools closed the connection")
            buf += chunk
        head, buf = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0] + b" ":
            raise RuntimeError("DevTools refused the connection")
        _ws_send(s, json.dumps({"id": 1, "method": method, "params": params or {}}).encode())
        while True:
            msg, buf = _ws_recv(s, buf)
            if msg is None:
                continue
            data = json.loads(msg)
            if data.get("id") == 1:
                if "error" in data:
                    raise RuntimeError(str(data["error"].get("message") or data["error"]))
                return data.get("result") or {}
    finally:
        try:
            s.close()
        except OSError:
            pass


def _ws_send(s: socket.socket, payload: bytes, opcode: int = 0x1) -> None:
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 65536:
        head += bytes([0x80 | 126]) + struct.pack("!H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack("!Q", n)
    mask = os.urandom(4)
    s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def _ws_recv(s: socket.socket, buf: bytes) -> tuple[bytes | None, bytes]:
    """One complete message (None for control frames)."""
    def need(n: int) -> None:
        nonlocal buf
        while len(buf) < n:
            chunk = s.recv(65536)
            if not chunk:
                raise RuntimeError("DevTools closed the connection")
            buf += chunk
    message = b""
    while True:
        need(2)
        b0, b1 = buf[0], buf[1]
        n, off = b1 & 0x7F, 2
        if n == 126:
            need(4)
            n, off = struct.unpack("!H", buf[2:4])[0], 4
        elif n == 127:
            need(10)
            n, off = struct.unpack("!Q", buf[2:10])[0], 10
        if b1 & 0x80:
            need(off + 4)
            mask, off = buf[off:off + 4], off + 4
        else:
            mask = None
        need(off + n)
        data, buf = buf[off:off + n], buf[off + n:]
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        op = b0 & 0x0F
        if op == 0x9:                     # ping → pong
            _ws_send(s, data, 0xA)
            return None, buf
        if op in (0x8,):
            raise RuntimeError("DevTools closed the connection")
        if op == 0xA:
            return None, buf
        message += data
        if b0 & 0x80:
            return message, buf
