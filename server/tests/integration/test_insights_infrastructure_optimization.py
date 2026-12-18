"""Phase 43, what Quality's storage report finds besides the files themselves (58.28): songs played often that are only on this
server, remote copies and videos nobody asks for, places with many requests and places that are nearly full. Also prices set on
the provider in the estimate of a copy job. Expected numbers are worked out by hand."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    MediaAssetLocation,
    MusicVideo,
    StorageLocation,
    Track,
    User,
    UserTrackStatistics,
    VideoFile,
    VideoPlay,
)
from sonara.services.quality import optimize
from sonara.services.storage import capacity
from sonara.services.storage.jobs import migration
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.infrastructure_helpers import GIB, MB, SECRET, location, metric, provider, usage

pytestmark = pytest.mark.integration
URL = "/api/v1/quality/optimization"


def ago(days: int) -> date:
    return utcnow().date() - timedelta(days=days)


def at(days: int) -> datetime:
    return datetime.combine(ago(days), time(1), UTC)


@pytest.fixture
def admin(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> ApiClient:
    monkeypatch.setattr(
        capacity, "_disk", lambda _path, _flavor: None
    )  # this computer's disks aren't the test's
    return complete_setup(client)


def item(api: ApiClient, kind: str) -> dict[str, Any]:
    response = api.get(URL, params={"kinds": kind})
    assert response.status_code == 200, response.text
    [found] = response.json()["items"]
    assert found["kind"] == kind and SECRET not in response.text
    return found  # type: ignore[no-any-return]


def evidence(found: dict[str, Any]) -> list[tuple[str, Any, str, str | None]]:
    return [(e["label"], e["value"], e["unit"], e["name"]) for e in found["evidence"]]


def played(db: Session, user: User, track: Track, times: int, last: int) -> None:
    db.add(UserTrackStatistics(user_id=user.id, track_id=track.id, play_count=times, last_played_at=at(last)))


def copy_of(db: Session, track: Track, place: StorageLocation, *, made: int, size: int = 10 * MB, role: str = "replica",
            protected: bool = False) -> None:  # fmt: skip
    db.add(MediaAssetLocation(asset_type="audio", asset_id=track.primary_audio_file_id, location_id=place.id, role=role, state="present",
                              object_key=f"{SECRET}/{track.id}", size_bytes=size, protected=protected, created_at=at(made)))  # fmt: skip


def sized(db: Session, size: int) -> None:
    db.execute(update(AudioFile).values(size_bytes=size))
    db.commit()


def test_songs_played_often_that_are_only_here(admin: ApiClient, db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    songs = [h.song(db, f"Song {n}", artist="A", file=True) for n in range(9)]
    sized(db, 10 * MB)
    for n, song in enumerate(songs):
        # the last one is at 19 plays, the one before wasn't played in the last 90 days
        played(db, ana, song, 12, 91 if n == 7 else 3)
        played(db, ben, song, 7 if n == 8 else 8, 200)
    db.commit()
    found = item(admin, "popular_not_remote")
    assert (found["available"], found["unavailable_reason"]) == (
        False,
        "No remote storage location is set up.",
    )

    cloud = location(db, provider(db))
    copy_of(db, songs[0], cloud, made=1)
    db.commit()
    found = item(admin, "popular_not_remote")  # songs 1 to 6
    assert (found["count"], found["bytes"], found["savings_bytes"]) == (6, 60 * MB, None)
    assert evidence(found) == [
        ("Played at least", 20, "count", None),
        ("Last played within", 90, "days", None),
    ]
    assert found["action"] == {"type": "link", "action": None, "href": "/settings/storage/rules"}
    # with a few songs, their size would tell which ones somebody plays
    for song in songs[1:3]:
        copy_of(db, song, cloud, made=1)
    db.commit()
    found = item(admin, "popular_not_remote")
    assert (found["available"], found["count"], found["bytes"]) == (False, 0, 0)


def test_remote_copies_of_songs_nobody_plays(admin: ApiClient, db: Session) -> None:
    ana = h.make_user(db, "ana")
    priced = provider(db, "Cloud", pricing={"currency": "EUR", "per_gb_month": 2})
    one, two = location(db, priced, "One"), location(db, provider(db, "Other"), "Two")
    idle, heard, fresh, both, safe, backup = (
        h.song(db, n, artist="A", file=True) for n in ("Idle", "Heard", "Fresh", "Both", "Safe", "Backup")
    )
    copy_of(db, idle, one, made=400, size=GIB)
    copy_of(db, heard, one, made=400)
    played(db, ana, heard, 1, 364)
    copy_of(db, fresh, one, made=300)  # on remote storage for less than a year
    copy_of(db, both, one, made=400)
    copy_of(db, both, two, made=400)  # two copies are the kind “redundant copies”
    copy_of(db, safe, one, made=400, protected=True)
    copy_of(db, backup, two, made=400, role="backup")
    db.commit()
    found = item(admin, "idle_copies")
    # it can be the only copy left after a disk fails: no savings are promised
    assert (found["count"], found["bytes"], found["savings_bytes"]) == (1, GIB, None)
    assert evidence(found) == [("Not played for", 365, "days", None)]
    assert found["costs"]["totals"] == [{"currency": "EUR", "storage_per_month": 2.0}]


def test_large_videos_hardly_anybody_watches(admin: ApiClient, db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")

    def video(name: str, size: int, *, plays: tuple[int, ...] = (), made: int = 200) -> None:
        row = MusicVideo(title=name, source_kind="upload", source_ref=name)
        db.add(row)
        db.flush()
        db.add(
            VideoFile(
                video_id=row.id,
                relative_path=f"{SECRET}/{name}",
                size_bytes=size,
                mtime=at(made),
                created_at=at(made),
            )
        )
        db.add_all(
            VideoPlay(video_id=row.id, user_id=u.id, plays=n) for u, n in zip((ana, ben), plays, strict=False)
        )  # fmt: skip

    large = 300 * 1024**2
    video("never", large)
    video("once", large, plays=(1,))
    video("twice", large, plays=(1, 1))
    video("small", 100 * 1024**2)
    video("new", large, made=10)
    db.commit()
    # watching has been counted for a month only: "hardly watched" can't be said
    metric(db, ago(30), "streams", "all")
    found = item(admin, "idle_videos")
    assert found["available"] is False and "after 90 days" in found["unavailable_reason"]
    metric(db, ago(120), "streams", "all")
    found = item(admin, "idle_videos")
    assert (found["count"], found["bytes"], found["savings_bytes"]) == (2, 2 * large, None)
    assert evidence(found) == [
        ("Larger than", 200 * 1024**2, "bytes", None),
        ("Watched at most", 1, "count", None),
        ("Counted for", 120, "days", None),
    ]


def test_places_with_many_requests(admin: ApiClient, db: Session) -> None:
    cloud = provider(db)
    busy, listeners, uncached, quiet = (
        location(db, cloud, n) for n in ("Busy", "Listeners", "Uncached", "Quiet")
    )
    usage(
        db,
        ago(1),
        busy,
        requests_class_a=2_000,
        requests_class_b=4_000,
        requests_background=5_000,
        downloaded_bytes=MB,
    )
    usage(
        db,
        ago(29),
        busy,
        requests_class_a=2_000,
        requests_class_b=4_000,
        requests_background=4_000,
        downloaded_bytes=MB,
    )
    usage(
        db, ago(30), busy, requests_class_a=50_000, requests_background=50_000, downloaded_bytes=MB
    )  # before
    usage(
        db, ago(1), listeners, requests_class_b=40_000, requests_background=100
    )  # people listening isn't a fault
    usage(db, ago(1), uncached, cache_hits=20, cache_misses=80, downloaded_bytes=5 * MB)
    usage(db, ago(1), quiet, cache_hits=1, cache_misses=9)  # too few to say anything
    found = item(admin, "busy_locations")
    assert (found["count"], found["bytes"], found["savings_bytes"]) == (2, 7 * MB, None)
    assert evidence(found) == [
        ("Requests in 30 days", 12_000, "count", "Busy"),
        ("By background work", 75.0, "percent", "Busy"),
        ("Found in the cache", 20.0, "percent", "Uncached"),
        ("Looked for in the cache", 100, "count", "Uncached"),
    ]


def test_places_that_are_nearly_full(admin: ApiClient, db: Session) -> None:
    cloud = provider(db)

    def place(name: str, used: int, per_day: int) -> None:
        row = location(db, cloud, name, quota_bytes=1000 * MB, used_bytes=used * MB)
        for day in range(14):
            usage(db, ago(day), row, stored_bytes=(used - per_day * day) * MB)

    place("Grows", 800, 10)  # full in 20 days
    place("Nearly", 950, 0)
    place("Roomy", 100, 1)  # full in 900 days
    found = item(admin, "nearly_full")
    assert (found["count"], found["bytes"]) == (2, 250 * MB)  # what is still free
    assert evidence(found) == [
        ("Full", 95.0, "percent", "Nearly"),
        ("Full", 80.0, "percent", "Grows"),
        ("Expected to be full on", (ago(0) + timedelta(days=20)).isoformat(), "date", "Grows"),
    ]


def test_who_sees_what(app: Any, admin: ApiClient, db: Session) -> None:
    """Counts of what everybody plays are for those who manage it; numbers about places for who manages storage."""
    location(db, provider(db), "Hidden place", quota_bytes=100, used_bytes=99)
    seen = {}
    for role in ("user", "library_manager"):
        h.make_user(db, role, role=role)
        response = login(TestClient(app), role, h.PASSWORD).get(URL)
        assert response.status_code == 200 and "Hidden place" not in response.text
        seen[role] = {i["kind"] for i in response.json()["items"]}
    assert seen["user"] == set(optimize.KINDS) - {*optimize.STORAGE_ONLY, *optimize.MANAGERS_ONLY}
    assert seen["library_manager"] == set(optimize.KINDS) - set(optimize.STORAGE_ONLY)
    everything = admin.get(URL)
    assert [i["kind"] for i in everything.json()["items"]] == list(optimize.KINDS)
    assert "Hidden place" in json.dumps(everything.json())


def test_prices_of_the_provider_count_for_a_copy_job(admin: ApiClient, db: Session) -> None:
    """Prices are usually set on the provider; a job's estimate used to look only at the location's own."""
    to = location(db, provider(db, "To", pricing={"currency": "EUR", "unit": "gb", "per_gb_ingress": 1, "per_gb_month": 2,
                                                  "per_1k_class_a": 10, "per_1k_class_b": 5}), "To", pricing={"per_gb_month": 3})  # fmt: skip
    source = location(db, provider(db, "From", pricing={"currency": "EUR", "per_gb_egress": 4}), "From")
    size = 5 * MB
    found = migration.estimate_cost(db, to, [size] * 200, {source.id: {"bytes": GIB, "files": 200}}, {source.id: source})  # fmt: skip
    assert found is not None
    # 1 GB up at 1; 200 writes at 10 and 400 reads at 5 per 1,000; 1 GiB down at 4; stored at the location's own price
    assert (found["upload"], found["requests"], found["download"]) == (1.0, 4.0, 4.0)
    assert (found["one_time"], found["storage_per_month"], found["currency"]) == (9.0, 3.0, "EUR")
    assert migration.estimate_cost(db, source, [size], {}, {}) is not None
    assert migration.estimate_cost(db, location(db, provider(db, "Free"), "Free"), [size], {}, {}) is None
