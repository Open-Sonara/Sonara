"""Client address resolution behind trusted reverse proxies, and same-site paths to redirect to."""

from __future__ import annotations

import ipaddress

from starlette.requests import HTTPConnection

from sonara.core.config import get_settings

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    value = value.strip().strip('"')
    if value.startswith("[") and "]" in value:  # [v6]:port
        value = value[1 : value.index("]")]
    elif value.count(":") == 1:  # v4:port
        value = value.split(":", 1)[0]
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _trusted(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, networks: list[IPNetwork]) -> bool:
    return any(ip in net for net in networks)


def client_ip(conn: HTTPConnection) -> str | None:
    """Return the originating client IP.

    ``X-Forwarded-For`` is honored only when the direct peer is a trusted proxy, and the chain is
    walked right-to-left, skipping trusted hops, so a client cannot spoof its address by sending its
    own header.
    """
    networks = get_settings().trusted_networks
    peer = _parse_ip(conn.client.host) if conn.client else None
    if peer is None:
        return None
    if not _trusted(peer, networks):
        return str(peer)
    forwarded = conn.headers.get("x-forwarded-for")
    if not forwarded:
        return str(peer)
    hops = [ip for ip in (_parse_ip(part) for part in forwarded.split(",")) if ip is not None]
    for hop in reversed(hops):
        if not _trusted(hop, networks):
            return str(hop)
    return str(hops[0]) if hops else str(peer)


def client_known(conn: HTTPConnection) -> bool:
    """Whether :func:`client_ip` is the client's own address. False when the request came from a trusted proxy that
    sent no readable ``X-Forwarded-For``: the address is then the proxy's, and says nothing about where the client
    is."""
    peer = _parse_ip(conn.client.host) if conn.client else None
    if peer is None:
        return False
    if not _trusted(peer, get_settings().trusted_networks):
        return True
    forwarded = conn.headers.get("x-forwarded-for") or ""
    return any(_parse_ip(part) is not None for part in forwarded.split(","))


def request_is_https(conn: HTTPConnection) -> bool:
    if conn.url.scheme == "https":
        return True
    peer = _parse_ip(conn.client.host) if conn.client else None
    if peer is not None and _trusted(peer, get_settings().trusted_networks):
        proto = conn.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        return proto == "https"
    return False


def same_site_path(value: object, prefix: str = "/") -> str | None:
    """``value`` when it's a path on this site under ``prefix`` (``prefix`` itself, ``prefix/…`` or ``prefix?…``) that
    is safe to redirect to: no scheme or host, no backslash, no control characters, at most 500 characters. Else
    None (no open redirects)."""
    if not isinstance(value, str) or not value or len(value) > 500:
        return None
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return None
    if any(ord(ch) < 33 or ord(ch) == 127 for ch in value):
        return None
    base = prefix.rstrip("/")
    if base and not (value == base or value.startswith((f"{base}/", f"{base}?"))):
        return None
    return value
