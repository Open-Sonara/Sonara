"""Phase 7b: personal collections, radio, related artists, hiding and cold start."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFeatures,
    Favorite,
    LibraryScan,
    ListeningEvent,
    Track,
    User,
    UserTrackStatistics,
)
from sonara.services.analysis.features import ANALYZER_VERSION
from sonara.services.discovery import library_index
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

# (artist, genre, mood, energy, bpm, year) — five tracks per artist
ARTISTS = [
    ("Neon Unit", "House", "Energetic", 0.85, 124.0, 2015),
    ("Grid Runner", "House", "Energetic", 0.8, 126.0, 2017),
    ("Pulse Theory", "Techno", "Energetic", 0.9, 130.0, 2019),
    ("Iron Coast", "Hard Rock", "Aggressive", 0.9, 140.0, 2004),
    ("Steel Valley", "Hard Rock", "Aggressive", 0.85, 136.0, 2006),
    ("Calm Co", "Jazz", "Relaxed", 0.2, 80.0, 1962),
    ("Blue Room", "Jazz", "Relaxed", 0.25, 84.0, 1965),
]


def build(root: Path) -> None:
    for artist, genre, _mood, *_ in ARTISTS:
        for n in range(1, 6):
            make_mp3(root / artist / f"{n:02d}.mp3", title=f"{artist} Song {n}", artist=artist, album=f"{artist} LP",
                     track=f"{n}/5", year="2000", genre=genre)  # fmt: skip
    make_mp3(
        root / "collab" / "01.mp3",
        title="Together",
        artist=["Neon Unit", "Grid Runner"],
        album="Split",
        genre="House",
    )


def add_mood_tags(db: Session) -> None:
    """Give tracks moods through their embedded source, then classify (stands in for MOOD tags)."""
    from sonara.models import TrackSource
    from sonara.services.metadata import categories

    mood_of = {a: m for a, _, m, *_ in ARTISTS}
    tracks = list(db.scalars(select(Track)))
    for track in tracks:
        artist = track.title.rsplit(" Song", 1)[0]
        if artist in mood_of:
            source = db.get(TrackSource, (track.id, "embedded"))
            assert source is not None
            source.values = {**source.values, "moods": [mood_of[artist]]}
    db.flush()
    categories.classify_tracks(db, [t.id for t in tracks])


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    build(music_dir)
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    features = {a: (e, b, y) for a, _, _, e, b, y in ARTISTS}
    for track in db.scalars(select(Track)):
        artist = track.title.rsplit(" Song", 1)[0]
        if artist in features:
            energy, bpm, year = features[artist]
            track.release_year = year
            db.add(AudioFeatures(audio_file_id=track.primary_audio_file_id, analyzer_version=ANALYZER_VERSION,
                                 status="ok", file_size=1, file_mtime=utcnow(), bpm=bpm, energy=energy,
                                 danceability=energy, camelot="8A"))  # fmt: skip
    add_mood_tags(db)
    db.commit()
    library_index.clear_cache()
    return admin


def by_title(db: Session) -> dict[str, Track]:
    return {t.title: t for t in db.scalars(select(Track))}


def listen(
    db: Session, user: User, track: Track, *, days_ago: float, skipped: bool = False, n: int = 1
) -> None:
    for i in range(n):
        db.add(ListeningEvent(user_id=user.id, track_id=track.id, client_event_id=f"{track.id}-{days_ago}-{i}-{skipped}",
                              started_at=utcnow() - timedelta(days=days_ago, minutes=i), played_ms=60000,
                              counted=not skipped, completed=not skipped, skipped=skipped))  # fmt: skip


def warm_up(db: Session) -> User:
    """The admin loves house: lots of recent plays, likes; some old rock favourites; a skipped jazz track."""
    admin = db.scalar(select(User).where(User.username == "admin"))
    assert admin is not None
    tracks = by_title(db)
    for n in range(1, 4):
        listen(db, admin, tracks[f"Neon Unit Song {n}"], days_ago=2, n=4)
        listen(db, admin, tracks[f"Grid Runner Song {n}"], days_ago=5, n=3)
        db.add(Favorite(user_id=admin.id, entity_type="track", entity_id=tracks[f"Neon Unit Song {n}"].id))
    for n in range(1, 4):
        listen(db, admin, tracks[f"Iron Coast Song {n}"], days_ago=300, n=5)  # loved long ago
    listen(db, admin, tracks["Calm Co Song 1"], days_ago=1, skipped=True)
    db.commit()
    library_index.clear_cache()
    return admin


def home(api: ApiClient, **params: Any) -> dict[str, Any]:
    r = api.get("/api/v1/recommendations/home", params=params)
    assert r.status_code == 200, r.text
    return dict(r.json())


def mix(api: ApiClient, mix_id: str) -> list[dict[str, Any]]:
    r = api.get(f"/api/v1/mixes/{mix_id}")
    assert r.status_code == 200, r.text
    return list(r.json()["tracks"])


def artists_of(tracks: list[dict[str, Any]]) -> Counter[str]:
    return Counter(t["artists"][0]["name"] for t in tracks)


def test_cold_start(lib: ApiClient) -> None:
    data = home(lib)
    assert data["cold_start"] is True
    sections = {s["id"]: s for s in data["sections"]}
    assert [m["title"] for m in sections["made-for-you"]["mixes"]] == ["Start here"]
    assert "new" in sections and len(sections["new"]["tracks"]) == 12
    start = mix(lib, "discover")
    assert max(artists_of(start).values()) == 1  # one track per artist for a first look
    assert {m["kind"] for s in data["sections"] for m in s["mixes"]} >= {"mood_mix"}


def test_personal_collections(lib: ApiClient, db: Session) -> None:
    warm_up(db)
    data = home(lib, refresh=True)
    assert data["cold_start"] is False
    sections = {s["id"]: s for s in data["sections"]}
    cards = {m["id"]: m for m in sections["made-for-you"]["mixes"]}
    assert "daily-1" in cards and cards["daily-1"]["subtitle"].startswith(("House", "Electronic"))
    daily = mix(lib, "daily-1")
    # Only three electronic artists exist, so up to five each fit (a big library keeps the 2-per-artist rule).
    assert len(daily) >= 8 and max(artists_of(daily).values()) <= 5
    assert {t["artists"][0]["name"] for t in daily} >= {"Neon Unit", "Grid Runner"}
    played = {f"Neon Unit Song {n}" for n in range(1, 4)} | {f"Grid Runner Song {n}" for n in range(1, 4)}
    discover = mix(lib, "discover")
    assert not played & {t["title"] for t in discover}
    assert "Calm Co Song 1" not in {t["title"] for t in discover}  # skipped recently
    repeat = [t["title"] for t in mix(lib, "on-repeat")]
    assert repeat[:3] == [f"Neon Unit Song {n}" for n in (1, 2, 3)] or set(repeat[:3]) == {
        f"Neon Unit Song {n}" for n in (1, 2, 3)}  # fmt: skip
    rewind = {t["title"] for t in mix(lib, "repeat-rewind")}
    assert rewind == {f"Iron Coast Song {n}" for n in (1, 2, 3)}
    assert any(m["kind"] == "mood_mix" for s in data["sections"] for m in s["mixes"])
    # Cached for the day; refresh regenerates.
    assert home(lib)["sections"] == data["sections"]
    # Saving a mix gives an ordinary playlist.
    saved = lib.post("/api/v1/mixes/daily-1/save", json={})
    assert saved.status_code == 201 and saved.json()["entry_count"] == len(daily)
    assert lib.get("/api/v1/mixes/nope").status_code == 404


def test_diversity_preference(lib: ApiClient, db: Session) -> None:
    warm_up(db)
    prefs = lib.get("/api/v1/me/preferences").json()
    prefs["preferences"] = {"discovery": {"diversity": "high", "on_repeat_days": 7}}
    assert lib.put("/api/v1/me/preferences", json=prefs).status_code == 200
    lib.post("/api/v1/mixes/refresh")
    assert max(artists_of(mix(lib, "discover")).values()) == 1
    assert home(lib)["sections"][1]["subtitle"] == "Your most played in the last 7 days"


def test_radio_and_related(lib: ApiClient, db: Session) -> None:
    warm_up(db)
    tracks = by_title(db)
    seed = tracks["Neon Unit Song 4"]
    radio = lib.get(f"/api/v1/radio/track/{seed.id}", params={"limit": 15}).json()["tracks"]
    assert radio[0]["id"] == str(seed.id)
    house = {"Neon Unit", "Grid Runner", "Pulse Theory"}
    assert (
        sum(1 for t in radio[1:8] if t["artists"][0]["name"] in house) >= 5
    )  # similar sound and genre first
    more = lib.get(f"/api/v1/radio/track/{seed.id}", params={"limit": 10,
                                                             "exclude": [t["id"] for t in radio]}).json()["tracks"]  # fmt: skip
    assert not {t["id"] for t in more} & {t["id"] for t in radio}
    neon = next(
        a
        for a in lib.get("/api/v1/artists", params={"limit": 50}).json()["items"]
        if a["name"] == "Neon Unit"
    )
    related = lib.get(f"/api/v1/artists/{neon['id']}/related").json()["items"]
    assert related[0]["name"] == "Grid Runner"
    assert "appears on the same tracks" in related[0]["reasons"]
    assert "Calm Co" not in {r["name"] for r in related[:3]}
    artist_radio = lib.get(f"/api/v1/radio/artist/{neon['id']}", params={"limit": 20}).json()["tracks"]
    assert {t["artists"][0]["name"] for t in artist_radio} & {"Neon Unit"}
    assert lib.get("/api/v1/radio/track/00000000-0000-4000-8000-000000000000").status_code == 404


def test_hiding(lib: ApiClient, db: Session) -> None:
    warm_up(db)
    tracks = by_title(db)
    pulse = next(
        a
        for a in lib.get("/api/v1/artists", params={"limit": 50}).json()["items"]
        if a["name"] == "Pulse Theory"
    )
    assert (
        lib.post(
            "/api/v1/recommendations/hidden", json={"entity_type": "artist", "entity_id": pulse["id"]}
        ).status_code
        == 204
    )
    hidden_track = tracks["Grid Runner Song 5"]
    assert lib.post("/api/v1/recommendations/hidden", json={"entity_type": "track",
                                                            "entity_id": str(hidden_track.id)}).status_code == 204  # fmt: skip
    listed = lib.get("/api/v1/recommendations/hidden").json()["items"]
    assert {h["name"] for h in listed} == {"Pulse Theory", "Grid Runner Song 5"}
    titles = {t["title"] for m in ("discover", "daily-1") for t in mix(lib, m)}
    assert not any(t.startswith("Pulse Theory") for t in titles)
    assert "Grid Runner Song 5" not in titles
    radio = lib.get(f"/api/v1/radio/track/{tracks['Neon Unit Song 4'].id}").json()["tracks"]
    assert not any(t["artists"][0]["name"] == "Pulse Theory" for t in radio)
    assert lib.delete(f"/api/v1/recommendations/hidden/artist/{pulse['id']}").status_code == 204
    assert {h["name"] for h in lib.get("/api/v1/recommendations/hidden").json()["items"]} == {
        "Grid Runner Song 5"
    }


def test_recommendations_are_personal(lib: ApiClient, client: TestClient, db: Session) -> None:
    warm_up(db)
    invite = lib.post("/api/v1/users", json={"username": "listener", "password": "listener-pass-123",
                                              "roles": ["user"]})  # fmt: skip
    assert invite.status_code == 201, invite.text
    other = db.scalar(select(User).where(User.username == "listener"))
    assert other is not None
    for track in by_title(db).values():
        if track.title.startswith("Calm Co"):
            db.add(UserTrackStatistics(user_id=other.id, track_id=track.id, play_count=3))
            listen(db, other, track, days_ago=1, n=2)
    db.commit()
    library_index.clear_cache()
    listener = login(client, "listener", "listener-pass-123")
    theirs = home(listener)
    assert theirs["cold_start"] is False
    daily = mix(listener, "daily-1")
    assert artists_of(daily).most_common(1)[0][0] in {"Calm Co", "Blue Room"}


def test_related_artists_show_the_picture_their_pages_show(lib: ApiClient, db: Session) -> None:
    """An artist without a picture of its own shows one of its album covers on its page; "Fans also like" (and Your
    Library) show that same cover instead of a placeholder."""
    import hashlib

    from sonara.models import Album, Artist, Artwork

    warm_up(db)
    grid = db.scalar(select(Artist).where(Artist.name == "Grid Runner"))
    assert grid is not None and grid.artwork_id is None
    art = Artwork(sha256=hashlib.sha256(b"grid-runner-cover").digest(), mime_type="image/jpeg", width=10, height=10,
                  storage_path="covers/grid.jpg", source="embedded")  # fmt: skip
    db.add(art)
    db.flush()
    for album in db.scalars(select(Album).where(Album.album_artist_id == grid.id)):
        album.artwork_id = art.id
    db.commit()
    page = lib.get(f"/api/v1/artists/{grid.id}").json()
    assert page["artwork_url"] and str(art.id) in page["artwork_url"]
    neon = db.scalar(select(Artist).where(Artist.name == "Neon Unit"))
    assert neon is not None
    related = {r["name"]: r for r in lib.get(f"/api/v1/artists/{neon.id}/related").json()["items"]}
    assert related["Grid Runner"]["artwork_url"] == page["artwork_url"]
    # The library's artist entries use the same picture once the artist is followed.
    assert (
        lib.post("/api/v1/me/following", json={"name": "Grid Runner", "artist_id": str(grid.id)}).status_code
        == 201
    )
    items = lib.get("/api/v1/me/library").json()["items"]
    entry = next((i for i in items if i.get("id") == str(grid.id)), None)
    assert entry is not None and entry["artwork_url"] == page["artwork_url"]
