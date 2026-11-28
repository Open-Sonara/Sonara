"""Listening statistics, Sonara Wrapped, the personal data export and deleting recent history."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import LibraryScan, ListeningEvent, User, UserTrackStatistics
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration


@pytest.fixture
def listened(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    make_mp3(music_dir / "a1.mp3", title="Anthem", artist="Ava", album="Rise", genre="Rock", seconds=200)
    make_mp3(music_dir / "a2.mp3", title="Ballad", artist="Ava", album="Rise", track="2/10", genre="Rock",
             seconds=200)  # fmt: skip
    make_mp3(music_dir / "b1.mp3", title="Circuit (feat. Ava)", artist="Bea", album="Wires", genre="Electronic",
             seconds=200)  # fmt: skip
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t["title"]: t["id"] for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None

    noon = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    if noon > utcnow():
        noon -= timedelta(days=1)  # keep every event in the past
    events: list[tuple[str, datetime, int, bool, bool]] = []  # title, start, played_ms, counted, skipped

    def play(
        title: str, at: datetime, played: int = 200_000, *, counted: bool = True, skipped: bool = False
    ) -> None:
        events.append((title, at, played, counted, skipped))

    # A three-day streak ending at the latest noon, then a gap, then an older two-day run.
    for day in range(3):
        play("Anthem", noon - timedelta(days=day))
    play("Anthem", noon - timedelta(days=1, hours=2))
    play("Ballad", noon - timedelta(days=2))
    play("Circuit (feat. Ava)", noon - timedelta(days=10))
    play("Circuit (feat. Ava)", noon - timedelta(days=11))
    play("Ballad", noon - timedelta(days=11, hours=1), 5_000, counted=False, skipped=True)
    play("Ballad", noon - timedelta(days=12), 4_000, counted=False, skipped=True)
    # Last year, for Wrapped's comparison and the periods list.
    last_year = datetime(noon.year - 1, 6, 15, 12, tzinfo=UTC)
    play("Anthem", last_year)

    for i, (title, at, played, counted, skipped) in enumerate(events):
        db.add(ListeningEvent(user_id=user.id, track_id=uuid.UUID(tracks[title]), client_event_id=f"seed-{i}",
                              started_at=at, ended_at=at + timedelta(milliseconds=played), played_ms=played,
                              duration_ms=200_000, counted=counted, completed=counted, skipped=skipped))  # fmt: skip
    db.commit()
    return {"admin": admin, "tracks": tracks, "noon": noon, "last_year": last_year, "user_id": user.id}


def test_overview_and_top_lists(listened: dict[str, Any]) -> None:
    admin: ApiClient = listened["admin"]
    noon: datetime = listened["noon"]
    o = admin.get("/api/v1/statistics/overview", params={"range": "30d"}).json()
    assert o["period"]["days"] == 30 and o["period"]["tz"] == "UTC"
    assert o["plays"] == 7 and o["completed"] == 7 and o["skips"] == 2
    assert o["listening_ms"] == 7 * 200_000 + 9_000
    assert (o["tracks"], o["artists"], o["albums"]) == (3, 2, 2)
    assert o["active_days"] == 5
    assert o["daily_average_ms"] == o["listening_ms"] // 30
    assert o["current_streak"] == {"days": 3, "start": (noon - timedelta(days=2)).date().isoformat(),
                                   "end": noon.date().isoformat()}  # fmt: skip
    assert o["longest_streak"]["days"] == 3
    assert o["top_hour"] == 12
    assert o["genre_count"] == 2 and 0 < o["genre_diversity"] < 1
    # Ava and Bea were both first heard within the last 30 days; last year's play makes Ava older for "all".
    assert o["new_artists"] == 1
    assert o["history_enabled"] is True

    seven = admin.get("/api/v1/statistics/overview", params={"range": "7d"}).json()
    assert seven["plays"] == 5 and seven["artists"] == 1

    tracks = admin.get("/api/v1/statistics/tracks", params={"range": "30d"}).json()["items"]
    assert [(t["track"]["title"], t["plays"]) for t in tracks] == [
        ("Anthem", 4),
        ("Circuit (feat. Ava)", 2),
        ("Ballad", 1),
    ]
    skipped = admin.get("/api/v1/statistics/tracks", params={"range": "30d", "order": "skips"}).json()[
        "items"
    ]
    assert [(t["track"]["title"], t["skips"]) for t in skipped] == [("Ballad", 2)]

    # A featured artist counts too: Ava has Anthem, Ballad and her feature on Circuit.
    artists = admin.get("/api/v1/statistics/artists", params={"range": "30d"}).json()["items"]
    assert [(a["artist"]["name"], a["plays"], a["tracks"]) for a in artists] == [("Ava", 7, 3), ("Bea", 2, 1)]
    albums = admin.get("/api/v1/statistics/albums", params={"range": "30d"}).json()["items"]
    assert [(a["album"]["title"], a["album"]["artist"], a["plays"]) for a in albums] == [
        ("Rise", "Ava", 5),
        ("Wires", "Bea", 2),
    ]
    genres = admin.get("/api/v1/statistics/genres", params={"range": "30d"}).json()
    assert [(g["genre"]["name"], g["plays"], g["share"]) for g in genres["items"]] == [
        ("Rock", 5, round(5 / 7, 4)),
        ("Electronic", 2, round(2 / 7, 4)),
    ]
    assert genres["diversity"] == o["genre_diversity"]

    discoveries = admin.get("/api/v1/statistics/discoveries", params={"range": "30d"}).json()["items"]
    assert [(d["artist"]["name"], d["plays"]) for d in discoveries] == [("Bea", 2)]
    everyone = admin.get("/api/v1/statistics/discoveries", params={"range": "all"}).json()["items"]
    assert [d["artist"]["name"] for d in everyone] == ["Bea", "Ava"]


def test_history_buckets_and_time_zones(listened: dict[str, Any]) -> None:
    admin: ApiClient = listened["admin"]
    hours = admin.get("/api/v1/statistics/history", params={"bucket": "hour", "range": "30d"}).json()["items"]
    assert len(hours) == 24 and hours[12]["plays"] == 6 and hours[10]["plays"] == 1
    # Noon UTC is 21:00 in Tokyo.
    tokyo = admin.get("/api/v1/statistics/history",
                      params={"bucket": "hour", "range": "30d", "tz": "Asia/Tokyo"}).json()  # fmt: skip
    assert tokyo["period"]["tz"] == "Asia/Tokyo" and tokyo["items"][21]["plays"] == 6
    days = admin.get("/api/v1/statistics/history", params={"bucket": "day", "range": "30d"}).json()["items"]
    assert len(days) == 30 and sum(d["plays"] for d in days) == 7
    assert days[-1]["key"] == utcnow().date().isoformat()
    weekdays = admin.get("/api/v1/statistics/history", params={"bucket": "weekday", "range": "30d"}).json()
    assert [b["key"] for b in weekdays["items"]] == ["1", "2", "3", "4", "5", "6", "7"]
    years = admin.get("/api/v1/statistics/history", params={"bucket": "year", "range": "all"}).json()["items"]
    assert [y["key"] for y in years] == [str(listened["last_year"].year), str(utcnow().year)]
    assert sum(y["plays"] for y in years) == 8
    assert admin.get("/api/v1/statistics/overview", params={"tz": "Mars/Olympus"}).status_code == 422
    assert admin.get("/api/v1/statistics/overview", params={"month": 3}).status_code == 422


def test_wrapped(listened: dict[str, Any]) -> None:
    admin: ApiClient = listened["admin"]
    last_year = listened["last_year"].year
    periods = admin.get("/api/v1/statistics/wrapped/periods").json()["items"]
    assert periods[-1] == {"year": last_year, "plays": 1, "months": [{"month": 6, "plays": 1}]}

    w = admin.get("/api/v1/statistics/wrapped", params={"year": last_year}).json()
    assert w["available"] is True and w["plays"] == 1 and w["minutes"] == 3
    assert w["period"]["key"] == str(last_year) and len(w["months"]) == 12
    assert w["months"][5] == {"key": f"{last_year}-06", "plays": 1, "listening_ms": 200_000}
    assert w["top_tracks"][0]["track"]["title"] == "Anthem"
    assert w["top_artists"][0]["artist"]["name"] == "Ava"
    assert w["first_play"]["track"]["title"] == "Anthem"
    assert w["busiest_day"]["key"] == f"{last_year}-06-15"
    assert w["new_artists"] == 1 and w["previous_listening_ms"] == 0
    assert w["top_hour"] == 12 and w["top_weekday"] == listened["last_year"].isoweekday()

    june = admin.get("/api/v1/statistics/wrapped", params={"year": last_year, "month": 6}).json()
    assert june["period"]["key"] == f"{last_year}-06" and june["months"] == [] and june["plays"] == 1
    empty = admin.get("/api/v1/statistics/wrapped", params={"year": 2001}).json()
    assert empty["available"] is False and empty["top_tracks"] == [] and empty["first_play"] is None


def test_export_and_delete_recent_history(listened: dict[str, Any], db: Session) -> None:
    admin: ApiClient = listened["admin"]
    t = listened["tracks"]
    admin.post("/api/v1/playlists", json={"name": "Keepers", "track_ids": [t["Anthem"]]})
    admin.put(f"/api/v1/me/favorites/track/{t['Ballad']}")
    admin.put(f"/api/v1/me/ratings/track/{t['Anthem']}", json={"rating": 5})
    # Seed per-track statistics the way playback would have.
    for title, plays in (("Anthem", 5), ("Ballad", 1)):
        db.add(
            UserTrackStatistics(user_id=listened["user_id"], track_id=uuid.UUID(t[title]), play_count=plays)
        )
    db.commit()

    r = admin.get("/api/v1/me/export")
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith('attachment; filename="sonara-admin-')
    data = json.loads(r.content)
    assert data["format"] == "sonara-user-export" and data["account"]["username"] == "admin"
    assert [p["name"] for p in data["playlists"]] == ["Keepers"]
    assert data["playlists"][0]["tracks"][0]["title"] == "Anthem"
    assert [f["title"] for f in data["favorites"]] == ["Ballad"]
    assert data["ratings"][0]["rating"] == 5
    assert len(data["listening_history"]) == 10
    assert {s["title"]: s["plays"] for s in data["track_statistics"]} == {"Anthem": 5, "Ballad": 1}

    # Forget the last five days: the recent streak goes, statistics are rebuilt from what remains.
    since = (listened["noon"] - timedelta(days=5)).isoformat()
    assert admin.delete("/api/v1/me/history", params={"since": since}).status_code == 204
    o = admin.get("/api/v1/statistics/overview", params={"range": "30d"}).json()
    assert o["plays"] == 2 and o["current_streak"]["days"] == 0
    db.expire_all()
    rows = {str(s.track_id): s for s in db.scalars(select(UserTrackStatistics))}
    assert rows[t["Anthem"]].play_count == 1  # last year's play remains
    assert rows[t["Ballad"]].play_count == 0 and rows[t["Ballad"]].skip_count == 2
    assert admin.delete("/api/v1/me/history").status_code == 204
    assert admin.get("/api/v1/statistics/overview", params={"range": "all"}).json()["plays"] == 0


def test_playlist_genre_filter(listened: dict[str, Any]) -> None:
    admin: ApiClient = listened["admin"]
    t = listened["tracks"]
    pl = admin.post("/api/v1/playlists", json={"name": "Mixed", "track_ids": list(t.values())}).json()
    genres = {g["name"]: g["id"] for g in admin.get("/api/v1/genres").json()["items"]}
    rock = admin.get(f"/api/v1/playlists/{pl['id']}/entries", params={"genre_id": genres["Rock"]}).json()[
        "items"
    ]
    assert sorted(e["track"]["title"] for e in rock) == ["Anthem", "Ballad"]
    unknown = admin.get(f"/api/v1/playlists/{pl['id']}/entries", params={"genre_id": str(uuid.uuid4())})
    assert unknown.status_code == 404
