"""Outbound HTTP to user-supplied addresses (webhooks), with protection against server-side request forgery.

* The host name is resolved once and every address is checked: loopback, link-local (including cloud
  metadata at 169.254.169.254), multicast, unspecified and reserved addresses are always refused; private
  networks only when the operator allows them.
* The request is sent to the address that was checked (so DNS can't be switched between the check and the
  connection), with the original host in the ``Host`` header and as the TLS server name, so certificates
  are still verified against the real host.
* Redirects are never followed.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from sonara import __version__

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Replaced in tests.
resolver: Callable[..., list[Any]] = socket.getaddrinfo
transport: httpx.BaseTransport | None = None


class UnsafeDestination(Exception):
    """The address may not be contacted (bad scheme, unresolvable, or a forbidden network)."""


def check_address(ip: IPAddress, *, allow_private: bool) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise UnsafeDestination("That address points at this server or a reserved network.")
    if not ip.is_global and not allow_private:
        raise UnsafeDestination(
            "That address is on a private network. An administrator can allow private networks for webhooks."
        )


def resolve(host: str, port: int, *, allow_private: bool) -> IPAddress:
    """Resolve ``host`` and return the first address, after checking every address it resolves to."""
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        check_address(literal, allow_private=allow_private)
        return literal
    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise UnsafeDestination(f"Couldn't resolve {host}.") from exc
    addresses = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(info[4][0].split("%")[0]))
        except ValueError:
            continue
    if not addresses:
        raise UnsafeDestination(f"Couldn't resolve {host}.")
    for address in addresses:
        check_address(address, allow_private=allow_private)
    return addresses[0]


def validate_url(url: str, *, allow_private: bool, allow_http: bool = False) -> None:
    """Check the shape of a URL without contacting it (scheme, host, no credentials)."""
    parts = urlsplit(url)
    if parts.scheme not in (("https", "http") if allow_http else ("https",)):
        raise UnsafeDestination(
            "Use an https:// address." if not allow_http else "Use an http(s):// address."
        )
    if not parts.hostname:
        raise UnsafeDestination("The address has no host.")
    if parts.username or parts.password:
        raise UnsafeDestination("Don't put a user name or password in the address.")
    try:
        literal = ipaddress.ip_address(parts.hostname)
    except ValueError:
        literal = None
    if literal is not None:
        check_address(literal, allow_private=allow_private)


def send(
    method: str,
    url: str,
    *,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
    allow_private: bool = False,
    allow_http: bool = False,
    timeout: float = 10.0,
    max_bytes: int | None = None,
) -> httpx.Response:
    """Send a request to ``url`` through the checked address (see the module docstring).

    With ``max_bytes`` the response body is read up to that size; larger responses raise ``UnsafeDestination``.
    """
    validate_url(url, allow_private=allow_private, allow_http=allow_http)
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    address = resolve(host, port, allow_private=allow_private)
    netloc = f"[{address}]" if isinstance(address, ipaddress.IPv6Address) else str(address)
    if parts.port:
        netloc += f":{parts.port}"
    target = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
    request_headers = {
        "User-Agent": f"Sonara/{__version__}",
        "Host": host if not parts.port else f"{host}:{parts.port}",
        **({"Content-Type": "application/json"} if content is not None else {}),
        **(headers or {}),
    }
    extensions = {"sni_hostname": host} if parts.scheme == "https" else {}
    with httpx.Client(timeout=timeout, follow_redirects=False, transport=transport) as client:
        if max_bytes is None:
            return client.request(
                method, target, content=content, headers=request_headers, extensions=extensions
            )
        with client.stream(
            method, target, content=content, headers=request_headers, extensions=extensions
        ) as stream:
            body = bytearray()
            for chunk in stream.iter_bytes():
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise UnsafeDestination(f"The response is larger than {max_bytes} bytes.")
            # The body is already decoded (gzip, br…): drop the headers that describe the encoded form.
            kept = [(k, v) for k, v in stream.headers.multi_items()
                    if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]  # fmt: skip
            return httpx.Response(
                stream.status_code, headers=kept, content=bytes(body), request=stream.request
            )


def post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
    allow_private: bool = False,
    allow_http: bool = False,
    timeout: float = 10.0,
) -> httpx.Response:
    """POST JSON to ``url`` through the checked address. Raises :class:`UnsafeDestination` or ``httpx`` errors."""
    import json

    body = content if content is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return send("POST", url, content=body, headers=headers, allow_private=allow_private, allow_http=allow_http,
                timeout=timeout)  # fmt: skip
