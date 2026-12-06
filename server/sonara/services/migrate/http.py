"""The one HTTP client for migration sources (decisions §3): ``core/outbound``'s protection against server-side request
forgery with the migration network policy, TLS verified by default and secrets kept out of errors and logs.

Policy (:func:`policy_for`):

* personal sources (ListenBrainz, Last.fm, Spotify, TIDAL; ``migration.use``) reach public addresses over https only;
* server sources (created by ``migration.manage``) may also reach private networks when
  ``migration.allow_private_networks`` (default on: the usual Navidrome, Plex or Jellyfin is on the LAN) and this
  machine when ``migration.allow_loopback`` (default off); plain http only to private or loopback addresses, never
  across the internet;
* link-local addresses (cloud metadata at 169.254.169.254), multicast, unspecified and reserved addresses are always
  refused.

Every request goes to the address that was checked (DNS can't change between check and connection), with the real
host as ``Host`` and TLS server name, so certificates are verified against the host. A source may carry its own CA
certificate (a self-signed server) or, explicitly, ``tls_verify: false`` (the UI warns). Redirects are followed at
most three times, each hop checked again, never from https to http. Errors never contain the URL's query or a secret
value (:meth:`MigrationHttp.redact`).
"""

from __future__ import annotations

import ipaddress
import json
import socket
import ssl
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

import httpx
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core import outbound
from sonara.core.logging import redact_text
from sonara.models import MigrationSource
from sonara.services.migrate.base import SourceUnreachable, settings

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
MAX_BYTES = 32 * 1024 * 1024
MAX_REDIRECTS = 3


@dataclass(frozen=True, slots=True)
class NetworkPolicy:
    allow_private: bool = False
    allow_loopback: bool = False


PUBLIC_ONLY = NetworkPolicy()


def policy_for(db: Session, source: MigrationSource) -> NetworkPolicy:
    """The network policy for a source: personal sources reach public addresses only."""
    if source.scope != "server":
        return PUBLIC_ONLY
    cfg = settings(db)
    return NetworkPolicy(allow_private=cfg.allow_private_networks, allow_loopback=cfg.allow_loopback)


def check_address(ip: IPAddress, policy: NetworkPolicy) -> None:
    """Raise :class:`SourceUnreachable` when the policy forbids ``ip``."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        if policy.allow_loopback:
            return
        raise _refused(
            "That address points at this server. An administrator can allow it in the migration settings."
        )
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise _refused("That address is on a reserved network.")
    if not ip.is_global and not policy.allow_private:
        raise _refused("That address is on a private network, which this source may not reach (only administrators' "
                       "server sources can, when the migration settings allow private networks).")  # fmt: skip


def _refused(message: str) -> SourceUnreachable:
    return SourceUnreachable(message, details={"reason": "network_policy"})


def _resolve(host: str, port: int, policy: NetworkPolicy) -> IPAddress:
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        check_address(literal, policy)
        return literal
    try:
        infos = outbound.resolver(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise SourceUnreachable(f"Couldn't resolve {host}.", details={"reason": "dns"}) from None
    addresses: list[IPAddress] = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(str(info[4][0]).split("%")[0]))
        except ValueError:
            continue
    if not addresses:
        raise SourceUnreachable(f"Couldn't resolve {host}.", details={"reason": "dns"})
    for address in addresses:
        check_address(address, policy)
    return addresses[0]


def validate_base_url(url: str, policy: NetworkPolicy, *, resolve: bool = False) -> str:
    """A source's base URL, normalized (no userinfo, query or fragment; no trailing slash). ``resolve`` also checks
    the addresses the host resolves to."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        raise _refused("Use an http:// or https:// address.")
    if not parts.hostname:
        raise _refused("The address has no host.")
    if parts.username or parts.password:
        raise _refused("Don't put a user name or password in the address; use the credential fields.")
    if parts.query or parts.fragment:
        raise _refused("The address must not contain ? or #.")
    if resolve:
        address = _resolve(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), policy)
        _check_scheme(parts.scheme, address)
    else:
        try:
            literal = ipaddress.ip_address(parts.hostname)
        except ValueError:
            literal = None
        if literal is not None:
            check_address(literal, policy)
            _check_scheme(parts.scheme, literal)
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), "", ""))


def _check_scheme(scheme: str, address: IPAddress) -> None:
    ip = (
        address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped else address
    )
    if scheme == "http" and ip.is_global:
        raise _refused("Use https:// for servers on the internet (plain http only reaches your own network).")


_CREDENTIAL_WORDS = ("auth", "token", "key", "secret", "password", "cookie", "session")


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    return (
        parts.scheme,
        (parts.hostname or "").lower(),
        parts.port or (443 if parts.scheme == "https" else 80),
    )


def _cross_origin_headers(headers: dict[str, str], source_defaults: Iterable[str]) -> dict[str, str]:
    """What may follow a redirect to another origin: never the source's own headers (they carry its API key or
    token) or anything that looks like a credential."""
    defaults = {name.lower() for name in source_defaults}
    return {name: value for name, value in headers.items()
            if name.lower() not in defaults and not any(word in name.lower() for word in _CREDENTIAL_WORDS)}  # fmt: skip


class MigrationHttp:
    """HTTP to one source under a network policy. ``secrets`` are values to remove from any error text."""

    def __init__(self, policy: NetworkPolicy, *, base_url: str | None = None, ca_pem: str | None = None,
                 verify_tls: bool = True, secrets: Iterable[str] = (), headers: dict[str, str] | None = None,
                 timeout: float = 20.0, max_bytes: int = MAX_BYTES) -> None:  # fmt: skip
        self.policy, self.base_url = policy, base_url.rstrip("/") if base_url else None
        self._secrets = tuple(s for s in secrets if s and len(s) >= 3)
        self._headers = dict(headers or {})
        self.timeout, self.max_bytes = timeout, max_bytes
        self._verify: ssl.SSLContext | bool
        if not verify_tls:
            self._verify = False
        elif ca_pem:
            self._verify = ssl.create_default_context(cadata=ca_pem)
        else:
            self._verify = True

    def redact(self, text: str) -> str:
        """``text`` without secret values and credential query parameters."""
        for secret in self._secrets:
            text = text.replace(secret, "[REDACTED]")
        return redact_text(text)

    def url(self, path_or_url: str, params: dict[str, Any] | list[tuple[str, Any]] | None = None) -> str:
        if path_or_url.startswith(("http://", "https://")):
            url = path_or_url
        elif self.base_url is None:
            raise ValueError("a relative path needs a base URL")
        else:
            url = self.base_url + "/" + path_or_url.lstrip("/")
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params, doseq=True)
        return url

    def safe_url(self, url: str) -> str:
        """The URL without its query (what errors and logs may show)."""
        parts = urlsplit(url)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))

    def _pinned(self, url: str) -> tuple[str, dict[str, str], dict[str, Any]]:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise _refused("Use an http:// or https:// address.")
        if parts.username or parts.password:
            raise _refused("Don't put a user name or password in the address.")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        address = _resolve(parts.hostname, port, self.policy)
        _check_scheme(parts.scheme, address)
        netloc = f"[{address}]" if isinstance(address, ipaddress.IPv6Address) else str(address)
        if parts.port:
            netloc += f":{parts.port}"
        target = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
        headers = {"User-Agent": f"Sonara/{__version__}",
                   "Host": parts.hostname if not parts.port else f"{parts.hostname}:{parts.port}"}  # fmt: skip
        return target, headers, ({"sni_hostname": parts.hostname} if parts.scheme == "https" else {})

    def request(self, method: str, path_or_url: str, *, params: dict[str, Any] | list[tuple[str, Any]] | None = None,
                headers: dict[str, str] | None = None, json_body: Any = None, content: bytes | None = None,
                timeout: float | None = None, max_bytes: int | None = None) -> httpx.Response:  # fmt: skip
        """Send a request (body read up to ``max_bytes``); raises :class:`SourceUnreachable` with a safe message."""
        url = self.url(path_or_url, params)
        body = json.dumps(json_body).encode() if json_body is not None else content
        limit = max_bytes or self.max_bytes
        extra = {**self._headers, **(headers or {})}
        if json_body is not None:
            extra.setdefault("Content-Type", "application/json")
        try:
            with httpx.Client(timeout=timeout or self.timeout, follow_redirects=False, verify=self._verify,
                              transport=outbound.transport) as client:  # fmt: skip
                for _ in range(MAX_REDIRECTS + 1):
                    target, base, extensions = self._pinned(url)
                    with client.stream(method, target, content=body, headers={**base, **extra},
                                       extensions=extensions) as response:  # fmt: skip
                        if response.status_code in outbound.REDIRECTS:
                            location = response.headers.get("location")
                            if not location:
                                raise SourceUnreachable("The source sent a redirect without a destination.")
                            following = urljoin(url, str(location).strip())
                            if urlsplit(url).scheme == "https" and urlsplit(following).scheme != "https":
                                raise _refused("The source redirected from https to plain http.")
                            if _origin(following) != _origin(url):
                                # another host never receives the source's credentials or a request body
                                if body is not None or method.upper() not in ("GET", "HEAD"):
                                    raise _refused("The source redirected a request to another server.")
                                extra = _cross_origin_headers(extra, self._headers)
                            url = following
                            continue
                        data = bytearray()
                        for chunk in response.iter_bytes():
                            data.extend(chunk)
                            if len(data) > limit:
                                raise SourceUnreachable(f"The source's answer is larger than {limit // (1024 * 1024)} "
                                                        "MB.", details={"reason": "too_large"})  # fmt: skip
                        kept = [(k, v) for k, v in response.headers.multi_items()
                                if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]  # fmt: skip
                        return httpx.Response(response.status_code, headers=kept, content=bytes(data),
                                              request=response.request)  # fmt: skip
                raise SourceUnreachable("The source redirected too many times.")
        except httpx.TimeoutException:
            raise SourceUnreachable(
                f"{self.safe_url(url)} didn't answer in time.", details={"reason": "timeout"}
            ) from None
        except httpx.HTTPError as exc:
            message = self.redact(f"Couldn't connect to {self.safe_url(url)} ({exc.__class__.__name__}).")
            if isinstance(exc, httpx.ConnectError) and "CERTIFICATE_VERIFY_FAILED" in str(exc):
                raise SourceUnreachable(f"{self.safe_url(url)}'s TLS certificate isn't trusted. Add its CA "
                                        "certificate to the source.", details={"reason": "tls"}) from None  # fmt: skip
            raise SourceUnreachable(message, details={"reason": "connect"}) from None

    def get_json(self, path_or_url: str, *, params: dict[str, Any] | list[tuple[str, Any]] | None = None,
                 headers: dict[str, str] | None = None, max_bytes: int | None = None) -> Any:  # fmt: skip
        """GET and parse JSON; a non-2xx status raises :class:`SourceUnreachable` (``details.status``)."""
        response = self.request("GET", path_or_url, params=params,
                                headers={"Accept": "application/json", **(headers or {})}, max_bytes=max_bytes)  # fmt: skip
        return self._json(response)

    def post_json(self, path_or_url: str, body: Any, *, headers: dict[str, str] | None = None) -> Any:
        response = self.request("POST", path_or_url, json_body=body,
                                headers={"Accept": "application/json", **(headers or {})})  # fmt: skip
        return self._json(response)

    def _json(self, response: httpx.Response) -> Any:
        if response.status_code in (401, 403):
            raise SourceUnreachable("The source refused the credentials.",
                                    details={"reason": "unauthorized", "status": response.status_code})  # fmt: skip
        if not 200 <= response.status_code < 300:
            raise SourceUnreachable(f"The source answered with HTTP {response.status_code}.",
                                    details={"reason": "http_status", "status": response.status_code})  # fmt: skip
        try:
            return response.json()
        except ValueError:
            raise SourceUnreachable(
                "The source's answer isn't JSON.", details={"reason": "malformed"}
            ) from None


def for_source(db: Session, source: MigrationSource, *, secrets: Iterable[str] = (), ca_pem: str | None = None,
               headers: dict[str, str] | None = None, timeout: float = 20.0) -> MigrationHttp:  # fmt: skip
    """A client for a source: its policy, base URL and TLS choice (``settings.tls_verify``, default true)."""
    verify = (source.settings or {}).get("tls_verify", True) is not False
    return MigrationHttp(policy_for(db, source), base_url=source.base_url, ca_pem=ca_pem, verify_tls=verify,
                         secrets=secrets, headers=headers, timeout=timeout)  # fmt: skip


__all__ = ["PUBLIC_ONLY", "MigrationHttp", "NetworkPolicy", "check_address", "for_source", "policy_for",
           "validate_base_url"]  # fmt: skip
