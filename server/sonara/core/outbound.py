"""Outbound HTTP to user-supplied addresses (webhooks, feeds, downloads), with protection against server-side request
forgery.

* The host name is resolved once and every address is checked: loopback, link-local (including cloud
  metadata at 169.254.169.254), multicast, unspecified and reserved addresses are always refused; private
  networks only when the operator allows them.
* The request is sent to the address that was checked (so DNS can't be switched between the check and the
  connection), with the original host in the ``Host`` header and as the TLS server name, so certificates
  are still verified against the real host.
* Redirects are never followed by :func:`send`; :func:`fetch` and :func:`download` follow a few, checking every
  hop's address the same way.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import socket
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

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


def _pinned(url: str, *, allow_private: bool, allow_http: bool) -> tuple[str, dict[str, str], dict[str, Any]]:
    """The URL rewritten to the checked address, with the Host header and TLS server name of the real host."""
    validate_url(url, allow_private=allow_private, allow_http=allow_http)
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    address = resolve(host, port, allow_private=allow_private)
    netloc = f"[{address}]" if isinstance(address, ipaddress.IPv6Address) else str(address)
    if parts.port:
        netloc += f":{parts.port}"
    target = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
    headers = {
        "User-Agent": f"Sonara/{__version__}",
        "Host": host if not parts.port else f"{host}:{parts.port}",
    }
    return target, headers, ({"sni_hostname": host} if parts.scheme == "https" else {})


REDIRECTS = (301, 302, 303, 307, 308)


def _next_hop(current: str, response: httpx.Response) -> str:
    location = response.headers.get("location")
    if not location:
        raise UnsafeDestination("A redirect without a destination.")
    return urljoin(current, str(location).strip())


def fetch(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    allow_private: bool = False,
    allow_http: bool = True,
    timeout: float = 20.0,
    max_bytes: int = 10 * 1024 * 1024,
    max_redirects: int = 5,
) -> tuple[str, httpx.Response]:
    """GET ``url`` following up to ``max_redirects`` redirects (each hop checked); returns (final URL, response)."""
    current = url.split("#", 1)[0]
    for _ in range(max_redirects + 1):
        response = send("GET", current, headers=headers, allow_private=allow_private, allow_http=allow_http,
                        timeout=timeout, max_bytes=max_bytes)  # fmt: skip
        if response.status_code not in REDIRECTS:
            return current, response
        current = _next_hop(current, response)
    raise UnsafeDestination("Too many redirects.")


def download(
    url: str,
    target: Path,
    *,
    max_bytes: int,
    progress: Callable[[int, int | None], bool] | None = None,
    allow_private: bool = False,
    allow_http: bool = True,
    timeout: float = 60.0,
    max_redirects: int = 8,
    headers: dict[str, str] | None = None,
) -> tuple[str, str | None]:
    """Stream ``url`` into ``target`` (redirects followed and checked). Returns (final URL, content type).

    ``progress(done, total)`` returning False stops the download (``InterruptedError``). HTTP errors raise
    ``httpx.HTTPStatusError``; a body larger than ``max_bytes`` raises :class:`UnsafeDestination`. ``headers``
    (e.g. an API token) are sent only to the original host, never to another host a redirect leads to.
    """
    current = url.split("#", 1)[0]
    origin = urlsplit(current).hostname
    temp = target.with_name(f".{target.name}.partial")
    for _ in range(max_redirects + 1):
        pinned, request_headers, extensions = _pinned(
            current, allow_private=allow_private, allow_http=allow_http
        )
        if headers and urlsplit(current).hostname == origin:
            request_headers = {**request_headers, **headers}
        with (
            httpx.Client(timeout=timeout, follow_redirects=False, transport=transport) as client,
            client.stream("GET", pinned, headers=request_headers, extensions=extensions) as stream,
        ):
            if stream.status_code in REDIRECTS:
                current = _next_hop(current, stream)
                continue
            stream.raise_for_status()
            length = stream.headers.get("content-length")
            total = int(length) if length and length.isdigit() else None
            if total is not None and total > max_bytes:
                raise UnsafeDestination(f"The file is larger than {max_bytes} bytes.")
            done = 0
            try:
                with temp.open("wb") as out:
                    for chunk in stream.iter_bytes():
                        done += len(chunk)
                        if done > max_bytes:
                            raise UnsafeDestination(f"The file is larger than {max_bytes} bytes.")
                        out.write(chunk)
                        if progress is not None and not progress(done, total):
                            raise InterruptedError("cancelled")
                os.replace(temp, target)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    temp.unlink()
            return current, stream.headers.get("content-type")
    raise UnsafeDestination("Too many redirects.")


def send(
    method: str,
    url: str,
    *,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
    allow_private: bool = False,
    allow_http: bool = False,
    timeout: float | httpx.Timeout = 10.0,
    max_bytes: int | None = None,
) -> httpx.Response:
    """Send a request to ``url`` through the checked address (see the module docstring).

    With ``max_bytes`` the response body is read up to that size; larger responses raise ``UnsafeDestination``.
    """
    target, base_headers, extensions = _pinned(url, allow_private=allow_private, allow_http=allow_http)
    request_headers = {
        **base_headers,
        **({"Content-Type": "application/json"} if content is not None else {}),
        **(headers or {}),
    }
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


class Stream:
    """A response whose body hasn't been read yet (:func:`stream`). Iterate :meth:`iter_bytes` (or :meth:`read` a
    small body), then :meth:`close`, which also closes the connection."""

    def __init__(self, client: httpx.Client, response: httpx.Response) -> None:
        self._client, self.response = client, response
        self.status_code = response.status_code
        self.headers = response.headers

    def iter_bytes(self, chunk_size: int | None = None) -> Iterator[bytes]:
        return self.response.iter_bytes(chunk_size)

    def read(self, max_bytes: int) -> bytes:
        """The whole body, up to ``max_bytes`` (larger bodies raise :class:`UnsafeDestination`)."""
        body = bytearray()
        for chunk in self.response.iter_bytes():
            body.extend(chunk)
            if len(body) > max_bytes:
                raise UnsafeDestination(f"The response is larger than {max_bytes} bytes.")
        return bytes(body)

    def close(self) -> None:
        try:
            self.response.close()
        finally:
            self._client.close()


def stream(
    method: str,
    url: str,
    *,
    content: bytes | Iterable[bytes] | None = None,
    headers: dict[str, str] | None = None,
    allow_private: bool = False,
    allow_http: bool = False,
    timeout: float | httpx.Timeout = 10.0,
) -> Stream:
    """Send a request through the checked address (like :func:`send`) and return before reading the answer: large
    bodies (media) are streamed in both directions. ``content`` may be an iterable of chunks (sent as they come;
    give ``Content-Length`` in ``headers`` to avoid chunked encoding). The caller closes the :class:`Stream`."""
    target, base_headers, extensions = _pinned(url, allow_private=allow_private, allow_http=allow_http)
    client = httpx.Client(timeout=timeout, follow_redirects=False, transport=transport)
    try:
        request = client.build_request(method, target, content=content, headers={**base_headers, **(headers or {})},
                                       extensions=extensions)  # fmt: skip
        response = client.send(request, stream=True)
    except BaseException:
        client.close()
        raise
    return Stream(client, response)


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
