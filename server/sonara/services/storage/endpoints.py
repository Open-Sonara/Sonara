"""Endpoint validation for storage providers (protection against server-side request forgery).

boto3 opens its own connections, so it can't use ``core.outbound``'s address pinning. Instead the endpoint is
checked when a provider is saved and again whenever a client is created (clients live at most five minutes, so a
DNS change is noticed): ``https://`` only, no user name or password, every resolved address checked. Loopback,
link-local (cloud metadata), multicast and reserved addresses are always refused; private networks only when the
``storage.allow_private_endpoints`` setting *and* the provider's ``allow_private_network`` allow them (plain http
too, then). ``SONARA_STORAGE_ALLOW_LOOPBACK`` (development and tests only) lets endpoints on 127.0.0.1 through.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.config import get_settings
from sonara.models import StorageProvider
from sonara.services.storage.base import EndpointNotAllowed, ProviderUnavailable
from sonara.services.storage.flavors import Flavor

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
MAX_PRESIGN_FETCH = 2 * 1024 * 1024


def loopback_allowed() -> bool:
    return get_settings().storage_allow_loopback


def private_allowed(db: Session, provider_allows: bool) -> bool:
    """Private-network endpoints need the global setting and the provider's own switch (callers hold
    ``storage.manage``: every route that saves a provider requires it)."""
    if not provider_allows:
        return False
    from sonara.services.storage import config

    return config.settings(db).allow_private_endpoints


def _check(ip: IPAddress, *, allow_private: bool) -> bool:
    """Raise when ``ip`` may not be contacted; returns True for a loopback address (allowed only in tests)."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        if loopback_allowed():
            return True
        raise EndpointNotAllowed("That address points at this server.")
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise EndpointNotAllowed("That address is on a reserved network.")
    if not ip.is_global and not allow_private:
        raise EndpointNotAllowed(
            "That address is on a private network. Allow private networks in the storage settings and for this "
            "provider first."
        )
    return False


def _resolve(host: str, port: int) -> list[IPAddress]:
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        return [literal]
    try:
        infos = outbound.resolver(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise EndpointNotAllowed(f"The host name {host} couldn't be resolved.") from None
    addresses: list[IPAddress] = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(str(info[4][0]).split("%")[0]))
        except ValueError:
            continue
    if not addresses:
        raise EndpointNotAllowed(f"The host name {host} couldn't be resolved.")
    return addresses


def validate(url: str, *, allow_private: bool, resolve: bool = True) -> str:
    """Check an endpoint and return it normalized (``scheme://host[:port]``). Raises :class:`EndpointNotAllowed`."""
    value = (url or "").strip()
    if len(value) > 500:
        raise EndpointNotAllowed("The endpoint address is too long.")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise EndpointNotAllowed("The endpoint isn't a valid address.") from None
    if parts.scheme not in ("https", "http"):
        raise EndpointNotAllowed("Use an https:// address.")
    if not parts.hostname:
        raise EndpointNotAllowed("The endpoint has no host.")
    if parts.username or parts.password:
        raise EndpointNotAllowed(
            "Don't put a user name or password in the endpoint; add them as credentials."
        )
    if parts.query or parts.fragment or parts.path not in ("", "/"):
        raise EndpointNotAllowed(
            "The endpoint is just the address, without a path (e.g. https://s3.example.com)."
        )
    host = parts.hostname
    if resolve:
        loopback_only = True
        for address in _resolve(host, port or (443 if parts.scheme == "https" else 80)):
            loopback_only = _check(address, allow_private=allow_private) and loopback_only
        if parts.scheme == "http" and not allow_private and not loopback_only:
            raise EndpointNotAllowed(
                "Use an https:// address (plain http only works on an allowed private network)."
            )
    elif parts.scheme == "http" and not allow_private:
        raise EndpointNotAllowed(
            "Use an https:// address (plain http only works on an allowed private network)."
        )
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc += f":{port}"
    return f"{parts.scheme}://{netloc}"


def endpoint_for(provider: StorageProvider, flavor: Flavor) -> str | None:
    """The endpoint a provider connects to: its own, or the one its flavor derives (None: AWS's default)."""
    return provider.endpoint_url or flavor.endpoint_for(
        region=provider.region, options=provider.options or {}
    )


def origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def web_origin(value: str) -> str:
    """``scheme://host[:port]`` of an address people open Sonara from (http or https, nothing after the host).

    Raises ``ValueError`` (a 422 through Pydantic) for anything else.
    """
    text = value.strip()
    parts = urlsplit(text)
    if len(text) > 300 or parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Give an address like https://music.example.com.")
    if parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("Give only the address, without a path: https://music.example.com.")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("The port isn't a number between 0 and 65535.") from None
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default = {"http": 80, "https": 443}[parts.scheme]
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None and port != default else "")


def fetcher(*, allow_private: bool, verify: Any) -> Any:
    """A function ``fetch(url, headers) -> (status, body)`` for presigned links (the connection test): the link's
    address is validated like an endpoint, redirects aren't followed, and at most 2 MiB is read."""
    import httpx

    def fetch(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
        validate(origin(url), allow_private=allow_private)
        try:
            with (
                httpx.Client(timeout=20.0, follow_redirects=False, verify=verify) as client,
                client.stream("GET", url, headers=headers) as response,
            ):
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_PRESIGN_FETCH:
                        break
                return response.status_code, bytes(body)
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(
                f"The temporary link couldn't be fetched ({type(exc).__name__})."
            ) from None

    return fetch
