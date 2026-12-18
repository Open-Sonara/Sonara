"""The administration overview, configuration export, and per-user content restrictions."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, LibraryScan
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration


@pytest.fixture
def library(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    make_mp3(
        music_dir / "kids" / "1.mp3", title="Sunny Song", artist="Tiny Band", album="Playtime", seconds=60
    )
    make_mp3(music_dir / "kids" / "2.mp3", title="Rude Song", artist="Tiny Band", album="Playtime", track="2/10",
             explicit=True, seconds=60)  # fmt: skip
    make_mp3(music_dir / "kids" / "3.mp3", title="Only Rude", artist="Loud Kid", album="Oops", explicit=True,
             seconds=60)  # fmt: skip
    make_mp3(
        music_dir / "main" / "1.mp3", title="Grown Up Song", artist="Adult Band", album="Taxes", seconds=60
    )
    admin = complete_setup(client)
    roots = {}
    for name in ("kids", "main"):
        r = admin.post("/api/v1/library/roots", json={"name": name, "path": str(music_dir / name)})
        assert r.status_code == 201, r.text
        roots[name] = r.json()["id"]
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    return {"admin": admin, "roots": roots, "tracks": tracks}


def test_admin_overview_and_config_export(
    app: Any, library: dict[str, Any], db: Session, monkeypatch: Any
) -> None:
    from sonara.core.config import get_settings
    from sonara.services import scheduling

    admin: ApiClient = library["admin"]
    admin.post("/api/v1/playlists", json={"name": "P"})
    admin.post(
        "/api/v1/users", json={"username": "mgr", "password": "mgr-password-1", "roles": ["library_manager"]}
    )
    scheduling.ensure_system_schedules(db)
    scheduling.record_result(db, "lyrics.fetch", None, error="LRCLIB timed out")
    db.commit()

    o = admin.get("/api/v1/admin/overview").json()
    assert o["library"] | {} == {**o["library"], "tracks": 4, "missing_tracks": 0, "albums": 3, "artists": 3,
                                 "playlists": 1, "audio_files": 4}  # fmt: skip
    assert o["library"]["audio_bytes"] > 0
    # the library page's own totals (Phase 43): files that aren't in the library any more are in neither
    for status in ("missing", "trashed", "retired"):
        row = db.scalars(select(AudioFile).where(AudioFile.status == "present")).first()
        assert row is not None
        row.status = status
        db.commit()
        stats = admin.get("/api/v1/library/stats").json()
        shown = admin.get("/api/v1/admin/overview").json()["library"]
        assert (shown["tracks"], shown["albums"], shown["artists"], shown["audio_bytes"]) == (
            stats["tracks"], stats["albums"], stats["artists"], stats["size_bytes"])  # fmt: skip
        row.status = "present"
        db.commit()
    assert (o["people"]["users"], o["people"]["active_users"]) == (2, 2)
    assert o["people"]["signed_in_last_24h"] == 1
    assert o["playback"] == {"devices_online": 0, "users_online": 0, "playing_now": 0}
    assert o["jobs"]["downloads"] == {
        "queued": 0,
        "running": 0,
        "awaiting_approval": 0,
        "failed_last_7_days": 0,
    }
    assert o["jobs"]["last_scan"]["state"] == "completed"
    assert [t["task"] for t in o["jobs"]["failing_tasks"]] == ["lyrics.fetch"]

    monkeypatch.setattr(get_settings(), "lastfm_api_key", "super-secret-lastfm-key")
    r = admin.get("/api/v1/admin/config/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    exported = json.loads(r.content)
    assert exported["format"] == "sonara-configuration"
    assert {"audio", "library", "notifications", "oidc", "lyrics"} <= set(exported["settings"])
    assert exported["deployment"]["lastfm_api_key_set"] is True
    assert "super-secret-lastfm-key" not in r.text

    with TestClient(app, base_url="http://testserver") as c:
        mgr = login(c, "mgr", "mgr-password-1")
        assert mgr.get("/api/v1/admin/overview").status_code == 200  # system.view
        assert mgr.get("/api/v1/admin/config/export").status_code == 403  # needs system.manage


def test_content_restrictions(app: Any, library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    t, roots = library["tracks"], library["roots"]
    kid_user = admin.post("/api/v1/users", json={"username": "kid", "password": "kid-password-1",
                                                "roles": ["restricted"]}).json()  # fmt: skip
    assert kid_user["restrictions"] == {"hide_explicit": False, "library_root_ids": []}
    url = f"/api/v1/users/{kid_user['id']}"
    assert admin.patch(url, json={"restrictions": {"library_root_ids": [kid_user["id"]]}}).status_code == 422
    r = admin.patch(url, json={"restrictions": {"hide_explicit": True, "library_root_ids": [roots["kids"]]}})
    assert r.status_code == 200, r.text
    assert r.json()["restrictions"] == {"hide_explicit": True, "library_root_ids": [roots["kids"]]}
    shared = admin.post("/api/v1/playlists", json={"name": "Family", "visibility": "authenticated", "track_ids": [
        t["Grown Up Song"]["id"], t["Sunny Song"]["id"], t["Rude Song"]["id"]]}).json()  # fmt: skip

    with TestClient(app, base_url="http://testserver") as c:
        kid = login(c, "kid", "kid-password-1")
        assert [x["title"] for x in kid.get("/api/v1/tracks").json()["items"]] == ["Sunny Song"]
        assert [a["title"] for a in kid.get("/api/v1/albums").json()["items"]] == ["Playtime"]
        assert [a["name"] for a in kid.get("/api/v1/artists").json()["items"]] == ["Tiny Band"]
        album = kid.get(f"/api/v1/albums/{t['Sunny Song']['album']['id']}").json()
        assert [x["title"] for x in album["tracks"]] == ["Sunny Song"]
        for hidden in ("Rude Song", "Grown Up Song"):
            track_id = t[hidden]["id"]
            assert kid.get(f"/api/v1/tracks/{track_id}").status_code == 404
            assert kid.get(f"/api/v1/tracks/{track_id}/stream").status_code == 404
            assert kid.get(f"/api/v1/tracks/{track_id}/lyrics").status_code == 404
        assert kid.get(f"/api/v1/albums/{t['Grown Up Song']['album']['id']}").status_code == 404
        assert kid.get(f"/api/v1/artists/{t['Only Rude']['artists'][0]['id']}").status_code == 404
        found = kid.get("/api/v1/search", params={"q": "song"}).json()
        assert [x["title"] for x in found["tracks"]] == ["Sunny Song"]
        assert [
            s["label"] for s in kid.get("/api/v1/search/suggest", params={"q": "gro"}).json()["items"]
        ] == []
        entries = kid.get(f"/api/v1/playlists/{shared['id']}/entries").json()["items"]
        assert [e["track"]["title"] for e in entries] == ["Sunny Song"]
        queue = kid.put("/api/v1/playback/queue", json={"track_ids": [x["id"] for x in t.values()]}).json()
        assert [x["title"] for x in queue["tracks"]] == ["Sunny Song"]
        event = {"client_event_id": "e1", "track_id": t["Rude Song"]["id"], "started_at": (utcnow() - timedelta(minutes=1)).isoformat(),
                 "played_ms": 1000}  # fmt: skip
        assert kid.post("/api/v1/playback/events", json=event).status_code == 404
        # Everything else keeps working inside the restriction (and never mentions hidden music).
        sunny = t["Sunny Song"]
        pages = ["/api/v1/recommendations/home", f"/api/v1/radio/track/{sunny['id']}",
                 f"/api/v1/radio/artist/{sunny['artists'][0]['id']}", f"/api/v1/artists/{sunny['artists'][0]['id']}/related",
                 "/api/v1/statistics/overview", "/api/v1/statistics/artists", "/api/v1/search/extras?q=song",
                 "/api/v1/genres", "/api/v1/eras", "/api/v1/moods", "/api/v1/me/history", "/api/v1/playback/queue"]  # fmt: skip
        for page in pages:
            r = kid.get(page)
            assert r.status_code == 200, (page, r.text)
            assert "Grown Up" not in r.text and "Rude" not in r.text, page

    # Everyone else sees everything; lifting the restrictions gives the kid the whole library back.
    assert len(admin.get("/api/v1/tracks").json()["items"]) == 4
    admin.patch(url, json={"restrictions": {"hide_explicit": False, "library_root_ids": []}})
    with TestClient(app, base_url="http://testserver") as c:
        kid = login(c, "kid", "kid-password-1")
        assert len(kid.get("/api/v1/tracks").json()["items"]) == 4
