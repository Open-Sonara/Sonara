"""Phase 14: API keys, Now Playing, the public profile, widgets and real-time events."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.api import connect_ws
from sonara.core.timeutil import utcnow
from sonara.models import ApiKey, LibraryScan, User
from sonara.services import connect, events
from sonara.services.library import scanner
from tests.audio import make_mp3, png_bytes
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration


@pytest.fixture
def setup(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    make_mp3(music_dir / "a.mp3", title="Midnight <Reverie>", artist="Example Artist", album="After Hours",
             genre="Electronic", seconds=200, picture=png_bytes((20, 40, 60), size=300))  # fmt: skip
    make_mp3(
        music_dir / "b.mp3", title="Rude Song", artist="Loud Band", album="Noise", explicit=True, seconds=180
    )
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return {"admin": admin, "tracks": tracks, "user_id": user.id, "client": client}


def play(user_id: uuid.UUID, track_id: str, *, playing: bool = True, position: int = 84_200) -> uuid.UUID:
    device = uuid.uuid4()
    connect.save_state(user_id, device, {"track_id": track_id, "position_ms": position, "duration_ms": 200_000,
                                         "playing": playing, "shuffle": False, "repeat": "off"})  # fmt: skip
    return device


def bearer(client: TestClient, token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_api_keys_are_scoped(setup: dict[str, Any], db: Session) -> None:
    admin: ApiClient = setup["admin"]
    client: TestClient = setup["client"]
    assert admin.post("/api/v1/me/api-keys", json={"name": "bad", "scopes": ["root"]}).status_code == 422
    r = admin.post("/api/v1/me/api-keys", json={"name": "bot", "scopes": ["library:read", "playback:read"]})
    assert r.status_code == 201, r.text
    token, key_id = r.json()["token"], r.json()["id"]
    assert token.startswith("snr_") and r.json()["prefix"] == token[:12]
    listed = admin.get("/api/v1/me/api-keys").json()["items"]
    assert "token" not in listed[0] and listed[0]["scopes"] == ["library:read", "playback:read"]

    fresh = TestClient(client.app)  # no cookies: only the key
    assert fresh.get("/api/v1/tracks", headers=bearer(client, token)).status_code == 200
    assert fresh.get("/api/v1/me/now-playing", headers=bearer(client, token)).status_code == 200
    no_scope = fresh.get("/api/v1/playlists", headers=bearer(client, token))
    assert (
        no_scope.status_code == 403
        and no_scope.json()["error"]["details"]["missing_scope"] == "playlists:read"
    )
    assert (
        fresh.post("/api/v1/playlists", json={"name": "x"}, headers=bearer(client, token)).status_code == 403
    )
    assert fresh.get("/api/v1/users", headers=bearer(client, token)).status_code == 403  # never with keys
    assert fresh.get("/api/v1/me/api-keys", headers=bearer(client, token)).status_code == 403
    assert fresh.get("/api/v1/auth/sessions", headers=bearer(client, token)).status_code == 403
    db.expire_all()
    assert db.get(ApiKey, uuid.UUID(key_id)).last_used_at is not None  # type: ignore[union-attr]

    assert admin.delete(f"/api/v1/me/api-keys/{key_id}").json()["revoked_at"] is not None
    assert admin.delete(f"/api/v1/me/api-keys/{key_id}").status_code == 204  # revoked keys can be removed
    assert all(k["id"] != key_id for k in admin.get("/api/v1/me/api-keys").json()["items"])
    assert fresh.get("/api/v1/tracks", headers=bearer(client, token)).status_code == 401
    expired = admin.post(
        "/api/v1/me/api-keys", json={"name": "old", "scopes": ["library:read"], "expires_in_days": 1}
    ).json()
    key = db.get(ApiKey, uuid.UUID(expired["id"]))
    assert key is not None
    key.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert fresh.get("/api/v1/tracks", headers=bearer(client, expired["token"])).status_code == 401


def test_now_playing_private_and_public(setup: dict[str, Any], db: Session) -> None:
    admin: ApiClient = setup["admin"]
    client: TestClient = setup["client"]
    song = setup["tracks"]["Midnight <Reverie>"]
    assert admin.get("/api/v1/me/now-playing").json() == {"playing": False, "status": "stopped", "track": None,
                                                         "playback": None, "music_video": {"available": False}}  # fmt: skip
    play(setup["user_id"], song["id"])
    mine = admin.get("/api/v1/me/now-playing").json()
    assert mine["playing"] and mine["status"] == "playing" and mine["track"]["title"] == "Midnight <Reverie>"
    assert (
        mine["track"]["artists"][0]["name"] == "Example Artist"
        and mine["track"]["album"]["name"] == "After Hours"
    )
    assert mine["playback"]["position_ms"] == 84_200 and mine["playback"]["started_at"] and "device" in mine

    # Public sharing is off until the user turns it on, under a handle they choose.
    public = TestClient(client.app)
    assert public.get("/api/v1/public/users/admin/now-playing").status_code == 404
    profile = admin.get("/api/v1/me/public-profile").json()
    assert profile["now_playing"] is False and profile["hide_explicit"] is True and profile["handle"] is None
    assert (
        admin.put("/api/v1/me/public-profile", json=profile).status_code == 200
    )  # a GET response round-trips
    assert admin.put("/api/v1/me/public-profile", json={"handle": "No Spaces!"}).status_code == 422
    r = admin.put("/api/v1/me/public-profile", json={"handle": "dj-zoe", "now_playing": True})
    assert r.status_code == 200, r.text
    shared = public.get("/api/v1/public/users/DJ-Zoe/now-playing").json()
    assert shared["playing"] and "device" not in shared and "volume" not in shared["playback"]
    assert "/api/v1/public/artwork/" in shared["track"]["album"]["artwork_url"]
    art = shared["track"]["album"]["artwork_url"].split("/api/v1", 1)[1]
    assert public.get(f"/api/v1{art}").status_code == 200
    assert public.get(f"/api/v1{art.split('?')[0]}?sig=forged").status_code == 404
    assert public.get("/api/v1/public/users/dj-zoe/recently-played").status_code == 404  # history not shared
    assert public.get("/api/v1/public/users/dj-zoe/statistics").status_code == 404
    svg = public.get("/api/v1/public/users/dj-zoe/now-playing.svg")
    assert svg.headers["content-type"].startswith("image/svg+xml") and "Midnight &lt;Reverie&gt;" in svg.text

    # Explicit tracks, hidden artists and private sessions are never shown publicly.
    play(setup["user_id"], setup["tracks"]["Rude Song"]["id"])
    assert public.get("/api/v1/public/users/dj-zoe/now-playing").json()["playing"] is False
    play(setup["user_id"], song["id"])
    artist_id = song["artists"][0]["id"]
    admin.put("/api/v1/me/public-profile", json={"hidden_artist_ids": [artist_id]})
    assert public.get("/api/v1/public/users/dj-zoe/now-playing").json()["playing"] is False
    admin.put("/api/v1/me/public-profile", json={"hidden_artist_ids": [], "private_minutes": 60})
    assert admin.get("/api/v1/me/public-profile").json()["private_session"] is True
    assert public.get("/api/v1/public/users/dj-zoe/now-playing").json()["playing"] is False
    admin.put("/api/v1/me/public-profile", json={"private_minutes": 0, "statistics": True})
    assert public.get("/api/v1/public/users/dj-zoe/now-playing").json()["playing"] is True
    assert public.get("/api/v1/public/users/dj-zoe/statistics").json()["range"] == "30d"


def test_widgets(setup: dict[str, Any]) -> None:
    admin: ApiClient = setup["admin"]
    client: TestClient = setup["client"]
    public = TestClient(client.app)
    assert admin.post("/api/v1/me/widgets", json={"options": {"accent": "red"}}).status_code == 422
    r = admin.post(
        "/api/v1/me/widgets", json={"name": "Site", "options": {"theme": "light", "layout": "compact"}}
    )
    assert r.status_code == 201, r.text
    token, widget_id = r.json()["token"], r.json()["id"]
    assert admin.get("/api/v1/me/widgets").json()["items"][0]["token"] == token  # the owner can see it again
    admin.put("/api/v1/me/public-profile", json={"handle": "listener1", "now_playing": True})
    play(setup["user_id"], setup["tracks"]["Midnight <Reverie>"]["id"])

    data = public.get(f"/api/v1/public/widgets/{token}.json")
    assert data.status_code == 200 and data.headers["access-control-allow-origin"] == "*"
    assert data.json()["now_playing"]["track"]["title"] == "Midnight <Reverie>"
    assert public.get(f"/api/v1/public/widgets/{token}.svg").text.startswith("<svg")
    assert public.get(f"/api/v1/public/widgets/{token}.png").content.startswith(b"\x89PNG")
    page = public.get(f"/api/v1/public/widgets/{token}.html")
    assert "frame-ancestors *" in page.headers["content-security-policy"] and "Now playing" in page.text
    assert "iframe" in public.get(f"/api/v1/public/widgets/{token}.js").text

    # Embedding limited to listed domains.
    admin.patch(
        f"/api/v1/me/widgets/{widget_id}", json={"allowed_domains": ["https://example.com/", "*.blog.dev"]}
    )
    page = public.get(f"/api/v1/public/widgets/{token}.html")
    assert (
        "frame-ancestors 'self' https://example.com https://*.blog.dev"
        in page.headers["content-security-policy"]
    )
    good = public.get(f"/api/v1/public/widgets/{token}.json", headers={"Origin": "https://www.blog.dev"})
    assert good.headers["access-control-allow-origin"] == "https://www.blog.dev"
    bad = public.get(f"/api/v1/public/widgets/{token}.json", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in bad.headers
    assert (
        admin.patch(f"/api/v1/me/widgets/{widget_id}", json={"allowed_domains": ["not a domain"]}).status_code
        == 422
    )

    # Turning public Now Playing off empties every widget; revoking the token removes it.
    admin.put("/api/v1/me/public-profile", json={"now_playing": False})
    assert public.get(f"/api/v1/public/widgets/{token}.json").json()["now_playing"]["playing"] is False
    preview = admin.post(
        "/api/v1/me/widgets/preview", json={"options": {"when_idle": "message", "idle_message": "Quiet"}}
    )
    assert "Quiet" in preview.json()["svg"]
    assert admin.delete(f"/api/v1/me/widgets/{widget_id}").json()["revoked_at"] is not None
    assert public.get(f"/api/v1/public/widgets/{token}.json").status_code == 404


def test_playback_events_and_replay(setup: dict[str, Any]) -> None:
    user_id = setup["user_id"]
    song = setup["tracks"]["Midnight <Reverie>"]["id"]
    device = uuid.uuid4()
    start = events.current_seq(user_id)
    connect_ws._report_state(
        user_id, device, {"track_id": song, "position_ms": 0, "duration_ms": 200_000, "playing": True}
    )
    connect_ws._report_state(
        user_id, device, {"track_id": song, "position_ms": 1000, "duration_ms": 200_000, "playing": False}
    )
    connect_ws._report_state(
        user_id, device, {"track_id": song, "position_ms": 120_000, "duration_ms": 200_000, "playing": False}
    )
    missed, complete = events.since(user_id, start)
    assert complete and [e["type"] for e in missed] == [
        "playback.started",
        "playback.paused",
        "playback.seeked",
    ]
    assert all(e["version"] == 1 and e["session_id"] == str(device) and e["id"] for e in missed)
    assert [e["seq"] for e in missed] == sorted(e["seq"] for e in missed)
    assert events.playback_changes({"track_id": "a", "position_ms": 190_000, "duration_ms": 200_000, "playing": True,
                                    "updated_at": "2026-01-01T00:00:00+00:00", "device_id": "d"},
                                   {"track_id": "b", "position_ms": 0, "playing": True,
                                    "updated_at": "2026-01-01T00:00:10+00:00", "device_id": "d"}) == [
        "playback.completed", "playback.track_changed"]  # fmt: skip

    # The WebSocket: hello and snapshot, permission-checked subscriptions, replay of missed events.
    admin: ApiClient = setup["admin"]
    client: TestClient = setup["client"]
    token = admin.post("/api/v1/me/api-keys", json={"name": "ws", "scopes": ["playback:read"]}).json()[
        "token"
    ]
    with client.websocket_connect("/api/v1/ws", headers={"Authorization": f"Bearer {token}"}) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["heartbeat_s"] == 25 and hello["channels"] == ["playback"]
        snapshot = ws.receive_json()
        assert snapshot["type"] == "snapshot" and snapshot["now_playing"]["track"]["id"] == song
        ws.send_json({"type": "subscribe", "channels": ["playback", "library"], "since": start})
        subscribed = ws.receive_json()
        assert subscribed == {"type": "subscribed", "channels": ["playback"], "denied": ["library"]}
        assert [ws.receive_json()["type"] for _ in range(3)] == [
            "playback.started",
            "playback.paused",
            "playback.seeked",
        ]
        events.bus.deliver(
            user_id, {"type": "library.track_added", "seq": 999, "payload": {}}
        )  # not subscribed
        events.bus.deliver(user_id, {"type": "playback.resumed", "seq": 1000, "payload": {}})
        assert ws.receive_json()["type"] == "playback.resumed"
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

    # Server-sent events need a channel the caller may read.
    stats_only = admin.post("/api/v1/me/api-keys", json={"name": "s", "scopes": ["statistics:read"]}).json()[
        "token"
    ]
    assert (
        TestClient(client.app)
        .get("/api/v1/events", headers={"Authorization": f"Bearer {stats_only}"})
        .status_code
        == 403
    )


def test_public_widget_updates_without_polling(setup: dict[str, Any]) -> None:
    """Acceptance #2: the public widget stream sends Now Playing when playback changes (no polling), and Sonara's
    own widget page listens to it, polling only while the stream is down."""
    import asyncio

    admin: ApiClient = setup["admin"]
    client: TestClient = setup["client"]
    user_id = setup["user_id"]
    song = setup["tracks"]["Midnight <Reverie>"]["id"]
    token = admin.post("/api/v1/me/widgets", json={"name": "Site"}).json()["token"]
    admin.put("/api/v1/me/public-profile", json={"handle": "listener2", "now_playing": True})
    page = TestClient(client.app).get(f"/api/v1/public/widgets/{token}.html").text
    assert f"/public/widgets/{token}/events" in page and "new EventSource(C.events)" in page
    assert "setInterval(refresh,15000)" in page and "poll(false)" in page  # polling only as the fallback

    async def run() -> list[tuple[str, dict[str, Any]]]:
        sent: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        gone = asyncio.Event()
        started = False

        async def receive() -> dict[str, Any]:
            nonlocal started
            if not started:
                started = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            await sent.put(message)

        path = f"/api/v1/public/widgets/{token}/events"
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
                 "headers": [(b"host", b"testserver"), (b"origin", b"https://site.example")],
                 "client": ("127.0.0.1", 50000), "server": ("testserver", 80)}  # fmt: skip
        task = asyncio.create_task(client.app(scope, receive, send))
        start = await asyncio.wait_for(sent.get(), 15)
        assert start["type"] == "http.response.start" and start["status"] == 200
        headers = {k.decode(): v.decode() for k, v in start["headers"]}
        assert (
            headers["content-type"].startswith("text/event-stream") and headers["cache-control"] == "no-store"
        )
        assert headers["access-control-allow-origin"] == "*"
        buffer = b""
        frames: list[tuple[str, dict[str, Any]]] = []

        async def next_frame() -> tuple[str, dict[str, Any]]:
            nonlocal buffer
            while True:
                while b"\n\n" in buffer:
                    raw, buffer = buffer.split(b"\n\n", 1)
                    lines = dict(line.split(": ", 1) for line in raw.decode().splitlines() if ": " in line)
                    if "event" in lines:
                        return lines["event"], json.loads(lines["data"])
                message = await asyncio.wait_for(sent.get(), 15)
                buffer += message.get("body", b"")

        frames.append(await next_frame())  # what is playing right now
        play(user_id, song)  # playback changes …
        events.bus.deliver(user_id, {"type": "playback.started", "seq": 1, "payload": {"track_id": song}})
        frames.append(await next_frame())  # … and the stream says so at once
        gone.set()
        await asyncio.wait_for(task, 15)
        return frames

    frames = asyncio.run(run())
    assert frames[0][0] == "snapshot" and frames[0][1]["now_playing"]["playing"] is False
    assert (
        frames[1][0] == "now_playing"
        and frames[1][1]["now_playing"]["track"]["title"] == "Midnight <Reverie>"
    )
