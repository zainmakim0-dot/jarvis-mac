"""Where the agent's browser may go.

- Only http/https pages (and about:blank). file:, javascript:, data:, blob:, chrome:,
  view-source:, ftp: ... are refused.
- Sentient's own dashboard (loopback host on settings.server.port, or settings.server.host on
  that port) is ALWAYS refused — for navigations and for any request the page makes — so the agent
  can never reach its own approval UI / API.
- Loopback, private, link-local and other non-public hosts (hostnames are resolved) are refused
  unless the task itself starts on that same host (a task the user pointed at their router or a
  local dev site is fine; a public page can't steer the agent into the local network).

Limitation: the check resolves names at decision time; a hostile DNS server could still rebind
between the check and the browser's own lookup.
"""
from __future__ import annotations

import ipaddress
import socket
import threading
from urllib.parse import urlparse

from .. import config

LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
_dns_cache: dict[str, list[str]] = {}
_dns_lock = threading.Lock()


def _host_of(url: str) -> tuple[str, str, int | None]:
    p = urlparse(url)
    host = (p.hostname or "").lower().rstrip(".")
    try:
        port = p.port
    except ValueError:
        port = -1
    if port is None and p.scheme.lower() in ("http", "https"):
        port = 443 if p.scheme.lower() == "https" else 80
    return p.scheme.lower(), host, port


def _ip(host: str):
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def _resolve(host: str) -> list[str]:
    with _dns_lock:
        if host in _dns_cache:
            return _dns_cache[host]
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        addrs = sorted({i[4][0] for i in infos})
    except (OSError, UnicodeError):
        addrs = []
    with _dns_lock:
        _dns_cache[host] = addrs
    return addrs


def _addrs(host: str) -> list:
    ip = _ip(host)
    if ip is not None:
        return [ip]
    out = []
    for a in _resolve(host):
        ip = _ip(a.split("%", 1)[0])
        if ip is not None:
            out.append(ip)
    return out


def _non_public(ip) -> bool:
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
            or ip.is_unspecified or not ip.is_global)


def _is_loopback(host: str) -> bool:
    if host in LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    ips = _addrs(host)
    return bool(ips) and any((getattr(i, "ipv4_mapped", None) or i).is_loopback
                             or (getattr(i, "ipv4_mapped", None) or i).is_unspecified for i in ips)


def _dashboard() -> tuple[int, str]:
    try:
        srv = config.load_settings().get("server", {})
        return int(srv.get("port", 8777)), str(srv.get("host", "127.0.0.1")).lower()
    except Exception:  # noqa: BLE001
        return 8777, "127.0.0.1"


def is_dashboard(url: str) -> bool:
    scheme, host, port = _host_of(url)
    if scheme not in ("http", "https", "ws", "wss"):
        return False
    if port is None and scheme in ("ws", "wss"):
        port = 443 if scheme == "wss" else 80
    dport, dhost = _dashboard()
    if port != dport:
        return False
    return _is_loopback(host) or host == dhost.rstrip(".")


def url_problem(url: str, allowed_hosts: set[str] | frozenset = frozenset()) -> str | None:
    """None if the agent may open `url`, else a message for the model."""
    u = (url or "").strip()
    if u in ("about:blank", ""):
        return None if u else "That address is empty."
    scheme, host, port = _host_of(u)
    if scheme not in ("http", "https"):
        return (f"Sentient's browser only opens http(s) web pages; “{scheme}:” addresses are blocked."
                if scheme else "That isn't a full web address (it needs http:// or https://).")
    if not host:
        return "That address has no host."
    if port == -1:
        return "That address has an invalid port."
    if is_dashboard(u):
        return "That is Sentient's own dashboard — the agent is never allowed to open it."
    allowed = {h.lower().rstrip(".") for h in allowed_hosts if h}
    if host in allowed:
        return None
    ips = _addrs(host)
    if _is_loopback(host) or any(_non_public(i) for i in ips):
        return (f"{host} is on this Mac or the local network; the agent only goes there when the task itself "
                "starts on that address.")
    return None


def hosts_for(*urls: str | None) -> set[str]:
    out = set()
    for u in urls:
        if u:
            _, h, _ = _host_of(u if "://" in u else "https://" + u)
            if h:
                out.add(h)
    return out
