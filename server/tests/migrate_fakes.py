"""Stand-ins for the music servers Sonara Migration reads (Phase 38, builder MS): recorded responses served through
``core/outbound`` (``httpx.MockTransport`` plus a fixed DNS answer), so the adapters run their real HTTP code against
the documented response shapes and never a live server. Every request is kept, so tests can assert what was (and
wasn't) called: read-only access is checked on what the fake server saw.

The JSON files under ``tests/fixtures/migration/<server>/`` are written from the servers' API documentation and
examples (OpenSubsonic, developer.plex.tv, api.jellyfin.org, Lidarr's OpenAPI, Spotify's and TIDAL's references).
"""

from __future__ import annotations

import json
import logging
import socket
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import httpx
import pytest

from sonara.core import outbound
from sonara.core.logging import RedactionFilter
from sonara.models import MigrationSource
from sonara.services.migrate.adapters.base import AdapterContext
from sonara.services.migrate.credentials import ResolvedCredential
from sonara.services.migrate.http import MigrationHttp, NetworkPolicy
from sonara.services.settings import MigrationSettings

FIXTURES = Path(__file__).parent / "fixtures" / "migration"
LAN_IP = "192.168.1.20"
Handler = Callable[[httpx.Request], httpx.Response]


def fixture(server: str, name: str) -> Any:
    """A recorded response body (``tests/fixtures/migration/<server>/<name>.json``)."""
    return json.loads((FIXTURES / server / f"{name}.json").read_text(encoding="utf-8"))


class FakeServer:
    """Answers requests by path (``prefix`` is stripped first) from routes: a JSON body, a callable taking the request
    and returning a body or an ``httpx.Response``, or a status. Unknown paths answer 404. ``seen`` keeps every request."""

    def __init__(self, ip: str = LAN_IP, hosts: dict[str, str] | None = None) -> None:
        self.ip = ip
        self.hosts = dict(hosts or {})  # host -> address (default: ``ip``)
        self.routes: dict[str, Any] = {}
        self.seen: list[httpx.Request] = []

    def route(self, path: str, answer: Any) -> FakeServer:
        self.routes[path.strip("/")] = answer
        return self

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path.strip("/")
        answer = self.routes.get(path)
        if answer is None:
            return httpx.Response(404, text="Not Found")
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, httpx.Response):
            return answer
        if isinstance(answer, int):
            return httpx.Response(answer, text="")
        return httpx.Response(200, json=answer)

    def resolve(self, host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (self.hosts.get(host, self.ip), port))]

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeServer:
        monkeypatch.setattr(outbound, "resolver", self.resolve)
        monkeypatch.setattr(outbound, "transport", httpx.MockTransport(self.handle))
        return self

    # --- what the server saw -----------------------------------------------------------------------------------

    def paths(self) -> list[str]:
        return [r.url.path.strip("/") for r in self.seen]

    def queries(self, path: str | None = None) -> list[dict[str, str]]:
        return [dict(parse_qsl(r.url.query.decode(), keep_blank_values=True)) for r in self.seen
                if path is None or r.url.path.strip("/") == path.strip("/")]  # fmt: skip

    def query_lists(self, path: str) -> list[list[tuple[str, str]]]:
        return [parse_qsl(r.url.query.decode(), keep_blank_values=True) for r in self.seen
                if r.url.path.strip("/") == path.strip("/")]  # fmt: skip

    def methods(self) -> set[str]:
        return {r.method for r in self.seen}

    def everything(self) -> str:
        """Every request line and header, for greps."""
        return "\n".join(f"{r.method} {r.url} {dict(r.headers)}" for r in self.seen)


def query(request: httpx.Request) -> dict[str, str]:
    return dict(parse_qsl(request.url.query.decode(), keep_blank_values=True))


def source(adapter: str, *, base_url: str | None = "http://music.lan:4533", settings: dict[str, Any] | None = None,
           account_ref: str | None = None, scope: str = "server") -> MigrationSource:  # fmt: skip
    """A source row that isn't stored (adapter tests without a database)."""
    return MigrationSource(id=uuid.uuid4(), adapter=adapter, owner_id=uuid.uuid4(), scope=scope, name=adapter,
                           base_url=base_url, settings=settings or {}, account_ref=account_ref, state="active")  # fmt: skip


def context(adapter: str, *, secret: str | None, kind: str = "api_key", extra: dict[str, str] | None = None,
            base_url: str | None = "http://music.lan:4533", settings: dict[str, Any] | None = None,
            account_ref: str | None = None, allow_private: bool = True, db: Any = None) -> AdapterContext:  # fmt: skip
    """What an adapter operation gets, without a database: the credential decrypted, an HTTP client under the
    migration network policy (private networks allowed like the default setting) with the secrets to redact."""
    row = source(adapter, base_url=base_url, settings=settings, account_ref=account_ref)
    credential = ResolvedCredential(kind=kind, secret=secret, extra=dict(extra or {})) if secret else None
    http = MigrationHttp(NetworkPolicy(allow_private=allow_private), base_url=base_url,
                         secrets=credential.values() if credential else ())  # fmt: skip
    return AdapterContext(db=db, source=row, settings=MigrationSettings(), credential=credential, http=http)


class LogCapture(logging.Handler):
    """Every log line as production writes it (through ``RedactionFilter``), at DEBUG: the worst case."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.addFilter(RedactionFilter())
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())

    def text(self) -> str:
        return "\n".join(self.lines)


@contextmanager
def captured_logs() -> Iterator[LogCapture]:
    handler = LogCapture()
    root = logging.getLogger()
    previous = root.level
    noisy = {name: logging.getLogger(name).level for name in ("httpx", "httpcore", "sonara")}
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    for name in noisy:
        logging.getLogger(name).setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(previous)
        for name, level in noisy.items():
            logging.getLogger(name).setLevel(level)


def records(pages: Any) -> list[Any]:
    """Every record of an adapter's pages, in order."""
    return [r for page in pages for r in page.records]


# --- the servers (builder MS's adapters) -----------------------------------------------------------------------

# credentials the fake servers expect (test values)
API_KEY = "nd-apikey-7Hq2xVb9Lm4Rt8Wz"
BOB_KEY = "nd-apikey-bob-Zz91Kq"
PASSWORD = "correct horse battery staple"
PLEX_TOKEN = "plexToken-Abc123Def456Ghi789"
JELLYFIN_KEY = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
LIDARR_KEY = "lidarrkey-5c6d7e8f9a0b1c2d"
ALICE, BOB = "a1a1a1a1b2b2c3c3d4d4e5e5f6f6a7a7", "b0b0b0b0c1c1d2d2e3e3f4f4a5a5b6b6"


def subsonic_ok(body: dict[str, Any] | None = None, **server: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"status": "ok", "version": "1.16.1", "type": "navidrome", "serverVersion": "0.65.0",
                            "openSubsonic": True, **server}  # fmt: skip
    return {"subsonic-response": {**base, **(body or {})}}


def subsonic_failed(code: int, message: str = "error") -> dict[str, Any]:
    return {"subsonic-response": {"status": "failed", "version": "1.16.1", "error": {"code": code,
                                                                                      "message": message}}}  # fmt: skip


def subsonic_songs(base: dict[str, Any], start: int, stop: int) -> list[dict[str, Any]]:
    return [
        dict(base, id=f"tr-{i}", title=f"Song {i}", path=f"Aurora Lane/Dawn/{i:04d}.flac")
        for i in range(start, stop)
    ]


def navidrome(monkeypatch: pytest.MonkeyPatch, *, songs: int = 3) -> FakeServer:
    fake = FakeServer()
    for name in ("ping", "getOpenSubsonicExtensions", "tokenInfo", "getUsers", "getMusicFolders", "getPlaylists",
                 "getPlaylist", "getStarred2"):  # fmt: skip
        fake.route(f"rest/{name}.view", fixture("navidrome", name))
    base = fixture("navidrome", "song")

    def search3(request: httpx.Request) -> dict[str, Any]:
        q = query(request)
        offset, size = int(q["songOffset"]), int(q["songCount"])
        return subsonic_ok(
            {"searchResult3": {"song": subsonic_songs(base, offset, min(offset + size, songs))}}
        )

    fake.route("rest/search3.view", search3)
    return fake.install(monkeypatch)


def plain_subsonic(monkeypatch: pytest.MonkeyPatch, *, ping: Any = None) -> FakeServer:
    fake = FakeServer()
    song = fixture("airsonic", "song")
    fake.route("rest/ping.view", ping or fixture("airsonic", "ping"))
    fake.route("rest/getUsers.view", subsonic_failed(50, "user is not authorized"))
    fake.route("rest/getUser.view", {"subsonic-response": {"status": "ok", "version": "1.15.0",
                                                           "user": {"username": "carol", "adminRole": False}}})  # fmt: skip
    fake.route("rest/getMusicFolders.view", {"subsonic-response": {"status": "ok", "version": "1.15.0",
                                                                   "musicFolders": {"musicFolder": [{"id": 0,
                                                                                                     "name": "Music"}]}}})  # fmt: skip
    fake.route("rest/search3.view", lambda r: {"subsonic-response": {"status": "ok", "version": "1.15.0",
                                                                     "searchResult3": {"song": [song]}}})  # fmt: skip
    return fake.install(monkeypatch)


def plex_server(monkeypatch: pytest.MonkeyPatch, *, tracks: int = 3, identity: Any = None,
                history: list[dict[str, Any]] | None = None) -> FakeServer:  # fmt: skip
    fake = FakeServer()
    fake.route("identity", identity or fixture("plex", "identity"))
    fake.route("library/sections/all", fixture("plex", "sections"))
    base = fixture("plex", "track")

    def section(request: httpx.Request) -> dict[str, Any]:
        start = int(request.headers.get("X-Plex-Container-Start", 0))
        size = int(request.headers.get("X-Plex-Container-Size", 50))
        items = [
            dict(base, ratingKey=str(1001 + i), title=f"Song {i}")
            for i in range(start, min(start + size, tracks))
        ]
        return {
            "MediaContainer": {"size": len(items), "totalSize": tracks, "offset": start, "Metadata": items}
        }

    fake.route("library/sections/3/all", section)
    fake.route("playlists", fixture("plex", "playlists"))
    entries = [
        dict(base, ratingKey=key, playlistItemID=n) for n, key in enumerate(("1001", "1002", "1001"), 1)
    ]
    fake.route("playlists/7001/items", {"MediaContainer": {"size": 3, "totalSize": 3, "Metadata": entries}})
    fake.route(
        "playlists/7002/items", {"MediaContainer": {"size": 1, "totalSize": 1, "Metadata": entries[:1]}}
    )
    plays = history if history is not None else fixture("plex", "history")["MediaContainer"]["Metadata"]

    def sessions(request: httpx.Request) -> dict[str, Any]:
        q = query(request)
        found = [p for p in plays if str(p["accountID"]) == q.get("accountID", str(p["accountID"]))
                 and p["viewedAt"] >= int(q.get("viewedAt>", 0))]  # fmt: skip
        found.sort(key=lambda p: p["viewedAt"], reverse=q.get("sort") == "viewedAt:desc")
        start = int(request.headers.get("X-Plex-Container-Start", 0))
        size = int(request.headers.get("X-Plex-Container-Size", 50))
        return {"MediaContainer": {"size": len(found[start:start + size]), "totalSize": len(found),
                                   "Metadata": found[start:start + size]}}  # fmt: skip

    fake.route("status/sessions/history/all", sessions)
    return fake.install(monkeypatch)


def jellyfin_server(monkeypatch: pytest.MonkeyPatch, *, prefix: str = "", info: Any = None) -> FakeServer:
    fake = FakeServer()
    p = f"{prefix}/" if prefix else ""
    fake.route(f"{p}System/Info/Public", info or fixture("jellyfin", "system_info"))
    fake.route(f"{p}Users", fixture("jellyfin", "users"))
    fake.route(f"{p}Library/VirtualFolders", fixture("jellyfin", "virtual_folders"))
    base = fixture("jellyfin", "track")
    liked = dict(
        base,
        Id="8f0e1d2c3b4a59687766554433221100",
        Name="Second Wind",
        UserData={"PlayCount": 0, "IsFavorite": False, "Likes": True, "Played": False},
    )
    plain = dict(base, Id="7f0e1d2c3b4a59687766554433221100", Name="Third", UserData={"IsFavorite": False,
                                                                                      "PlayCount": 0})  # fmt: skip

    def items(request: httpx.Request) -> dict[str, Any]:
        q = {k.lower(): v for k, v in query(request).items()}
        if q.get("includeitemtypes") == "Playlist":
            return fixture("jellyfin", "playlists")
        found = [base, liked, plain]
        if q.get("filters") == "IsFavoriteOrLikes":
            found = [base, liked]
        elif q.get("filters") == "IsPlayed":
            found = [base]
        return {"Items": found[int(q.get("startindex", 0)):][: int(q.get("limit", 100)) or None] if q.get("limit") != "0"
                else [], "TotalRecordCount": len(found), "StartIndex": 0}  # fmt: skip

    fake.route(f"{p}Items", items)
    fake.route(f"{p}Users/{BOB}/Items", items)
    fake.route(f"{p}Users/{ALICE}/Items", items)
    entries = [
        dict(base, PlaylistItemId="e1"),
        dict(liked, PlaylistItemId="e2"),
        dict(base, PlaylistItemId="e3"),
    ]
    fake.route(
        f"{p}Playlists/7e7e7e7e1111222233334444aaaabbbb/Items", {"Items": entries, "TotalRecordCount": 3}
    )
    fake.route(
        f"{p}Playlists/5a5a5a5a1111222233334444aaaabbbb/Items", {"Items": entries[:1], "TotalRecordCount": 1}
    )
    fake.route(f"{p}Playlists/7e7e7e7e1111222233334444aaaabbbb", fixture("jellyfin", "playlist_road_trip"))
    fake.route(f"{p}Playlists/5a5a5a5a1111222233334444aaaabbbb", fixture("jellyfin", "playlist_shared_party"))
    return fake.install(monkeypatch)


def lidarr_server(monkeypatch: pytest.MonkeyPatch, *, status: Any = None) -> FakeServer:
    fake = FakeServer()
    fake.route("api/v1/system/status", status or fixture("lidarr", "system_status"))
    for name in ("artist", "qualityprofile", "metadataprofile", "rootfolder", "tag"):
        fake.route(f"api/v1/{name}", fixture("lidarr", name))
    fake.route("api/v1/album", lambda r: fixture("lidarr", f"album_{query(r)['artistId']}"))
    fake.route("api/v1/history/since", fixture("lidarr", "history_since"))
    for secret in ("downloadclient", "indexer", "importlist", "notification", "config/host"):
        fake.route(f"api/v1/{secret}", [{"password": "never-read", "apiKey": "never-read"}])
    return fake.install(monkeypatch)


__all__ = ["ALICE", "API_KEY", "BOB", "BOB_KEY", "FIXTURES", "JELLYFIN_KEY", "LAN_IP", "LIDARR_KEY", "PASSWORD", "PLEX_TOKEN", "FakeServer", "LogCapture", "captured_logs", "context", "fixture", "jellyfin_server", "lidarr_server", "navidrome", "plain_subsonic", "plex_server", "query", "records", "source", "subsonic_failed", "subsonic_ok", "subsonic_songs"]  # fmt: skip
