"""The module side of the Sonara module protocol (version 1), with no web framework required.

    from sonara_sdk import Module, ui

    module = Module("community.example.hello")

    @module.on("track.discovered")
    def discovered(event):
        print("new track", event.payload["track_id"])

    @module.ui("/cards/status")
    def status(request):
        return ui.page("Hello", ui.stats(("Events", str(len(module.state["events"])))))

    module.serve(port=8080)   # or plug module.handle() into any HTTP framework

With ``manifest=`` set, ``GET /manifest.json`` serves it (unsigned, like any public document), so administrators
can register the module by its address: ``http://hello:8080/manifest.json``.

Every request from Sonara is signed: ``X-Sonara-Signature: sha256=HMAC(secret, "<ts>.<METHOD>.<path>.<body>")``.
:meth:`Module.handle` refuses unsigned, stale (older than five minutes) or tampered requests with 401. The secret
and API key arrive with ``POST /sonara/v1/activate`` (or can be set from the environment).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

logger = logging.getLogger("sonara_sdk.module")
PREFIX = "/sonara/v1"
MAX_SKEW_S = 300


def sign(secret: str, timestamp: str, method: str, path: str, body: bytes) -> str:
    message = f"{timestamp}.{method.upper()}.{path}.".encode() + body
    return "sha256=" + hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify(
    secret: str, headers: dict[str, str], method: str, path: str, body: bytes, *, now: float | None = None
) -> bool:
    """True when the request carries a valid, recent Sonara signature."""
    lower = {k.lower(): v for k, v in headers.items()}
    timestamp, signature = lower.get("x-sonara-timestamp", ""), lower.get("x-sonara-signature", "")
    if not timestamp.isdigit() or not signature:
        return False
    if abs((now if now is not None else time.time()) - int(timestamp)) > MAX_SKEW_S:
        return False
    return hmac.compare_digest(sign(secret, timestamp, method, path, body), signature)


class NotFound(Exception):
    """Raise from a handler to answer 404 (for provider lookups: "not found", not "unavailable")."""


@dataclass(slots=True)
class HookEvent:
    id: str
    type: str
    version: int
    ts: str
    user_id: str | None
    payload: dict[str, Any]


@dataclass(slots=True)
class Request:
    method: str
    path: str
    body: dict[str, Any]
    user_id: str | None
    headers: dict[str, str]


Handler = Callable[[Request], Any]


@dataclass
class Module:
    """A module service: register handlers with the decorators, then :meth:`serve` or :meth:`handle`."""

    id: str
    secret: str | None = field(default_factory=lambda: os.environ.get("SONARA_MODULE_SECRET"))
    api_key: str | None = field(default_factory=lambda: os.environ.get("SONARA_API_KEY"))
    api_url: str | None = field(default_factory=lambda: os.environ.get("SONARA_API_URL"))
    version: str = "1.0.0"
    config: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=lambda: {"events": []})
    manifest: dict[str, Any] | None = None
    _hooks: dict[str, list[Callable[[HookEvent], Any]]] = field(default_factory=dict)
    _ui: dict[str, Handler] = field(default_factory=dict)
    _actions: dict[str, Handler] = field(default_factory=dict)
    _provider: dict[str, Handler] = field(default_factory=dict)
    _identify: Handler | None = None
    _health: Callable[[], dict[str, Any]] | None = None
    _on_activate: list[Callable[[dict[str, Any]], Any]] = field(default_factory=list)
    _on_configure: list[Callable[[dict[str, Any]], Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # --- decorators ------------------------------------------------------------------------------------------
    def on(self, event_type: str) -> Callable[[Callable[[HookEvent], Any]], Callable[[HookEvent], Any]]:
        def register(fn: Callable[[HookEvent], Any]) -> Callable[[HookEvent], Any]:
            self._hooks.setdefault(event_type, []).append(fn)
            return fn

        return register

    def ui(self, source: str) -> Callable[[Handler], Handler]:
        def register(fn: Handler) -> Handler:
            self._ui[source] = fn
            return fn

        return register

    def action(self, name: str) -> Callable[[Handler], Handler]:
        def register(fn: Handler) -> Handler:
            self._actions[name] = fn
            return fn

        return register

    def provider(self, operation: str) -> Callable[[Handler], Handler]:
        """``search_tracks``, ``get_track``, ``get_playlist``, ``get_recommendations``… (see docs/MODULES.md)."""

        def register(fn: Handler) -> Handler:
            self._provider[operation] = fn
            return fn

        return register

    def recognize(self, fn: Handler) -> Handler:
        self._identify = fn
        return fn

    def health(self, fn: Callable[[], dict[str, Any]]) -> Callable[[], dict[str, Any]]:
        self._health = fn
        return fn

    def on_activate(self, fn: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], Any]:
        """Called with the activation body (``secret``, ``api_key``, ``config``, ``granted``…)."""
        self._on_activate.append(fn)
        return fn

    def on_configure(self, fn: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], Any]:
        """Called with the new configuration after an administrator saves the module's settings."""
        self._on_configure.append(fn)
        return fn

    # --- the protocol ----------------------------------------------------------------------------------------
    def client(self) -> Any:
        """A :class:`~sonara_sdk.SonaraClient` with this module's service key (after activation)."""
        from sonara_sdk.client import SonaraClient

        if not self.api_key or not self.api_url:
            raise RuntimeError("not activated yet: no API key or API URL")
        return SonaraClient(self.api_url, self.api_key)

    def handle(self, method: str, path: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any]]:
        """Process one HTTP request from Sonara and return ``(status, json)``."""
        if path == "/manifest.json" and method.upper() == "GET" and self.manifest is not None:
            return 200, self.manifest
        if not path.startswith(PREFIX):
            return 404, {"error": "not found"}
        route = path[len(PREFIX) :]
        first_activation = route == "/activate" and self.secret is None
        if not first_activation and (self.secret is None or not verify(self.secret, headers, method, path, body)):
            return 401, {"error": "bad signature"}
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            return 400, {"error": "not JSON"}
        lower = {k.lower(): v for k, v in headers.items()}
        request = Request(method=method.upper(), path=route, body=data if isinstance(data, dict) else {},
                          user_id=lower.get("x-sonara-user"), headers=lower)  # fmt: skip
        try:
            return self._route(request)
        except NotFound as exc:
            return 404, {"error": str(exc) or "not found"}
        except Exception as exc:  # a handler failed: Sonara records it and retries hooks
            logger.exception("module handler failed", extra={"path": route})
            return 500, {"error": str(exc)[:300]}

    def _route(self, request: Request) -> tuple[int, dict[str, Any]]:
        route, body = request.path, request.body
        if route == "/activate" and request.method == "POST":
            with self._lock:
                self.secret = body.get("secret") or self.secret
                self.api_key = body.get("api_key") or self.api_key
                self.api_url = body.get("api_url") or self.api_url
                self.config = dict(body.get("config") or {})
            for activated in self._on_activate:
                activated(body)
            return 200, {}
        if route == "/configure" and request.method == "POST":
            self.config = dict(body.get("config") or {})
            for configured in self._on_configure:
                configured(self.config)
            return 200, {}
        if route in ("/deactivate", "/uninstall"):
            return 200, {}
        if route == "/health":
            report = self._health() if self._health else {"status": "ok"}
            return 200, {"version": self.version, **report}
        if route == "/hooks" and request.method == "POST":
            event = HookEvent(id=str(body.get("id")), type=str(body.get("type")), version=int(body.get("version") or 1),
                              ts=str(body.get("ts")), user_id=body.get("user_id"), payload=dict(body.get("payload") or {}))  # fmt: skip
            self.state["events"].append(event.type)
            for fn in self._hooks.get(event.type, []) + self._hooks.get("*", []):
                fn(event)
            return 200, {"ok": True}
        if route.startswith("/ui/") and request.method == "GET":
            handler = self._ui.get(route[3:])
            return (200, _plain(handler(request))) if handler else (404, {"error": "no such page"})
        if route.startswith("/actions/") and request.method == "POST":
            handler = self._actions.get(route[len("/actions/") :])
            if handler is None:
                return 404, {"error": "no such action"}
            result = handler(request)
            return 200, _plain(result) if isinstance(result, dict) else {"message": str(result or "Done.")}
        if route.startswith("/provider/") and request.method == "POST":
            handler = self._provider.get(route[len("/provider/") :])
            return (200, _plain(handler(request))) if handler else (404, {"error": "not supported"})
        if route == "/recognition/identify" and request.method == "POST":
            return (200, _plain(self._identify(request))) if self._identify else (404, {"error": "not supported"})
        return 404, {"error": "not found"}

    def serve(self, host: str = "0.0.0.0", port: int = 8080) -> None:
        """Run a small threaded HTTP server (standard library only)."""
        module = self

        class _Handler(BaseHTTPRequestHandler):
            def _do(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(min(length, 2_000_000)) if length else b""
                status, data = module.handle(self.command, self.path.split("?", 1)[0], dict(self.headers), body)
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = _do

            def log_message(self, format: str, *args: Any) -> None:
                logger.info("%s %s", self.command, self.path)

        ThreadingHTTPServer((host, port), _Handler).serve_forever()


def _plain(value: Any) -> dict[str, Any]:
    if hasattr(value, "to_dict"):
        return dict(value.to_dict())
    return dict(value) if isinstance(value, dict) else {"result": value}
