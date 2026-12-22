"""The only way from here to a device: addresses, HTTP, UDP, TCP and certificates.

**Addresses** are entered by an administrator. A name is resolved once per connection, every address it stands for is checked,
and the checked one is used, so a name can't point somewhere else afterwards (:func:`pin`). Never reached: loopback,
link-local (also most clouds' metadata service), the other metadata services clouds are known to have, addresses that
carry another one inside (6to4, Teredo), multicast and reserved addresses. The server's other addresses on the network
aren't known here: an administrator who names one reaches the server as any device on that network would. WLED, Hue and OpenRGB are reached on private
addresses only: they have no protection worth the name on the internet. Home Assistant may be anywhere, on the internet only
over https.

**HTTP** goes through :class:`Http`: a connection that is kept open to the pinned address, no redirects, no proxy from the
environment, small answers only. Failures are :class:`~.errors.LightError` codes; what the device answered never gets into an
error.

**Certificates.** Something at home can't have a certificate from a public authority for ``192.168.1.20``. Turning the check
off, as most programs do, lets anyone in the network take the key. So a certificate that isn't trusted is shown to the
administrator as a fingerprint and pinned when they accept it (:func:`trust_only`); a Hue bridge is checked against Signify's
own authorities and by its bridge id (``adapters/hue.py``).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import re
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from sonara import __version__
from sonara.core import outbound
from sonara.services.visualizer.lights.errors import LightError

__all__ = ["Address", "Datagrams", "Http", "Pinned", "certificate_of", "connect", "fingerprint", "parse", "pin", "private_only",
           "to_pem", "trust_only"]  # fmt: skip

TIMEOUT_S = 4.0
MAX_ANSWER = 256 * 1024

# Where clouds answer questions about the machine itself, besides link-local 169.254.169.254
_METADATA = frozenset(map(ipaddress.ip_address, ("100.100.100.200", "168.63.129.16", "fd00:ec2::254")))
_TUNNELS = (ipaddress.ip_network("2002::/16"), ipaddress.ip_network("2001::/32"))  # 6to4 and Teredo

# Replaced in tests: where a checked address is really found (a stand-in on this machine).
redirect: Callable[[str, int], tuple[str, int]] | None = None

_NAME = re.compile(
    r"^(?=.{1,253}$)[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)*\.?$"
)
_NO_CHECK_TIME = 0x200000  # X509_V_FLAG_NO_CHECK_TIME, which Python has no name for

# kind -> {scheme: port when none is given}, the scheme of an address without one first
_SCHEMES: dict[str, dict[str, int]] = {
    "wled": {"http": 80},
    "home_assistant": {"http": 8123, "https": 443},
    "hue": {"https": 443},
    "openrgb": {"tcp": 6742},
}


@dataclass(frozen=True, slots=True)
class Address:
    scheme: str
    host: str
    port: int

    def __str__(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"


@dataclass(frozen=True, slots=True)
class Pinned:
    """A checked address of one connection."""

    ip: str
    port: int


def private_only(kind: str) -> bool:
    return kind != "home_assistant"


def parse(kind: str, value: str) -> Address:
    """An address as somebody typed it, for this kind of device. ValueError with a sentence."""
    schemes = _SCHEMES[kind]
    text = value.strip()
    if not text or any(c.isspace() or not c.isprintable() for c in text):
        raise ValueError("Enter an address such as 192.168.1.40.")
    if "://" not in text:
        text = f"{next(iter(schemes))}://{text}"
    try:
        parts = urlsplit(text)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("This isn't an address.") from None
    if parts.scheme not in schemes:
        raise ValueError(
            f"The address begins with {' or '.join(f'{s}://' for s in schemes)}, or is only a name or a number."
        )
    if parts.username is not None or parts.password is not None:
        raise ValueError("Don't put a user name or password in the address.")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("Only the address and its port, nothing after them.")
    if not host:
        raise ValueError("The address has no host.")
    host = host.lower()
    try:
        host = str(ipaddress.ip_address(host))
    except ValueError:
        if "%" in host or not _NAME.fullmatch(host):
            raise ValueError("This isn't a name or an address of a device.") from None
    if port == 0:
        raise ValueError("Port 0 doesn't exist.")
    return Address(parts.scheme, host, port or schemes[parts.scheme])


def _check(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, address: Address, public: bool) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_unspecified:
        raise LightError("address_loopback")
    if ip in _METADATA or any(ip in tunnel for tunnel in _TUNNELS):
        raise LightError("address_reserved")
    try:
        outbound.check_address(ip, allow_private=True)
    except outbound.UnsafeDestination:
        raise LightError("address_reserved") from None
    if ip.is_global:
        if not public:
            raise LightError("address_public")
        if address.scheme == "http":
            raise LightError("address_plain_http")


def pin(address: Address, *, public: bool) -> Pinned:
    """Resolve and check an address (asks DNS: not in an event loop). LightError ``dns`` or ``address_*``."""
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    try:
        found.append(ipaddress.ip_address(address.host))
    except ValueError:
        try:
            infos = outbound.resolver(address.host, address.port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            raise LightError("dns") from None
        for info in infos:
            with contextlib.suppress(ValueError):
                found.append(ipaddress.ip_address(str(info[4][0]).split("%")[0]))
    if not found:
        raise LightError("dns")
    for ip in found:
        _check(ip, address, public)
    # a container often has no IPv6, and these devices all speak IPv4
    chosen = next((ip for ip in found if ip.version == 4), found[0])
    if redirect is not None:
        return Pinned(*redirect(str(chosen), address.port))
    return Pinned(str(chosen), address.port)


# --- certificates ---------------------------------------------------------------------------------------------------------


def fingerprint(der: bytes) -> str:
    """SHA-256 as people compare it: ``AB:CD:…``."""
    return hashlib.sha256(der).digest().hex(":").upper()


def to_pem(der: bytes) -> str:
    return ssl.DER_cert_to_PEM_cert(der)


def trust_only(pem: str, *, name: bool = False) -> ssl.SSLContext:
    """A TLS context that accepts these certificates and what they signed, nothing else. ``name``: the certificate also has to
    be for the name that is asked for. Whether an accepted one has run out doesn't matter: it's the same device."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = name
    context.load_verify_locations(cadata=pem)
    context.verify_flags |= ssl.VerifyFlags.VERIFY_X509_PARTIAL_CHAIN | ssl.VerifyFlags(_NO_CHECK_TIME)
    return context


async def certificate_of(address: Address, pinned: Pinned) -> bytes:
    """The certificate a device shows (DER), whoever signed it. Nothing is sent to it but the handshake."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # only to look at it: nothing is said over this connection
    _, writer = await connect(pinned, context=context, name=_server_name(address.host) or "")
    try:
        channel = writer.get_extra_info("ssl_object")
        der = channel.getpeercert(binary_form=True) if channel is not None else None
        if not der:
            raise LightError("bad_answer")
        return bytes(der)
    finally:
        await _close(writer)


def _server_name(host: str) -> str | None:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    return None


def _failure(exc: BaseException, *, pinned_certificate: bool) -> LightError:
    """The code for whatever kept a connection from working."""
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLCertVerificationError):
            if cause.verify_code == 62:  # for another name
                return LightError("certificate_other")
            return LightError("certificate_changed" if pinned_certificate else "certificate_unknown")
        if isinstance(cause, ssl.SSLError):
            return LightError("wrong_device")
        if isinstance(cause, httpx.TimeoutException | TimeoutError):
            return LightError("timeout")
        cause = cause.__cause__ or cause.__context__
    return LightError("unreachable")


# --- connections ----------------------------------------------------------------------------------------------------------


async def connect(
    pinned: Pinned, *, context: ssl.SSLContext | None = None, name: str | None = None, timeout: float = TIMEOUT_S
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:  # fmt: skip
    """A TCP connection to a checked address (TLS with a ``context``)."""
    options: dict[str, Any] = {"ssl": context, "server_hostname": name or ""} if context is not None else {}
    try:
        return await asyncio.wait_for(asyncio.open_connection(pinned.ip, pinned.port, **options), timeout)
    except (OSError, TimeoutError) as exc:
        raise _failure(exc, pinned_certificate=False) from None


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(OSError, TimeoutError, ssl.SSLError):
        await asyncio.wait_for(writer.wait_closed(), 1.0)


class Datagrams(asyncio.DatagramProtocol):
    """UDP to one checked address. Sending never waits and never fails; ``refused`` says that nobody listens there."""

    def __init__(self) -> None:
        self.refused = False
        self._transport: asyncio.DatagramTransport | None = None

    @classmethod
    async def open(cls, pinned: Pinned) -> Datagrams:
        loop = asyncio.get_running_loop()
        try:
            _, protocol = await loop.create_datagram_endpoint(cls, remote_addr=(pinned.ip, pinned.port))
        except OSError:
            raise LightError("unreachable") from None
        return protocol

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.DatagramTransport)
        self._transport = transport

    def error_received(self, exc: Exception) -> None:
        self.refused = True

    def send(self, data: bytes) -> None:
        if self._transport is not None and not self._transport.is_closing():
            self._transport.sendto(data)

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()


class Http:
    """JSON over a connection that is kept open. ``context``: a pinned certificate or an authority of the device's maker;
    without one https is checked like everywhere. ``name``: what the certificate has to be for, when it isn't the host."""

    def __init__(
        self, address: Address, pinned: Pinned, *, headers: dict[str, str] | None = None,
        context: ssl.SSLContext | None = None, name: str | None = None, timeout: float = TIMEOUT_S,
    ) -> None:  # fmt: skip
        host = f"[{pinned.ip}]" if ":" in pinned.ip else pinned.ip
        self._base = f"{address.scheme}://{host}:{pinned.port}"
        shown = f"[{address.host}]" if ":" in address.host else address.host
        default = 443 if address.scheme == "https" else 80
        self._own_certificate = context is not None
        server = name or _server_name(address.host)
        self._extensions = {"sni_hostname": server or address.host} if address.scheme == "https" else {}
        self._client = httpx.AsyncClient(
            headers={"User-Agent": f"Sonara/{__version__}", "Accept": "application/json",
                     "Host": shown if address.port == default else f"{shown}:{address.port}", **(headers or {})},
            verify=context if context is not None else True, timeout=timeout, follow_redirects=False, trust_env=False,
            limits=httpx.Limits(max_connections=3, max_keepalive_connections=3, keepalive_expiry=60),
        )  # fmt: skip

    async def ask(
        self, method: str, path: str, body: Any = None, *, max_bytes: int = MAX_ANSWER, timeout: float | None = None,
    ) -> tuple[int, Any]:  # fmt: skip
        """(status, JSON or None). LightError for everything that isn't an answer: also redirects and answers that are too
        large. The caller looks at the status."""
        content = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if content is not None else None
        try:
            async with self._client.stream(
                method, self._base + path, content=content, headers=headers, extensions=dict(self._extensions),
                timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
            ) as answer:  # fmt: skip
                if answer.is_redirect:
                    raise LightError("redirected")
                data = bytearray()
                async for chunk in answer.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise LightError("too_large")
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            raise _failure(exc, pinned_certificate=self._own_certificate) from None
        try:
            return answer.status_code, json.loads(data) if data else None
        except (ValueError, RecursionError):
            return answer.status_code, None

    async def get(self, path: str, *, max_bytes: int = MAX_ANSWER) -> Any:
        """A JSON answer to a GET, or the LightError its status stands for."""
        status, data = await self.ask("GET", path, max_bytes=max_bytes)
        self.good(status)
        if data is None:
            raise LightError("bad_answer")
        return data

    @staticmethod
    def good(status: int) -> None:
        """LightError for a status that isn't a success."""
        if 200 <= status < 300:
            return
        if status in (401, 403):
            raise LightError("unauthorized")
        if status in (429, 503):
            raise LightError("overloaded")
        raise LightError("wrong_device" if status == 404 else "rejected")

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._client.aclose()
