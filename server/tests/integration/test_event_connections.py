"""Open event connections (``/api/v1/ws``, ``/api/v1/events``) and what they were opened with: a key, a widget or a session that is
taken back ends them at once, and what a person hides from others is told to whoever shows it (Phase 44: VS6, VS7, VS8)."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from sonara.services import connect, events
from tests import visualizer_helpers as v
from tests.helpers import ApiClient, complete_setup
from tests.integration.test_connect import close_code, recv, recv_type

pytestmark = pytest.mark.integration


@pytest.fixture
def ana(app: Any, client: TestClient, db: Session) -> ApiClient:
    complete_setup(client)
    v.make_user(db, "ana")
    return v.as_user(app, "ana")


def _key(api: ApiClient, *scopes: str) -> tuple[str, dict[str, str]]:
    made = api.post("/api/v1/me/api-keys", json={"name": "k", "scopes": list(scopes)}).json()
    return made["id"], {"Authorization": f"Bearer {made['token']}"}


def _listens(ws: WebSocketTestSession, *channels: str) -> list[str]:
    ws.send_json({"type": "subscribe", "channels": list(channels)})
    granted: list[str] = recv_type(ws, "subscribed")["channels"]
    return granted


def test_a_key_that_is_revoked_ends_its_event_socket(app: Any, ana: ApiClient) -> None:
    """VS6: it used to go on listening for as long as it stayed open."""
    ident, header = _key(ana, "playback:read")
    other, kept = _key(ana, "playback:read")
    anybody = TestClient(app)
    with (
        anybody.websocket_connect("/api/v1/ws", headers=header) as ws,
        anybody.websocket_connect("/api/v1/ws", headers=kept) as stays,
        ana.client.websocket_connect("/api/v1/ws") as session,
    ):
        for each in (ws, stays, session):
            assert "playback" in _listens(each, "playback")
        assert ana.delete(f"/api/v1/me/api-keys/{ident}").status_code == 200
        assert close_code(ws) == 4401
        for each in (stays, session):  # only that one
            each.send_json({"type": "ping"})
            assert recv_type(each, "pong")
        assert ana.delete(f"/api/v1/me/api-keys/{other}").status_code == 200
        assert close_code(stays) == 4401
    with pytest.raises(WebSocketDisconnect), anybody.websocket_connect("/api/v1/ws", headers=header) as ws:
        recv(ws)


def test_a_session_that_ends_takes_its_event_socket_with_it(app: Any, ana: ApiClient, db: Session) -> None:
    other = v.as_user(app, "ana")
    with (
        ana.client.websocket_connect("/api/v1/ws") as ws,
        other.client.websocket_connect("/api/v1/ws") as stays,
    ):
        for each in (ws, stays):
            _listens(each, "playback")
        assert ana.post("/api/v1/auth/logout").status_code in (200, 204)
        assert close_code(ws) == 4401
        stays.send_json({"type": "ping"})
        assert recv_type(stays, "pong")


def test_a_widget_that_is_taken_back_ends_its_event_socket(app: Any, ana: ApiClient) -> None:
    made = ana.post("/api/v1/me/widgets", json={"name": "Blog"}).json()
    with TestClient(app).websocket_connect(f"/api/v1/ws?widget={made['token']}") as ws:
        assert recv_type(ws, "snapshot")
        assert ana.delete(f"/api/v1/me/widgets/{made['id']}").status_code == 200
        assert close_code(ws) == 4401


def test_an_event_stream_ends_with_its_key(app: Any, ana: ApiClient) -> None:
    ident, header = _key(ana, "playback:read")

    async def run() -> bytes:
        body, calls = b"", 0
        gone = asyncio.Event()

        async def receive() -> dict[str, Any]:
            nonlocal calls
            calls += 1
            if calls == 1:
                return {"type": "http.request", "body": b"", "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            nonlocal body
            body += message.get("body", b"")
            if b"retry:" in message.get("body", b""):  # it's open: now the key goes
                answer = await asyncio.to_thread(ana.delete, f"/api/v1/me/api-keys/{ident}")
                assert answer.status_code == 200

        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": "/api/v1/events", "raw_path": b"/api/v1/events", "query_string": b"channels=playback",
                 "root_path": "", "client": ("127.0.0.1", 50000), "server": ("testserver", 80),
                 "headers": [(b"host", b"testserver"), (b"authorization", header["Authorization"].encode())]}  # fmt: skip
        await asyncio.wait_for(app(scope, receive, send), 15)  # it ends by itself
        gone.set()
        return body

    assert asyncio.run(run()).startswith(b"retry:")


def test_channels_go_with_the_permission(app: Any, ana: ApiClient, db: Session) -> None:
    """Somebody who isn't an administrator any more hears no more of what only administrators may."""
    from sonara.services import accounts

    user, other = (v.make_user(db, name, role="admin") for name in ("ben", "eve"))
    with v.as_user(app, "ben").client.websocket_connect("/api/v1/ws") as ws:
        assert _listens(ws, "vault", "playback") == ["playback", "vault"]
        events.publish(user.id, "vault.job", {"id": "1"})
        assert recv_type(ws, "vault.job")
        accounts.update_user(db, user, actor=other, role_codes=["restricted"])
        db.commit()
        events.publish(user.id, "vault.job", {"id": "2"})
        events.publish(user.id, "playback.paused", {})
        assert recv(ws)["type"] == "playback.paused"


# --- what is hidden from others (VS7, VS8) -------------------------------------------------------------------------------------


def _plays(db: Session, user_id: uuid.UUID, **state: Any) -> str:
    track, device = v.song(db, "Secret song"), uuid.uuid4()
    connect.mark_online(user_id, device, "c")
    connect.set_active(user_id, device)
    connect.save_state(user_id, device, {"track_id": str(track.id), "position_ms": 1, "duration_ms": 200_000,
                                         "playing": True, **state})  # fmt: skip
    return str(track.id)


def test_a_private_session_is_told(app: Any, ana: ApiClient, db: Session) -> None:
    """VS7: widgets on other websites and one's own pages went on showing the song that was playing."""
    me = uuid.UUID(ana.get("/api/v1/auth/me").json()["user"]["id"])
    ana.put("/api/v1/me/public-profile", json={"handle": "ana", "now_playing": True})
    _plays(db, me)
    widget = ana.post("/api/v1/me/widgets", json={"name": "Blog"}).json()["token"]
    with (
        TestClient(app).websocket_connect(f"/api/v1/ws?widget={widget}") as blog,
        ana.client.websocket_connect("/api/v1/ws") as page,
    ):
        assert recv_type(blog, "snapshot")["now_playing"]["track"]["title"] == "Secret song"
        _listens(page, "playback")
        ana.put("/api/v1/me/public-profile", json={"private_minutes": 30})
        assert recv_type(page, "playback.visibility_changed")["payload"] == {"private": True}
        shown = recv_type(blog, "now_playing")["now_playing"]
        assert not shown["playing"] and shown["track"] is None
        ana.put("/api/v1/me/public-profile", json={"private_minutes": 0})
        assert recv_type(page, "playback.visibility_changed")["payload"] == {"private": False}
        assert recv_type(blog, "now_playing")["now_playing"]["track"]["title"] == "Secret song"


def test_modules_arent_told_about_private_sessions(ana: ApiClient, monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[tuple[str, bool]] = []
    real = events.publish

    def publish(
        user_id: uuid.UUID, event_type: str, payload: dict[str, Any], *, to_modules: bool = True
    ) -> Any:
        said.append((event_type, to_modules))
        return real(user_id, event_type, payload, to_modules=to_modules)

    monkeypatch.setattr(events, "publish", publish)
    ana.put("/api/v1/me/public-profile", json={"private_minutes": 30})
    ana.put("/api/v1/me/public-profile", json={"handle": "somebody"})  # nothing to do with what is shown
    assert [s for s in said if s[0] == "playback.visibility_changed"] == [
        ("playback.visibility_changed", False)
    ]


def test_a_hidden_playlist_hides_what_plays_from_it(app: Any, ana: ApiClient, db: Session) -> None:
    """VS8: it was left out of the profile, but its songs showed while they played."""
    me = uuid.UUID(ana.get("/api/v1/auth/me").json()["user"]["id"])
    playlist = ana.post("/api/v1/playlists", json={"name": "Secret"}).json()["id"]
    ana.put(
        "/api/v1/me/public-profile",
        json={"handle": "ana", "now_playing": True, "hidden_playlist_ids": [playlist]},
    )
    anybody = TestClient(app)

    def shown() -> str:
        answer = anybody.get("/api/v1/public/users/ana/now-playing").json()
        return json.dumps(answer)

    _plays(db, me, source_kind="playlist", source_ref=playlist)
    assert "Secret song" not in shown()
    assert ana.get("/api/v1/me/now-playing").json()["track"]["title"] == "Secret song"  # one's own page
    _plays(db, me, source_kind="playlist", source_ref=str(uuid.uuid4()))
    assert "Secret song" in shown()
