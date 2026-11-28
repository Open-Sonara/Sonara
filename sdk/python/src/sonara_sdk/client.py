"""A small, typed client for the Sonara REST API (``/api/v1``)."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any, Self

import httpx


class SonaraAPIError(Exception):
    """An error answer: ``status``, ``code`` (e.g. ``validation_error``), ``message`` and ``details``."""

    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message, self.details = status, code, message, details or {}

    @property
    def fields(self) -> dict[str, list[str]]:
        return dict(self.details.get("fields") or {})


class SonaraClient:
    """``SonaraClient("https://music.example.org", api_key="snr_…")``.

    Every method returns the decoded JSON. Use :meth:`request` for endpoints without a helper; paths are relative
    to ``/api/v1``. API keys only reach what their scopes allow (see docs/DEVELOPERS.md).
    """

    def __init__(self, base_url: str, api_key: str, *, timeout: float = 15.0, transport: httpx.BaseTransport | None = None,
                 user_agent: str = "sonara-sdk-python/1.0") -> None:  # fmt: skip
        root = base_url.rstrip("/")
        self.api = root if root.endswith("/api/v1") else root + "/api/v1"
        self.api_key = api_key
        self._http = httpx.Client(timeout=timeout, transport=transport, headers={
            "Authorization": f"Bearer {api_key}", "User-Agent": user_agent, "Accept": "application/json"})  # fmt: skip

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: Any = None,
                retries: int = 2) -> Any:  # fmt: skip
        """Send a request; 429 and 503 are retried (honoring ``Retry-After``)."""
        url = self.api + "/" + path.lstrip("/")
        for attempt in range(retries + 1):
            response = self._http.request(method, url, params=params, json=json_body)
            if response.status_code in (429, 503) and attempt < retries:
                time.sleep(min(float(response.headers.get("Retry-After", "1") or 1), 30.0))
                continue
            break
        if response.status_code >= 400:
            try:
                error = response.json().get("error") or {}
            except ValueError:
                error = {}
            raise SonaraAPIError(response.status_code, str(error.get("code") or "http_error"),
                                 str(error.get("message") or response.text[:200]), error.get("details"))  # fmt: skip
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params={k: v for k, v in params.items() if v is not None})

    def post(self, path: str, body: Any = None) -> Any:
        return self.request("POST", path, json_body=body)

    def put(self, path: str, body: Any = None) -> Any:
        return self.request("PUT", path, json_body=body)

    def patch(self, path: str, body: Any = None) -> Any:
        return self.request("PATCH", path, json_body=body)

    def delete(self, path: str) -> Any:
        return self.request("DELETE", path)

    def paginate(self, path: str, **params: Any) -> Iterator[dict[str, Any]]:
        """Iterate every item of a cursor-paginated list (``{items, next_cursor}``)."""
        cursor = None
        while True:
            page = self.get(path, **params, cursor=cursor)
            yield from page.get("items") or []
            cursor = page.get("next_cursor")
            if not cursor:
                return

    # --- helpers for common endpoints -------------------------------------------------------------------------
    def tracks(self, ids: list[str] | None = None, *, limit: int = 50) -> list[dict[str, Any]]:
        if ids:
            return list(self.request("GET", "tracks", params={"ids": ids[:200]})["items"])
        return list(self.get("tracks", limit=limit)["items"])

    def track(self, track_id: str) -> dict[str, Any]:
        return dict(self.get(f"tracks/{track_id}"))

    def search(self, query: str, *, limit: int = 10) -> dict[str, Any]:
        return dict(self.get("search", q=query, limit=limit))

    def now_playing(self) -> dict[str, Any]:
        return dict(self.get("me/now-playing"))

    def recently_played(self, *, limit: int = 20) -> dict[str, Any]:
        return dict(self.get("me/recently-played", limit=limit))

    def create_playlist(
        self, name: str, track_ids: list[str] | None = None, *, description: str = ""
    ) -> dict[str, Any]:
        return dict(self.post("playlists", {"name": name, "description": description, "track_ids": track_ids or []}))

    def add_to_playlist(self, playlist_id: str, track_ids: list[str]) -> dict[str, Any]:
        return dict(self.post(f"playlists/{playlist_id}/tracks", {"track_ids": track_ids}))

    def import_link(self, url: str, name: str | None = None) -> dict[str, Any]:
        """Start an import from a music link (needs the ``imports:write`` scope)."""
        return dict(self.post("integrations/import", {"url": url, "name": name}))


def events(base_url: str, api_key: str, *, since: int | None = None, channels: list[str] | None = None,
           reconnect: bool = True, transport: httpx.BaseTransport | None = None) -> Iterator[dict[str, Any]]:  # fmt: skip
    """Yield Sonara events from ``/api/v1/events`` (server-sent events), reconnecting with ``since`` so nothing
    in between is missed. Each event is ``{id, type, version, ts, seq, session_id, payload}``."""
    root = base_url.rstrip("/")
    url = (root if root.endswith("/api/v1") else root + "/api/v1") + "/events"
    last = since
    delay = 1.0
    with httpx.Client(timeout=httpx.Timeout(10.0, read=90.0), transport=transport,
                      headers={"Authorization": f"Bearer {api_key}", "Accept": "text/event-stream"}) as http:  # fmt: skip
        while True:
            params: dict[str, Any] = {}
            if last is not None:
                params["since"] = last
            if channels:
                params["channels"] = ",".join(channels)
            try:
                with http.stream("GET", url, params=params) as response:
                    if response.status_code in (401, 403):
                        raise SonaraAPIError(response.status_code, "unauthorized", "the key can't read events")
                    data: list[str] = []
                    for line in response.iter_lines():
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif not line and data:
                            event = json.loads("\n".join(data))
                            data = []
                            if isinstance(event, dict) and event.get("type") not in ("ping", "hello"):
                                last = event.get("seq", last)
                                delay = 1.0
                                yield event
            except httpx.HTTPError:
                if not reconnect:
                    raise
            if not reconnect:
                return
            time.sleep(delay)
            delay = min(delay * 2, 60.0)
