"""Outbound requests: compressed answers read with a size limit decode once."""

from __future__ import annotations

import gzip
import json
import socket
from typing import Any

import httpx
import pytest

from sonara.core import outbound


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = gzip.compress(json.dumps({"registry_version": 1, "modules": []}).encode())
        return httpx.Response(
            200, content=body, headers={"Content-Encoding": "gzip", "Content-Type": "application/json"}
        )

    def resolve(host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(outbound, "resolver", resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(handle))
    return seen


def test_gzip_answers_with_a_size_limit(server: list[httpx.Request]) -> None:
    response = outbound.send("GET", "https://raw.example.org/registry.json", max_bytes=10_000)
    assert response.json() == {"registry_version": 1, "modules": []}
    assert "content-encoding" not in response.headers
    plain = outbound.send("GET", "https://raw.example.org/registry.json")
    assert plain.json() == {"registry_version": 1, "modules": []}


def test_the_limit_applies_to_the_decoded_size(server: list[httpx.Request]) -> None:
    with pytest.raises(outbound.UnsafeDestination):
        outbound.send("GET", "https://raw.example.org/registry.json", max_bytes=10)
