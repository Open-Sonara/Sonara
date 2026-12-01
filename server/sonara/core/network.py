"""Where a client is: on one of the server's local networks, or remote (Phase 34, network-aware playback routing).

:func:`client_network` classifies the client address (``core.net.client_ip``, which honours ``X-Forwarded-For`` only
from ``SONARA_TRUSTED_PROXIES``) against the ``storage_streaming.local_networks`` setting (default: loopback, RFC 1918,
unique local IPv6 and link-local). The answer only changes *which copy* of a file is chosen and which quality
preference applies; it never grants anything, so a client that spoofs its address can at most pick another copy.
An address that can't be read counts as remote.
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from collections.abc import Iterable, Sequence
from typing import Literal

from starlette.requests import HTTPConnection

from sonara.core.net import client_ip

logger = logging.getLogger(__name__)

Network = Literal["local", "remote"]
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
DEFAULT_LOCAL_NETWORKS: tuple[str, ...] = (
    "127.0.0.0/8",  # loopback
    "::1/128",
    "10.0.0.0/8",  # RFC 1918
    "172.16.0.0/12",
    "192.168.0.0/16",
    "fc00::/7",  # unique local IPv6
    "169.254.0.0/16",  # link-local
    "fe80::/10",
)
_TTL_S = 30.0
_lock = threading.Lock()
_cached: tuple[float, tuple[IPNetwork, ...]] | None = None


def parse_networks(values: Iterable[str]) -> list[IPNetwork]:
    """CIDR strings (or single addresses) as networks; raises ``ValueError`` for anything else."""
    return [ipaddress.ip_network(str(v).strip(), strict=False) for v in values if str(v).strip()]


def classify(ip: str | None, networks: Sequence[IPNetwork]) -> Network:
    """``local`` when ``ip`` is in one of ``networks`` (an IPv4-mapped IPv6 address counts as its IPv4 address)."""
    if not ip:
        return "remote"
    try:
        address = ipaddress.ip_address(ip.strip().split("%", 1)[0])
    except ValueError:
        return "remote"
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return "local" if any(address.version == n.version and address in n for n in networks) else "remote"


def _load() -> tuple[IPNetwork, ...]:
    try:
        from sonara.db.session import session_scope
        from sonara.services.settings import StreamingSettings, get_group

        with session_scope() as db:
            return tuple(parse_networks(get_group(db, "storage_streaming", StreamingSettings).local_networks))
    except Exception:  # the database is unreachable: the defaults, never an error on the stream path
        logger.warning("local networks setting not read; using the defaults", exc_info=True)
        return tuple(parse_networks(DEFAULT_LOCAL_NETWORKS))


def local_networks() -> tuple[IPNetwork, ...]:
    """The configured local networks (read at most every 30 s per process)."""
    global _cached
    with _lock:
        if _cached is not None and time.monotonic() - _cached[0] < _TTL_S:
            return _cached[1]
    value = _load()
    with _lock:
        _cached = (time.monotonic(), value)
    return value


def invalidate() -> None:
    global _cached
    with _lock:
        _cached = None


def client_network(request: HTTPConnection, *, networks: Sequence[IPNetwork] | None = None) -> Network:
    """``local`` or ``remote`` for the client of ``request`` (see the module docstring)."""
    return classify(client_ip(request), local_networks() if networks is None else networks)


__all__ = [
    "DEFAULT_LOCAL_NETWORKS",
    "Network",
    "classify",
    "client_network",
    "invalidate",
    "local_networks",
    "parse_networks",
]
