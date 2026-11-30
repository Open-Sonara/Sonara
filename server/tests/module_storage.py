"""Test helpers for module storage adapters: a fake module that serves the storage protocol over a dict (a real HTTP
server on 127.0.0.1, in a thread, checking Sonara's signatures), and the plumbing that lets Sonara reach it.

Sonara's outbound calls refuse loopback addresses, so the module is registered as ``http://storage-module:8080``:
the fake resolver maps that name to a private address and :class:`LoopbackTransport` connects that address to the
server's real port.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

from sonara.core import outbound
from tests.helpers import ApiClient

MODULE_ID = "community.example.disk"
MODULE_HOST, MODULE_ADDRESS, MODULE_PORT = "storage-module", "172.18.0.9", 8080
SECRET = "module-secret-0123456789-abcdefghijklmnop"
PASSWORD = "correct-horse-battery-staple"
FLAVOR = f"{MODULE_ID}:disk"
PREFIX = "/sonara/v1"
CAPABILITIES = ["list", "head", "read", "range_read", "write", "delete", "server_side_copy", "usage"]


def manifest(*, module_id: str = MODULE_ID, host: str = MODULE_HOST, max_object_mb: int = 5,
             capabilities: list[str] | None = None) -> dict[str, Any]:  # fmt: skip
    return {
        "id": module_id, "name": "Example Disk", "version": "1.0.0", "description": "Keeps media on a disk.",
        "sonara_api_version": "1", "minimum_sonara_version": "0.1.0", "runtime": "container",
        "entrypoint": f"http://{host}:{MODULE_PORT}", "capabilities": ["storage_integration"],
        "permissions": ["storage:adapter"],
        "storage": {"providers": [{
            "key": "disk", "name": "Example disk", "description": "A disk behind the module.",
            "config_schema": {
                "host": {"type": "string", "title": "Host", "required": True},
                "password": {"type": "string", "title": "Password", "secret": True, "required": True},
                "depth": {"type": "integer", "title": "Depth", "default": 2, "minimum": 1, "maximum": 5},
            },
            "capabilities": capabilities or CAPABILITIES, "max_object_mb": max_object_mb}]},
    }  # fmt: skip


def sign(secret: str, timestamp: str, method: str, path: str, body: bytes) -> str:
    message = f"{timestamp}.{method.upper()}.{path}.".encode() + body
    return "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify(secret: str, headers: Any, method: str, path: str, body: bytes) -> bool:
    timestamp, signature = headers.get("X-Sonara-Timestamp", ""), headers.get("X-Sonara-Signature", "")
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > 300:
        return False
    return hmac.compare_digest(sign(secret, timestamp, method, path, body), signature)


class FakeStorageModule:
    """The storage protocol over a dict (keys are full keys, the location's prefix included)."""

    def __init__(self, secret: str = SECRET, password: str = PASSWORD) -> None:
        self.secret, self.password = secret, password
        self.objects: dict[str, tuple[bytes, datetime]] = {}
        self.calls: list[tuple[str, str]] = []
        self.configs: list[dict[str, Any]] = []
        self.rejected = 0  # requests refused for their signature
        self.fail: tuple[int, str] | None = None  # every storage call answers this error while set
        self.truncate_reads = False
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                del format, args

            def _any(self) -> None:
                fake.handle(self)

            do_GET = do_POST = do_PUT = _any  # noqa: N815 - the names http.server calls

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def put(self, key: str, data: bytes) -> None:
        self.objects[key] = (data, datetime.now(UTC))

    # --- serving ------------------------------------------------------------------------------------------------

    def _reply(self, h: BaseHTTPRequestHandler, status: int, data: dict[str, Any] | bytes,
               headers: dict[str, str] | None = None) -> None:  # fmt: skip
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        h.send_response(status)
        h.send_header(
            "Content-Type", "application/octet-stream" if isinstance(data, bytes) else "application/json"
        )
        for name, value in (headers or {}).items():
            h.send_header(name, value)
        if "Content-Length" not in (headers or {}):
            h.send_header("Content-Length", str(len(raw)))
        h.end_headers()
        h.wfile.write(raw)

    def _error(self, h: BaseHTTPRequestHandler, code: str, message: str, status: int, **headers: str) -> None:
        self._reply(h, status, {"error": code, "message": message}, headers)

    def _object(self, key: str) -> dict[str, Any]:
        data, modified = self.objects[key]
        return {"key": key, "size": len(data), "etag": hashlib.md5(data, usedforsecurity=False).hexdigest(),
                "last_modified": modified.isoformat().replace("+00:00", "Z"), "version": None}  # fmt: skip

    def handle(self, h: BaseHTTPRequestHandler) -> None:
        path = h.path
        if not path.startswith(PREFIX + "/storage/"):
            length = int(h.headers.get("Content-Length") or 0)
            h.rfile.read(length)
            self._reply(h, 200, {"status": "ok", "version": "1.0.0"} if path == PREFIX + "/health" else {})
            return
        parts = path[len(PREFIX) + 1 :].split("/")
        operation = parts[2] if len(parts) == 3 else ""
        length = int(h.headers.get("Content-Length") or 0)
        if operation == "objects":
            header = h.headers.get("X-Sonara-Storage-Request", "")
            signed = header.encode()
            body = h.rfile.read(length)
        else:
            signed = body = h.rfile.read(length)
        if not verify(self.secret, h.headers, h.command, path, signed):
            self.rejected += 1
            self._error(h, "bad_signature", "The request isn't signed by Sonara.", 401)
            return
        if operation == "objects":
            data = json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)))
        else:
            data = json.loads(body or b"{}")
        config = data.get("config") or {}
        with self.lock:
            self.configs.append(config)
            self.calls.append(
                (operation, str(data.get("key") or data.get("prefix") or data.get("source_key") or ""))
            )
        if self.fail is not None:
            self._error(h, self.fail[1], "The disk is busy.", self.fail[0])
            return
        if operation == "test":
            if config.get("password") != self.password:
                self._reply(h, 200, {"ok": False, "detail": f"Login refused for password {config.get('password')}",
                                     "capabilities": {}})  # fmt: skip
            else:
                self._reply(h, 200, {"ok": True, "detail": "Signed in.",
                                     "capabilities": {"write": True, "usage": True}})  # fmt: skip
            return
        if config.get("password") != self.password:
            self._error(h, "access_denied", "Wrong password.", 403)
            return
        getattr(self, f"_op_{operation}", self._op_unknown)(h, data, body)

    def _op_unknown(self, h: BaseHTTPRequestHandler, data: dict[str, Any], body: bytes) -> None:
        self._error(h, "not_supported", "Unknown operation.", 501)

    def _op_list(self, h: BaseHTTPRequestHandler, data: dict[str, Any], body: bytes) -> None:
        prefix, cursor, limit = data.get("prefix") or "", data.get("cursor"), int(data.get("limit") or 1000)
        keys = sorted(k for k in self.objects if k.startswith(prefix) and (cursor is None or k > cursor))
        page = keys[:limit]
        self._reply(h, 200, {"objects": [self._object(k) for k in page],
                             "cursor": page[-1] if len(keys) > limit else None})  # fmt: skip

    def _op_head(self, h: BaseHTTPRequestHandler, data: dict[str, Any], body: bytes) -> None:
        if data["key"] not in self.objects:
            self._error(h, "not_found", f"{data['key']} doesn't exist.", 404)
            return
        self._reply(h, 200, self._object(data["key"]))

    def _op_read(self, h: BaseHTTPRequestHandler, data: dict[str, Any], body: bytes) -> None:
        key = data["key"]
        if key not in self.objects:
            self._error(h, "not_found", f"{key} doesn't exist.", 404)
            return
        content = self.objects[key][0]
        start, end, size = int(data.get("start") or 0), data.get("end"), len(content)
        ranged = start > 0 or end is not None
        if ranged and (start >= size or (end is not None and end < start)):
            self._error(h, "invalid_range", "Past the end.", 416, **{"Content-Range": f"bytes */{size}"})
            return
        last = size - 1 if end is None else min(int(end), size - 1)
        part = content[start : last + 1]
        headers = {"Content-Length": str(len(part)), "Accept-Ranges": "bytes",
                   "ETag": f'"{hashlib.md5(content, usedforsecurity=False).hexdigest()}"'}  # fmt: skip
        if ranged:
            headers["Content-Range"] = f"bytes {start}-{last}/{size}"
        if self.truncate_reads:
            part = part[: len(part) // 2]
            h.close_connection = True
        self._reply(h, 206 if ranged else 200, part, headers)

    def _op_objects(self, h: BaseHTTPRequestHandler, data: dict[str, Any], body: bytes) -> None:
        if len(body) != int(data.get("size") or -1):
            self._error(h, "size_mismatch", "The size doesn't match.", 400)
            return
        if hashlib.sha256(body).hexdigest() != data.get("sha256"):
            self._error(h, "checksum_mismatch", "The SHA-256 doesn't match.", 400)
            return
        self.put(data["key"], body)
        self._reply(h, 200, self._object(data["key"]))

    def _op_copy(self, h: BaseHTTPRequestHandler, data: dict[str, Any], body: bytes) -> None:
        if data["source_key"] not in self.objects:
            self._error(h, "not_found", "No such source.", 404)
            return
        self.put(data["dest_key"], self.objects[data["source_key"]][0])
        self._reply(h, 200, self._object(data["dest_key"]))

    def _op_delete(self, h: BaseHTTPRequestHandler, data: dict[str, Any], body: bytes) -> None:
        self.objects.pop(data["key"], None)
        self._reply(h, 200, {})

    def _op_usage(self, h: BaseHTTPRequestHandler, data: dict[str, Any], body: bytes) -> None:
        self._reply(h, 200, {"used_bytes": sum(len(d) for d, _ in self.objects.values()),
                             "object_count": len(self.objects)})  # fmt: skip


class LoopbackTransport(httpx.BaseTransport):
    """Connects the fake module's private address to its server on 127.0.0.1 (other requests go out unchanged)."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, int], int] = {}
        self.real = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        port = self.routes.get((request.url.host, request.url.port or 80))
        if port is not None:
            request.url = request.url.copy_with(host="127.0.0.1", port=port)
        return self.real.handle_request(request)

    def close(self) -> None:  # outbound closes its client after every request; keep the pool for the next one
        pass


def resolver(hosts: dict[str, str]) -> Callable[..., list[Any]]:
    def resolve(host: str, port: int, **_: Any) -> list[Any]:
        address = hosts.get(host, "93.184.216.34")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    return resolve


@pytest.fixture
def loopback(monkeypatch: pytest.MonkeyPatch) -> Iterator[LoopbackTransport]:
    transport = LoopbackTransport()
    monkeypatch.setattr(outbound, "transport", transport)
    monkeypatch.setattr(outbound, "resolver", resolver({MODULE_HOST: MODULE_ADDRESS}))
    yield transport
    transport.real.close()


@pytest.fixture
def storage_module(loopback: LoopbackTransport) -> Iterator[FakeStorageModule]:
    fake = FakeStorageModule()
    loopback.routes[(MODULE_ADDRESS, MODULE_PORT)] = fake.port
    yield fake
    fake.stop()


def register_module(admin: ApiClient, body: dict[str, Any] | None = None, *, secret: str = SECRET,
                    grant: bool = True) -> dict[str, Any]:  # fmt: skip
    data = body or manifest()
    r = admin.post("/api/v1/modules", json={"manifest": data, "secret": secret})
    assert r.status_code == 201, r.text
    r = admin.post(f"/api/v1/modules/{data['id']}/permissions",
                   json={"grant": ["storage:adapter"] if grant else [], "deny": [] if grant else ["storage:adapter"]})  # fmt: skip
    assert r.status_code == 200, r.text
    r = admin.post(f"/api/v1/modules/{data['id']}/enable")
    assert r.status_code == 200, r.text
    return dict(r.json())


def create_provider(admin: ApiClient, *, name: str = "Module disk", flavor: str = FLAVOR, host: str = "nas.local",
                    password: str = PASSWORD, expect: int = 201, **fields: Any) -> dict[str, Any]:  # fmt: skip
    body = {"name": name, "kind": "module", "flavor": flavor, "max_attempts": 1, "connect_timeout_s": 2,
            "read_timeout_s": 5, "options": {"config": {"host": host}},
            "credential": {"kind": "module", "values": {"password": password}}, **fields}  # fmt: skip
    r = admin.post("/api/v1/storage/providers", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def create_location(admin: ApiClient, provider_id: str, *, name: str = "Module location", prefix: str = "music",
                    enable: bool = True, **fields: Any) -> dict[str, Any]:  # fmt: skip
    r = admin.post("/api/v1/storage/locations", json={"provider_id": provider_id, "name": name, "prefix": prefix,
                                                      **fields})  # fmt: skip
    assert r.status_code == 201, r.text
    location = dict(r.json())
    if enable:
        report = admin.post(f"/api/v1/storage/locations/{location['id']}/test")
        assert report.status_code == 200 and report.json()["ok"], report.text
        r = admin.post(f"/api/v1/storage/locations/{location['id']}/enable")
        assert r.status_code == 200, r.text
        location = dict(r.json())
    return location


def module_location(admin: ApiClient, *, prefix: str = "music", **fields: Any) -> dict[str, Any]:
    """Register the fake module, then a provider and an enabled location on it: ``{provider, location}``."""
    register_module(admin)
    provider = create_provider(admin)
    return {"provider": provider, "location": create_location(admin, provider["id"], prefix=prefix, **fields)}
