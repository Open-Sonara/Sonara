"""Testing utilities: call a module as Sonara would, and a mock Sonara server for module code that uses the API.

from sonara_sdk.testing import SonaraHarness, MockSonara

harness = SonaraHarness(module)            # activates it with a secret and a fake key
harness.hook("track.discovered", {"track_id": "t1"})
page = harness.ui("/cards/status")

with MockSonara() as sonara:               # a real HTTP server on localhost
    sonara.tracks.append({"id": "t1", "title": "Song", "artists": [{"name": "A"}]})
    client = SonaraClient(sonara.url, sonara.api_key)
"""

from __future__ import annotations

import json
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self

from sonara_sdk.module import PREFIX, Module, sign


class SonaraHarness:
    """Signs requests and sends them straight to :meth:`Module.handle` (no network)."""

    def __init__(self, module: Module, *, config: dict[str, Any] | None = None) -> None:
        self.module = module
        self.secret = secrets.token_urlsafe(24)
        self.api_key = "snr_test_" + secrets.token_urlsafe(16)
        status, _ = self.call("POST", "/activate", {"module_id": module.id, "secret": self.secret, "api_key": self.api_key,
                                                   "api_url": "http://sonara.test/api/v1", "config": config or {},
                                                   "granted": [], "scopes": []}, signed=False)  # fmt: skip
        assert status == 200, "activation failed"

    def call(self, method: str, route: str, body: dict[str, Any] | None = None, *, signed: bool = True,
             user_id: str | None = None) -> tuple[int, dict[str, Any]]:  # fmt: skip
        path = PREFIX + route
        raw = json.dumps(body).encode() if body is not None else b""
        timestamp = str(int(time.time()))
        headers = {"X-Sonara-Module": self.module.id, "X-Sonara-Timestamp": timestamp}
        if signed:
            headers["X-Sonara-Signature"] = sign(self.secret, timestamp, method, path, raw)
        if user_id:
            headers["X-Sonara-User"] = user_id
        return self.module.handle(method, path, headers, raw)

    def hook(
        self, event_type: str, payload: dict[str, Any], *, user_id: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        return self.call("POST", "/hooks", {"id": uuid.uuid4().hex, "type": event_type, "version": 1,
                                            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ"), "user_id": user_id, "payload": payload})  # fmt: skip

    def ui(self, source: str, *, user_id: str | None = None) -> dict[str, Any]:
        status, data = self.call("GET", "/ui" + source, user_id=user_id)
        assert status == 200, data
        return data

    def action(self, name: str, target_type: str | None = None, target_ids: list[str] | None = None,
               value: str | None = None) -> dict[str, Any]:  # fmt: skip
        status, data = self.call("POST", f"/actions/{name}", {"action": name, "kind": "context_action", "user_id": "u1",
                                                              "target_type": target_type, "target_ids": target_ids or [],
                                                              "value": value})  # fmt: skip
        assert status == 200, data
        return data

    def health(self) -> dict[str, Any]:
        return self.call("GET", "/health")[1]


class MockSonara:
    """A small in-memory Sonara API on localhost: tracks, search, playlists, now playing and events."""

    def __init__(self, api_key: str = "snr_mock_key") -> None:
        self.api_key = api_key
        self.tracks: list[dict[str, Any]] = []
        self.playlists: dict[str, dict[str, Any]] = {}
        self.now_playing: dict[str, Any] = {
            "playing": False,
            "status": "stopped",
            "track": None,
            "playback": None,
            "device": None,
        }
        self.events: list[dict[str, Any]] = []
        self.requests: list[tuple[str, str]] = []
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> Self:
        mock = self

        class _Handler(BaseHTTPRequestHandler):
            def _reply(self, status: int, data: Any) -> None:
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _do(self) -> None:
                path, _, query = self.path.partition("?")
                mock.requests.append((self.command, path))
                if self.headers.get("Authorization") != f"Bearer {mock.api_key}":
                    self._reply(401, {"error": {"code": "unauthenticated", "message": "Not signed in."}})
                    return
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else {}
                status, data = mock.route(self.command, path.removeprefix("/api/v1"), query, body)
                self._reply(status, data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _do

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def route(self, method: str, path: str, query: str, body: Any) -> tuple[int, Any]:
        from urllib.parse import parse_qs

        params = parse_qs(query)
        if method == "GET" and path == "/tracks":
            ids = params.get("ids")
            items = [t for t in self.tracks if not ids or t["id"] in ids]
            return 200, {"items": items, "next_cursor": None}
        if method == "GET" and path.startswith("/tracks/"):
            found = next((t for t in self.tracks if t["id"] == path.split("/")[2]), None)
            return (200, found) if found else (404, {"error": {"code": "not_found", "message": "Track not found."}})
        if method == "GET" and path == "/search":
            q = (params.get("q") or [""])[0].lower()
            return 200, {
                "query": q,
                "tracks": [t for t in self.tracks if q in t["title"].lower()],
                "albums": [],
                "artists": [],
            }
        if method == "GET" and path == "/me/now-playing":
            return 200, self.now_playing
        if method == "POST" and path == "/playlists":
            playlist = {
                "id": uuid.uuid4().hex,
                "name": body.get("name"),
                "track_ids": list(body.get("track_ids") or []),
            }
            self.playlists[playlist["id"]] = playlist
            return 201, playlist
        if method == "POST" and path.endswith("/tracks") and path.startswith("/playlists/"):
            existing = self.playlists.get(path.split("/")[2])
            if existing is None:
                return 404, {"error": {"code": "not_found", "message": "Playlist not found."}}
            existing["track_ids"] += list(body.get("track_ids") or [])
            return 200, {"added": len(body.get("track_ids") or [])}
        if method == "GET" and path == "/events":
            return 200, {"note": "use events_stream() in tests"}
        return 404, {"error": {"code": "not_found", "message": f"{method} {path} is not mocked"}}
