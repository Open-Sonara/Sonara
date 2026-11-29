"""Acceptance requirement #15: every user preference survives an application restart.

Preferences are set across features through the API, then Sonara "restarts": a fresh application instance with a
new database engine, empty in-process caches and an emptied Redis (nothing a person chose may live only there),
and a new sign-in. Everything must read back exactly as it was.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonara.models import LibraryScan
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ADMIN, ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

READS = (
    "/api/v1/me/preferences",
    "/api/v1/me/workspace",
    "/api/v1/me/library",
    "/api/v1/me/discovery-preferences",
    "/api/v1/me/video-preferences",
    "/api/v1/me/version-preferences",
    "/api/v1/me/notification-settings",
    "/api/v1/me/module-sharing",
    "/api/v1/me/public-profile",
    "/api/v1/recommendations/hidden",
)


def snapshot(api: ApiClient) -> dict[str, Any]:
    out = {}
    for path in READS:
        response = api.get(path)
        assert response.status_code == 200, (path, response.text)
        out[path] = response.json()
    return out


def restart() -> TestClient:
    """A new process, as far as preferences can tell: new engine, new app, no caches, no Redis contents."""
    from sonara.core.redis import get_redis
    from sonara.db import session
    from sonara.main import create_app
    from sonara.providers.catalog import registry
    from sonara.services import events, hooks

    session.get_engine().dispose()
    session.get_sessionmaker.cache_clear()
    session.get_engine.cache_clear()
    get_redis().flushall()
    hooks.forget_targets()
    registry.forget_modules()
    events.forget_module_listeners()
    return TestClient(create_app(), base_url="http://testserver")


def test_preferences_survive_a_restart(client: TestClient, music_dir: Path) -> None:
    make_mp3(music_dir / "one.mp3", title="First Light", artist="Dawn Band", album="Morning", seconds=60)
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    from sonara.db.session import get_sessionmaker

    with get_sessionmaker()() as db:
        for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
            assert scanner.run_scan(scan_id) == "completed"
    track = admin.get("/api/v1/tracks").json()["items"][0]

    # Appearance, theme overrides, playback (sound) settings and streaming quality: the preferences document.
    current = admin.get("/api/v1/me/preferences").json()
    saved = admin.put("/api/v1/me/preferences", json={
        **current, "theme": "light", "accent_color": "#FF5500", "streaming_quality": "custom",
        "custom_bitrate_kbps": 192, "timezone": "Europe/Berlin",
        "preferences": {
            "appearance": {"custom_components": False, "overrides": {"seek_bar": {"style": "wave", "height": 6}}},
            "playback": {"crossfade_s": 6, "normalization": "track", "normalization_gain_db": 2, "speed": 1.25,
                         "autoplay": False},
            "home": {"hidden_sections": ["recently_added"]},
        },
    })  # fmt: skip
    assert saved.status_code == 200, saved.text
    assert admin.put("/api/v1/me/module-sharing", json={"share_activity": True}).status_code == 200

    # Workspace: the live layout, a saved layout, panel preferences, mobile tabs.
    assert admin.post("/api/v1/me/workspace/presets/simple_sidebar/apply").status_code == 200
    assert (
        admin.patch(
            "/api/v1/me/workspace/layout", json={"left": {"width": 320}, "right": {"open": True}}
        ).status_code
        == 200
    )
    assert (
        admin.post("/api/v1/me/workspace/layouts", json={"name": "Evenings", "activate": False}).status_code
        == 201
    )
    assert (
        admin.put(
            "/api/v1/me/workspace/panels/library", json={"sort": "recent_played", "filter": "playlists"}
        ).status_code
        == 200
    )
    assert (
        admin.put(
            "/api/v1/me/workspace/panels/mobile_nav", json={"tabs": ["home", "library", "rewind"]}
        ).status_code
        == 200
    )

    # Sidebar: order, folders and pins.
    ids = [admin.post("/api/v1/playlists", json={"name": n}).json()["id"] for n in ("Gym", "Chill", "Work")]
    gym, chill, work = (f"playlist:{i}" for i in ids)
    assert admin.post("/api/v1/me/library/move", json={"key": work, "before": "liked"}).status_code == 204
    folder = admin.post("/api/v1/playlist-folders", json={"name": "Moods"}).json()["id"]
    assert admin.post("/api/v1/me/library/move", json={"key": chill, "folder_id": folder}).status_code == 204
    assert admin.put("/api/v1/me/library/pins", params={"key": gym}).status_code == 204

    # Discovery, videos, versions, notifications, public sharing, hidden recommendations.
    discovery = admin.get("/api/v1/me/discovery-preferences").json()
    assert admin.put("/api/v1/me/discovery-preferences", json={
        **discovery, "interests": {"genres": ["Jazz"], "artists": ["Dawn Band"]}, "exclude_owned": False,
        "original_mode": "wishlist", "min_confidence": 0.9}).status_code == 200  # fmt: skip
    assert (
        admin.put("/api/v1/me/video-preferences", json={"prefer_video": True, "quality": "720p"}).status_code
        == 200
    )
    assert admin.put("/api/v1/me/version-preferences", json={"mode": "prefer_original", "explicit": "clean",
                                                              "separate_versions": True}).status_code == 200  # fmt: skip
    assert (
        admin.put("/api/v1/me/notification-settings", json={"muted": ["imports", "library"]}).status_code
        == 200
    )
    assert (
        admin.put(
            "/api/v1/me/public-profile", json={"handle": "dawnlistener", "now_playing": True}
        ).status_code
        == 200
    )
    assert (
        admin.post(
            "/api/v1/recommendations/hidden", json={"entity_type": "track", "entity_id": track["id"]}
        ).status_code
        == 204
    )

    before = snapshot(admin)
    assert before["/api/v1/me/preferences"]["preferences"]["playback"]["crossfade_s"] == 6
    assert before["/api/v1/me/workspace"]["layout"]["left"]["width"] == 320
    assert before["/api/v1/me/library"]["items"][0]["key"] == gym

    with restart() as fresh:
        again = login(fresh, ADMIN["username"], ADMIN["password"])
        after = snapshot(again)
    assert after == before
