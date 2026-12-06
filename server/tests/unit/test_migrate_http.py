"""The migration HTTP client never hands a source's credentials to another server it redirects to."""

from __future__ import annotations

import socket
from typing import Any

import httpx
import pytest

from sonara.core import outbound
from sonara.services.migrate.base import SourceUnreachable
from sonara.services.migrate.http import MigrationHttp, NetworkPolicy

ADDRESSES = {"music.example.org": "93.184.216.34", "cdn.example.net": "93.184.216.35"}


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def resolve(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ADDRESSES[host], port))]

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        host = request.headers["host"]
        if host == "music.example.org" and request.url.path == "/cover":
            return httpx.Response(302, headers={"location": "https://cdn.example.net/img/1.jpg"})
        if host == "music.example.org" and request.url.path == "/moved":
            return httpx.Response(302, headers={"location": "/cover-here"})
        return httpx.Response(200, content=b"image")

    monkeypatch.setattr(outbound, "resolver", resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(handle))
    return requests


def _client() -> MigrationHttp:
    return MigrationHttp(NetworkPolicy(), base_url="https://music.example.org",
                         headers={"X-Emby-Token": "TOKEN1", "X-Plex-Client-Identifier": "sonara-1"})  # fmt: skip


def test_a_redirect_to_another_host_drops_the_source_credentials(seen: list[httpx.Request]) -> None:
    response = _client().request("GET", "/cover", headers={"Authorization": 'MediaBrowser Token="TOKEN2"',
                                                           "Accept": "image/*"})  # fmt: skip
    assert response.status_code == 200
    first, second = seen
    assert first.headers["x-emby-token"] == "TOKEN1" and "TOKEN2" in first.headers["authorization"]
    assert second.headers["host"] == "cdn.example.net"
    assert "x-emby-token" not in second.headers and "authorization" not in second.headers
    assert "x-plex-client-identifier" not in second.headers
    assert second.headers["accept"] == "image/*"
    assert "TOKEN" not in str(dict(second.headers))


def test_a_redirect_on_the_same_server_keeps_them(seen: list[httpx.Request]) -> None:
    _client().request("GET", "/moved")
    assert [r.headers.get("x-emby-token") for r in seen] == ["TOKEN1", "TOKEN1"]


def test_a_request_with_a_body_is_never_redirected_to_another_server(seen: list[httpx.Request]) -> None:
    with pytest.raises(SourceUnreachable):
        _client().request("POST", "/cover", json_body={"q": 1})
    assert len(seen) == 1
