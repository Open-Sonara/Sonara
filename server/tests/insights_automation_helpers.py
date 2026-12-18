"""Helpers for what modules add to Insights (Phase 43, builder IG): a fake module server behind the module client, and an
installed module with ``insights_extensions``. Nothing contacts the internet: DNS and the transport are fakes, and the fake
module checks Sonara's signature on every call."""

from __future__ import annotations

import hmac
import json
import socket
from typing import Any

import httpx
import pytest
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.crypto import encrypt_secret
from sonara.models import Module, ModulePermission, User
from sonara.services.insights import extensions
from sonara.services.modules import client

MODULE_ID = "community.example.insight"
DEFAULTS: dict[str, dict[str, Any]] = {
    "metric": {"scope": "personal", "unit": "count"},
    "dimension": {},
    "widget": {"scope": "personal"},
    "report": {"scope": "personal"},
    "billing": {},
    "export": {"file": "csv"},
}

__all__ = ["MODULE_ID", "FakeInsightsModule", "extension", "install", "module", "turn_on"]


class FakeInsightsModule:
    """``answers[key]``: the answer to that extension's call: a dict, a function of the request body, bytes, a status (int)
    or an exception. ``calls``: what was asked: ``{key, path, body, user, raw}``."""

    def __init__(self) -> None:
        self.secret = "s" * 40
        self.calls: list[dict[str, Any]] = []
        self.answers: dict[str, Any] = {}

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.18.0.9", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        expected = client.signature(
            self.secret, request.headers["x-sonara-timestamp"], request.method, path, request.content
        )
        assert hmac.compare_digest(expected, request.headers["x-sonara-signature"]), "bad signature"
        assert path.startswith("/sonara/v1/insights/"), path
        key = path.split("/")[4]
        body = json.loads(request.content)
        self.calls.append({"key": key, "path": path, "body": body, "user": request.headers.get("x-sonara-user"),
                           "raw": request.content.decode()})  # fmt: skip
        answer = self.answers.get(key, {})
        if callable(answer):
            answer = answer(body)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return httpx.Response(answer, json={"error": "down"})
        if isinstance(answer, bytes):
            return httpx.Response(200, content=answer)
        return httpx.Response(200, json=answer)

    def asked(self, key: str) -> list[dict[str, Any]]:
        """The bodies of the calls of one extension."""
        return [c["body"] for c in self.calls if c["key"] == key]


@pytest.fixture
def module(monkeypatch: pytest.MonkeyPatch) -> FakeInsightsModule:
    fake = FakeInsightsModule()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    return fake


def extension(kind: str, key: str | None = None, **spec: Any) -> dict[str, Any]:
    """One entry of ``insights_extensions`` as a stored manifest has it."""
    return {"key": key or f"my_{kind}", "kind": kind, "label": f"My {kind}", **DEFAULTS[kind], **spec}


def install(
    db: Session,
    *specs: dict[str, Any],
    module_id: str = MODULE_ID,
    status: str = "enabled",
    granted: tuple[str, ...] = ("insights:extend", "statistics:read", "library:read"),
) -> Module:
    """An installed module with these extensions, as reviewing and enabling it would leave it."""
    row = Module(
        id=module_id, name="Insight", version="1.0.0", sonara_api_version="1", minimum_sonara_version="1.15.0",
        runtime="container", entrypoint="http://insight:8080", status=status, manifest={"insights_extensions": list(specs)},
        secret_encrypted=encrypt_secret("s" * 40),
    )  # fmt: skip
    db.add(row)
    db.flush()
    db.add_all(ModulePermission(module_id=module_id, permission=p, status="granted") for p in granted)
    db.commit()
    return row


def turn_on(
    db: Session, user: User, key: str, *inputs: str, module_id: str = MODULE_ID, **settings: Any
) -> None:
    """The person turns a personal extension on with these totals and settings."""
    extensions.allow(db, user, module_id, key, inputs=inputs, settings=settings)
    db.commit()
