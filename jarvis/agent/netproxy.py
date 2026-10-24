"""A per-browser SOCKS5 proxy that enforces netguard on every connection the agent's browser makes.

Route handlers only see the first hop of a request: Chromium follows redirects of images, scripts
and fetch() calls on its own, and WebSockets / DNS answers never pass through routing at all. So the
agent's Chrome is launched with `--proxy-server=socks5://127.0.0.1:<port>` (and loopback is proxied
too, `<-loopback>`), and this proxy decides per TCP connection:

  * Jarvis's own dashboard port on this Mac: always refused;
  * hosts the task itself started on (allowed_hosts()): connected as asked;
  * anything else: the name is resolved *here*, every address must be public, and the proxy then
    connects to one of those checked addresses — so a DNS answer can't change between the check
    and the connection (no rebinding).

Cookies, CORS and SameSite keep working exactly as the browser implements them, because the proxy
only relays bytes; TLS is never intercepted.
"""
from __future__ import annotations

import logging
import socket
import socketserver
import struct
import threading
from typing import Callable

from . import netguard

log = logging.getLogger(__name__)

REP_OK, REP_FAILURE, REP_NOT_ALLOWED, REP_UNREACHABLE, REP_REFUSED, REP_CMD, REP_ATYP = 0, 1, 2, 4, 5, 7, 8


def decide(host: str, port: int, allowed_hosts: set[str],
           deny_loopback_ports: set[int] | frozenset = frozenset()) -> tuple[list[str] | None, str | None]:
    """(addresses to connect to, None) or (None, reason it's refused)."""
    h = (host or "").lower().rstrip(".").strip("[]")
    if not h or not (0 < port < 65536):
        return None, "bad destination"
    dport, dhost = netguard._dashboard()
    if port == dport and (netguard._is_loopback(h) or h == dhost.rstrip(".")):
        return None, "Jarvis's own dashboard"
    ip = netguard._ip(h)
    addrs = [str(ip)] if ip is not None else netguard._resolve(h)
    if port in deny_loopback_ports:
        # by what the name resolves to (not how it's spelled), and before the allow-list
        def _local(a):
            x = netguard._ip(a.split("%", 1)[0])
            x = getattr(x, "ipv4_mapped", None) or x
            return x is None or x.is_loopback or x.is_unspecified
        if netguard._is_loopback(h) or h in ("0.0.0.0", "::") or any(_local(a) for a in addrs):
            return None, "the browser's own control port"
    if not addrs:
        return None, f"can't resolve {h}"
    if h in {a.lower().rstrip(".") for a in allowed_hosts if a}:
        return addrs, None
    for a in addrs:
        aip = netguard._ip(a.split("%", 1)[0])
        if aip is None or netguard._non_public(aip):
            return None, f"{h} is on this Mac or the local network"
    return addrs, None


class _Handler(socketserver.BaseRequestHandler):
    server: "_Server"

    def _reply(self, rep: int) -> None:
        self.request.sendall(struct.pack("!BBBB4sH", 5, rep, 0, 1, b"\0\0\0\0", 0))

    def _recv(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.request.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("client closed")
            buf += chunk
        return buf

    def handle(self) -> None:
        c = self.request
        c.settimeout(30)
        try:
            ver, nmethods = self._recv(2)
            if ver != 5:
                return
            methods = self._recv(nmethods)
            if 0 not in methods:
                c.sendall(b"\x05\xff")
                return
            c.sendall(b"\x05\x00")
            ver, cmd, _, atyp = self._recv(4)
            if atyp == 1:
                host = socket.inet_ntop(socket.AF_INET, self._recv(4))
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, self._recv(16))
            elif atyp == 3:
                raw = self._recv(self._recv(1)[0])
                try:
                    host = raw.decode("idna")   # the idna codec only supports strict errors
                except UnicodeError:
                    host = raw.decode("ascii", "replace")
            else:
                self._reply(REP_ATYP)
                return
            port = struct.unpack("!H", self._recv(2))[0]
            if cmd != 1:
                self._reply(REP_CMD)
                return
            addrs, why = decide(host, port, self.server.allowed_hosts(), self.server.deny_ports())
            if addrs is None:
                self.server.note_blocked(host, port, why or "refused")
                self._reply(REP_NOT_ALLOWED)
                return
            up = None
            for a in addrs:
                try:
                    up = socket.create_connection((a, port), timeout=15)
                    break
                except OSError:
                    up = None
            if up is None:
                self._reply(REP_UNREACHABLE)
                return
            self._reply(REP_OK)
            c.settimeout(None)
            up.settimeout(None)
            _splice(c, up)
        except (OSError, ConnectionError, ValueError, struct.error):
            pass


def _splice(a: socket.socket, b: socket.socket) -> None:
    def pump(src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s, how in ((dst, socket.SHUT_WR), (src, socket.SHUT_RD)):
                try:
                    s.shutdown(how)
                except OSError:
                    pass

    t = threading.Thread(target=pump, args=(b, a), daemon=True)
    t.start()
    pump(a, b)
    t.join(timeout=60)
    for s in (a, b):
        try:
            s.close()
        except OSError:
            pass


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, allowed_hosts: Callable[[], set[str]], on_block: Callable[[str, str], None] | None = None,
                 deny_loopback_ports: Callable[[], set[int]] | None = None):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.allowed_hosts = allowed_hosts
        self.deny_ports = deny_loopback_ports or (lambda: set())
        self.on_block = on_block
        self.blocked: list[tuple[str, str]] = []

    def note_blocked(self, host: str, port: int, why: str) -> None:
        self.blocked.append((f"{host}:{port}", why))
        del self.blocked[:-50]
        if self.on_block is not None:
            try:
                self.on_block(f"{host}:{port}", why)
            except Exception:  # noqa: BLE001
                pass
        log.info("agent proxy refused %s:%s (%s)", host, port, why)


class GuardProxy:
    """Start one per agent browser; pass `chrome_proxy()` to launch_persistent_context(proxy=...)."""

    def __init__(self, allowed_hosts: Callable[[], set[str]], on_block: Callable[[str, str], None] | None = None,
                 deny_loopback_ports: Callable[[], set[int]] | None = None):
        self._srv = _Server(allowed_hosts, on_block, deny_loopback_ports)
        self._thread = threading.Thread(target=self._srv.serve_forever, name="jarvis-agent-proxy", daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        return self._srv.server_address[1]

    @property
    def blocked(self) -> list[tuple[str, str]]:
        return self._srv.blocked

    def chrome_proxy(self) -> dict:
        # "<-loopback>" removes Chrome's implicit bypass for localhost, so this Mac is guarded too
        return {"server": f"socks5://127.0.0.1:{self.port}", "bypass": "<-loopback>"}

    def stop(self) -> None:
        try:
            self._srv.shutdown()
            self._srv.server_close()
        except OSError:
            pass
