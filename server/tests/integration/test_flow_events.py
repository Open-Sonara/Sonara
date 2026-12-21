"""Sonara Flow (Phase 29): the trigger events of §49.4 (emission points), the field catalogue of §49.5, entity loaders,
ownership of personal events, and playback events staying cheap."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import get_engine, session_scope
from sonara.models import (
    AudioFeatures,
    FlowExecution,
    FlowWorkflow,
    LibraryScan,
    ListeningEvent,
    Module,
    SourceSyncRun,
    Track,
    TrackRecognition,
    User,
    UserTrackStatistics,
)
from sonara.providers.acquisition import youtube
from sonara.providers.acquisition.base import AcquisitionError, CollectionInfo
from sonara.services import (
    acquisition,
    hooks,
    maintenance,
    play_reports,
    playback,
    providers,
    scheduling,
    subscriptions,
)
from sonara.services.flow import conditions, engine, expr
from sonara.services.flow.entities import Entities, LazyDict
from sonara.services.health import StorageUsage
from sonara.services.library import duplicates, scanner
from sonara.services.modules import client as module_client
from sonara.services.modules import service as module_service
from sonara.services.recognition import service as recognition
from sonara.services.recognition.base import RecognitionError
from sonara.services.versions import service as versions
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.fakes import PLAYLIST, V1, V2, V3, FakeProvider, grant, run_jobs
from tests.integration.flow_helpers import create, drain, graph, node
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration
Emitted = list[tuple[str, dict[str, Any], uuid.UUID | None]]


# --- helpers ---------------------------------------------------------------------------------------------------


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> Emitted:
    """Every ``hooks.emit`` call (they still go through)."""
    calls: Emitted = []
    original = hooks.emit

    def capture(
        db: Session, event_type: str, payload: dict[str, Any], *, user_id: uuid.UUID | None = None
    ) -> int:
        calls.append((event_type, dict(payload), user_id))
        return original(db, event_type, payload, user_id=user_id)

    monkeypatch.setattr(hooks, "emit", capture)
    return calls


@pytest.fixture
def listening(monkeypatch: pytest.MonkeyPatch) -> None:
    """Events whose payload costs work are only built when something listens: pretend something does."""
    monkeypatch.setattr(hooks, "wanted", lambda db, event_type: True)


def of(calls: Emitted, event_type: str) -> list[dict[str, Any]]:
    return [payload for kind, payload, _ in calls if kind == event_type]


def run_scans(db: Session) -> None:
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    db.expire_all()


def me(api: ApiClient) -> str:
    return str(api.get("/api/v1/auth/me").json()["user"]["id"])


def user_row(db: Session, user_id: str) -> User:
    db.expire_all()
    user = db.get(User, uuid.UUID(user_id))
    assert user is not None
    return user


def flow_on(event_type: str, condition: dict[str, Any] | None) -> dict[str, Any]:
    trigger = node("t", f"trigger.{event_type}", **({"filter": condition} if condition else {}))
    return graph(
        [trigger, node("say", "transform.template", template="{{trigger.event.type}}")], [("t", "say")]
    )


def runs(db: Session, workflow: dict[str, Any]) -> list[FlowExecution]:
    db.expire_all()
    return list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == uuid.UUID(workflow["id"]),
                                                       FlowExecution.state != "skipped")
                           .order_by(FlowExecution.created_at)))  # fmt: skip


def listen(
    api: ApiClient, track_id: str, event_id: str, played_ms: int, *, minutes_ago: int = 10
) -> dict[str, Any]:
    started = (utcnow() - timedelta(minutes=minutes_ago)).isoformat()
    r = api.post("/api/v1/playback/events", json={"client_event_id": event_id, "track_id": track_id,
                                                  "started_at": started, "played_ms": played_ms, "final": True})  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    """Two tracks: an MP3 (128 kbps, album of two) and a 24-bit/96 kHz FLAC."""
    make_mp3(music_dir / "city.mp3", title="Midnight City", artist="M83", album="Hurry Up", genre="Synthpop",
             year="2011", track="1/2", seconds=200)  # fmt: skip
    make_flac(music_dir / "drive.flac", tags={"title": "Night Drive", "artist": "Neon Coast", "album": "Coastline",
                                              "date": "2020", "tracknumber": "1", "genre": "Synthwave"})  # fmt: skip
    admin = complete_setup(client)
    r = admin.post("/api/v1/library/roots", json={"name": "Music", "path": str(music_dir)})
    assert r.status_code == 201, r.text
    run_scans(db)
    ids = {t.title: str(t.id) for t in db.scalars(select(Track))}
    return {"admin": admin, "root": r.json()["id"], "dir": music_dir, "city": ids["Midnight City"],
            "drive": ids["Night Drive"], "me": me(admin)}  # fmt: skip


# --- library ---------------------------------------------------------------------------------------------------


def test_library_events_from_scans_and_edits(emitted: Emitted, listening: None, lib: dict[str, Any],
                                             db: Session) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    assert {p["title"] for p in of(emitted, "album.added")} == {"Hurry Up", "Coastline"}
    assert {p["name"] for p in of(emitted, "artist.added")} == {"M83", "Neon Coast"}
    assert all(p["album_id"] and p["artist_id"] for p in of(emitted, "album.added"))
    genres = {p["track_id"]: p for p in of(emitted, "track.genre_assigned")}
    assert genres[lib["city"]]["genres"] == ["Synthpop"] and genres[lib["city"]]["source"] == "automatic"

    # Manual edits, undo, an album rename, a chosen genre.
    emitted.clear()
    r = admin.patch(f"/api/v1/tracks/{lib['city']}", json={"year": 2012})
    assert r.status_code == 200, r.text
    edit = of(emitted, "track.metadata_updated")
    assert edit == [{"track_id": lib["city"], "fields": ["year"], "source": "user"}]
    emitted.clear()
    assert admin.post(f"/api/v1/metadata/changes/{r.json()['change_set_id']}/undo").status_code == 200
    assert of(emitted, "track.metadata_updated") == [
        {"track_id": lib["city"], "fields": ["year"], "source": "undo"}
    ]
    album_id = admin.get(f"/api/v1/tracks/{lib['city']}").json()["album"]["id"]
    emitted.clear()
    assert (
        admin.patch(f"/api/v1/albums/{album_id}", json={"title": "Hurry Up, We're Dreaming"}).status_code
        == 200
    )
    assert of(emitted, "track.metadata_updated") == [
        {"track_id": lib["city"], "fields": ["album"], "source": "user"}
    ]
    rock = admin.post("/api/v1/genres", json={"name": "Dream Rock"}).json()
    emitted.clear()
    assert admin.patch(f"/api/v1/tracks/{lib['city']}", json={"genre_ids": [rock["id"]]}).status_code == 200
    assert [(p["genres"], p["source"]) for p in of(emitted, "track.genre_assigned")] == [
        (["Dream Rock"], "user")
    ]

    # A file goes missing.
    emitted.clear()
    (lib["dir"] / "drive.flac").unlink()
    assert admin.post("/api/v1/library/scan", json={"root_id": lib["root"]}).status_code == 202
    run_scans(db)
    assert of(emitted, "track.file_missing") == [{"track_id": lib["drive"], "audio_file_id": of(
        emitted, "track.file_missing")[0]["audio_file_id"], "file": "drive.flac", "root_id": lib["root"]}]  # fmt: skip


def test_track_removed_when_merged_or_gone(emitted: Emitted, lib: dict[str, Any], db: Session) -> None:
    duplicates.merge_track_into(db, uuid.UUID(lib["drive"]), uuid.UUID(lib["city"]))
    db.commit()
    assert of(emitted, "track.removed") == [{"track_id": lib["drive"], "title": "Night Drive", "reason": "merged",
                                             "merged_into": lib["city"]}]  # fmt: skip
    emitted.clear()
    recent_database_point()  # Sonara Vault: removing a library root needs a recent database point
    assert lib["admin"].delete(f"/api/v1/library/roots/{lib['root']}").status_code == 204
    assert of(emitted, "track.removed") == [{"track_id": lib["city"], "title": "Midnight City",
                                             "reason": "files_gone"}]  # fmt: skip


def test_recognition_events(emitted: Emitted, lib: dict[str, Any], db: Session,
                            monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    recording = str(uuid.uuid4())
    job = TrackRecognition(track_id=uuid.UUID(lib["city"]), status="matched", reason="untagged", best_score=0.96,
                           providers=["acoustid"], candidates=[{"key": "k1", "provider": "acoustid", "score": 0.96,
                                                                "recording_id": recording,
                                                                "values": {"title": "Midnight City (Live)"}}])  # fmt: skip
    db.add(job)
    db.flush()
    recognition.apply(db, job, None, actor=None)
    db.commit()
    assert of(emitted, "track.identified") == [{"track_id": lib["city"], "recording_id": recording, "score": 96,
                                                "providers": ["acoustid"], "automatic": True}]  # fmt: skip
    assert of(emitted, "track.metadata_updated")[-1] == {"track_id": lib["city"], "source": "recognition",
                                                         "fields": ["title"]}  # fmt: skip

    cfg = recognition.settings(db)
    failing = TrackRecognition(track_id=uuid.UUID(lib["drive"]), status="queued", reason="untagged")
    db.add(failing)
    db.flush()

    def no_sample(db: Session, track: Track) -> Any:
        raise RecognitionError("no fingerprint")

    monkeypatch.setattr(recognition, "sample_for", no_sample)
    recognition.recognize(db, failing, cfg)
    monkeypatch.setattr(recognition, "sample_for", lambda db, track: object())
    monkeypatch.setattr(recognition, "FREE", [])
    monkeypatch.setattr(recognition, "PAID", [])
    recognition.recognize(db, failing, cfg)
    db.commit()
    assert [(p["outcome"], p["track_id"]) for p in of(emitted, "track.identification_failed")] == [
        ("failed", lib["drive"]), ("no_match", lib["drive"])]  # fmt: skip


def test_version_events(emitted: Emitted, listening: None, client: TestClient, music_dir: Path,
                        db: Session) -> None:  # fmt: skip
    for name, (title, artist) in {"orig": ("Shooting Stars", "Bag Raiders"),
                                  "live": ("Shooting Stars (Live)", "Bag Raiders"),
                                  "nc": ("Lonely Song (Nightcore)", "NC Channel")}.items():  # fmt: skip
        make_mp3(music_dir / f"{name}.mp3", title=title, artist=artist, album=f"{artist} album", seconds=200)
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    run_scans(db)
    ids = {t.title: t.id for t in db.scalars(select(Track))}
    versions.run_pending()
    versions.run_pending()
    missing = of(emitted, "track.original_missing")
    assert [p["track_id"] for p in missing] == [str(ids["Lonely Song (Nightcore)"])]
    assert missing[0]["version_types"] == ["nightcore"] and missing[0]["original_title"] in (
        "Lonely Song",
        None,
    )
    found = [
        p
        for p in of(emitted, "track.alternative_discovered")
        if p["track_id"] == str(ids["Shooting Stars (Live)"])
    ]
    assert found and found[0]["kind"] == "recording_of" and found[0]["origin"] == "auto"
    assert found[0]["original_track_id"] == str(ids["Shooting Stars"])
    # The original joining its own composition isn't an alternative of anything.
    assert str(ids["Shooting Stars"]) not in {
        p["track_id"] for p in of(emitted, "track.alternative_discovered")
    }

    # Detecting again doesn't repeat "original missing" for a version already known to lack it.
    emitted.clear()
    db.expire_all()
    track = db.get(Track, ids["Lonely Song (Nightcore)"])
    assert track is not None
    versions.detect_track(db, track)
    assert of(emitted, "track.original_missing") == []

    # Linked by hand: the nightcore edit was made from the original.
    actor = user_row(db, me(admin))
    track = db.get(Track, ids["Lonely Song (Nightcore)"])
    assert track is not None
    versions.add_relationship(db, actor, track, kind="derived_from", related_track_id=ids["Shooting Stars"])
    db.commit()
    linked = of(emitted, "track.alternative_discovered")
    assert len(linked) == 1 and linked[0]["kind"] == "derived_from" and linked[0]["origin"] == "user"
    assert linked[0]["original_track_id"] == str(ids["Shooting Stars"])


# --- acquisition -----------------------------------------------------------------------------------------------


def test_acquisition_events(emitted: Emitted, setup: dict[str, Any], fake: FakeProvider, db: Session,
                            monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "Nova Lines - Neon Rain", uploader="Nova Lines")
    fake.add(V2, "Kestrel - Low Tide", uploader="Kestrel")
    fake.add(V3, "Aurora Fields - Paper Boats", uploader="Aurora Fields")
    fake.errors[V2] = AcquisitionError("Unavailable: Private video", "unavailable")
    ok = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    bad = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"}).json()
    assert sorted(run_jobs(db)) == ["completed", "failed"]
    assert {p["job_id"] for p in of(emitted, "download.requested")} == {ok["id"], bad["id"]}
    started = {p["job_id"]: p for p in of(emitted, "download.started")}
    assert started[ok["id"]]["attempt"] == 1 and started[ok["id"]]["provider"] == "youtube"
    assert [p["job_id"] for p in of(emitted, "download.completed")] == [ok["id"]]
    failed = of(emitted, "download.failed")
    assert (
        len(failed) == 1 and failed[0]["job_id"] == bad["id"] and failed[0]["failure_kind"] == "unavailable"
    )
    assert [u for kind, _, u in emitted if kind == "download.failed"] == [uuid.UUID(me(admin))]

    # A request nobody approved yet (a subscription's, or a person's without acquisition.approve).
    waiting = acquisition.request(db, None, f"https://youtu.be/{V3}")
    db.commit()
    assert waiting.job.state == "awaiting_approval"
    assert [p["job_id"] for p in of(emitted, "acquisition.approval_requested")] == [str(waiting.job.id)]

    # New entries of a monitored playlist.
    emitted.clear()
    fake.add("ddddddddddd", "Midnight City", uploader="M83 - Topic", artist="M83", track="Midnight City",
             duration_s=200)  # fmt: skip
    fake.collection = CollectionInfo(ref=youtube.playlist(PLAYLIST), title="Fresh", uploader="Me",
                                     entries=[fake.media["ddddddddddd"], fake.media[V3]])  # fmt: skip
    sub = admin.post("/api/v1/subscriptions", json={"url": f"https://www.youtube.com/playlist?list={PLAYLIST}",
                                                    "name": "Fresh"}).json()  # fmt: skip
    db.expire_all()
    for run_id in list(db.scalars(select(SourceSyncRun.id).where(SourceSyncRun.state == "queued"))):
        assert subscriptions.run_sync(run_id) == "completed"
    entries = {p["title"]: p for p in of(emitted, "subscription.entry_added")}
    assert set(entries) == {"Midnight City", "Paper Boats"}
    assert entries["Midnight City"]["status"] == "matched" and entries["Midnight City"]["track_id"]
    assert entries["Midnight City"]["subscription_id"] == sub["id"]
    assert {u for kind, _, u in emitted if kind == "subscription.entry_added"} == {uuid.UUID(me(admin))}

    # An authorized source turns up for something on the wishlist.
    from sonara.models import WishlistItem
    from sonara.services.external_discovery import finding, wishlist

    item_id = admin.post("/api/v1/me/wishlist", json={"title": "Low Tide", "artists": ["Kestrel"]}).json()[
        "id"
    ]
    candidate = {"url": f"https://www.youtube.com/watch?v={V2}", "provider": "youtube", "provider_name": "YouTube",
                 "title": "Kestrel - Low Tide", "artist": "Kestrel", "channel": "Kestrel", "duration_s": 200,
                 "score": 95, "authorized": True, "note": None}  # fmt: skip
    monkeypatch.setattr(finding, "find", lambda db, **kw: ([candidate], []))
    db.expire_all()
    item = db.get(WishlistItem, uuid.UUID(item_id))
    assert item is not None
    wishlist.search_now(db, item)
    wishlist.search_now(db, item)  # the same source again: not new
    db.commit()
    found = of(emitted, "source.discovered")
    assert len(found) == 1 and found[0]["wishlist_item_id"] == item_id and found[0]["provider"] == "youtube"


# --- playback --------------------------------------------------------------------------------------------------


def test_playback_events(emitted: Emitted, listening: None, lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    owner = uuid.UUID(lib["me"])
    assert listen(admin, lib["city"], "skip-1", 4_000)["skipped"] is True
    [skipped] = of(emitted, "playback.skipped")
    assert datetime.fromisoformat(skipped.pop("started_at")).utcoffset() == timedelta(0)
    # Phase 34: where the client is (the test client's address isn't one: it counts as remote)
    assert skipped == {"track_id": lib["city"], "event_id": "skip-1", "played_ms": 4000, "network": "remote",
                       "duration_ms": skipped["duration_ms"]}  # fmt: skip
    assert skipped["duration_ms"] > 190_000
    assert [u for kind, _, u in emitted if kind == "playback.skipped"] == [owner]

    # The queue ends on the last track (repeat off).
    r = admin.put(
        "/api/v1/playback/queue", json={"track_ids": [lib["drive"], lib["city"]], "current_index": 1}
    )
    assert r.status_code == 200, r.text
    listen(admin, lib["city"], "full-1", 195_000)
    assert of(emitted, "playback.queue_finished") == [{"track_id": lib["city"], "tracks": 2, "context_type": None,
                                                       "context_id": None}]  # fmt: skip

    # Milestones: the tenth play of a track, the first hour of listening (2 seconds short of it so far).
    db.expire_all()
    so_far = sum(
        db.scalars(select(UserTrackStatistics.total_listened_ms).where(UserTrackStatistics.user_id == owner))
    )
    db.add(UserTrackStatistics(user_id=owner, track_id=uuid.UUID(lib["drive"]), play_count=9,
                               total_listened_ms=3_600_000 - 2_000 - so_far))  # fmt: skip
    db.commit()
    emitted.clear()
    assert listen(admin, lib["drive"], "tenth", 4_000)["counted"] is True
    milestones = sorted((p["kind"], p["value"]) for p in of(emitted, "listening.milestone"))
    assert milestones == [("listening_hours", 1), ("track_plays", 10)]
    emitted.clear()
    listen(admin, lib["drive"], "eleventh", 4_000, minutes_ago=5)
    assert of(emitted, "listening.milestone") == []  # each fires once, when it's crossed

    # Sonara Connect state reports: paused, moved to another device.
    device_a, device_b = str(uuid.uuid4()), str(uuid.uuid4())
    previous = {"track_id": lib["city"], "playing": True, "device_id": device_a, "position_ms": 1000}
    current = {"track_id": lib["city"], "playing": False, "device_id": device_b, "position_ms": 2000}
    from sonara.services import events

    playback.announce_state_changes(owner, events.playback_changes(previous, current), previous, current)
    assert of(emitted, "playback.paused") == [
        {"track_id": lib["city"], "device_id": device_b, "position_ms": 2000}
    ]
    assert of(emitted, "playback.device_changed") == [{"track_id": lib["city"], "device_id": device_b,
                                                       "position_ms": 2000, "previous_device_id": device_a}]  # fmt: skip


def test_playback_events_stay_cheap(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With nothing listening, the new playback events add no database work beyond the cached listener lookups."""
    admin: ApiClient = lib["admin"]
    admin.put("/api/v1/playback/queue", json={"track_ids": [lib["city"]], "current_index": 0})
    listen(admin, lib["drive"], "warm", 4_000)  # warms both listener caches
    user = user_row(db, lib["me"])
    db.close()

    def measure(prefix: str, minutes: int) -> list[str]:
        statements: list[str] = []

        def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
            statements.append(f"{statement} {args[0]}")

        event.listen(get_engine(), "before_cursor_execute", count)
        try:
            with session_scope() as s:
                viewer = s.get(User, user.id)
                assert viewer is not None
                statements.clear()
                start = utcnow() - timedelta(minutes=minutes)
                playback.record_event(s, viewer, client_event_id=f"{prefix}-skip", track_id=uuid.UUID(lib["city"]),
                                      started_at=start, played_ms=4_000, final=True)  # fmt: skip
                playback.record_event(s, viewer, client_event_id=f"{prefix}-full", track_id=uuid.UUID(lib["city"]),
                                      started_at=start, played_ms=195_000, final=True)  # fmt: skip
                playback.announce_state_changes(viewer.id, ["playback.paused", "playback.device_changed"],
                                                {"device_id": "a"}, {"track_id": lib["city"], "device_id": "b"})  # fmt: skip
        finally:
            event.remove(get_engine(), "before_cursor_execute", count)
        return statements

    real = measure("real", 20)
    monkeypatch.setattr(hooks, "emit", lambda *a, **k: 0)
    monkeypatch.setattr(hooks, "wanted", lambda *a, **k: False)
    silent = measure("silent", 10)  # another time: the same song twice at once counts once
    assert len(real) == len(silent), (real, silent)
    assert not any("flow_events" in s for s in real)
    locks = [s for s in real if "pg_advisory_xact_lock" in s]
    assert len(locks) == 2 and all(f"'ns': {play_reports.PERSON_LOCK}" in s for s in locks), (
        locks
    )  # one per report


# --- user ------------------------------------------------------------------------------------------------------


def test_user_events(emitted: Emitted, lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    owner = uuid.UUID(lib["me"])
    assert admin.put(f"/api/v1/me/favorites/track/{lib['city']}").status_code == 204
    assert admin.put(f"/api/v1/me/favorites/track/{lib['city']}").status_code == 204  # already liked
    assert admin.put(f"/api/v1/me/favorites/album/{admin.get('/api/v1/tracks/' + lib['city']).json()['album']['id']}"
                     ).status_code == 204  # fmt: skip
    assert of(emitted, "track.liked") == [{"track_id": lib["city"]}]
    assert admin.post("/api/v1/recommendations/hidden", json={"entity_type": "track",
                                                              "entity_id": lib["drive"]}).status_code == 204  # fmt: skip
    assert of(emitted, "track.disliked") == [{"track_id": lib["drive"], "via": "not_recommended"}]

    playlist = admin.post("/api/v1/playlists", json={"name": "Night"}).json()
    r = admin.post(
        f"/api/v1/playlists/{playlist['id']}/tracks", json={"track_ids": [lib["city"], lib["drive"]]}
    )
    assert r.status_code == 200, r.text
    added = of(emitted, "playlist.track_added")
    assert [(p["playlist_id"], p["track_id"]) for p in added] == [(playlist["id"], lib["city"]),
                                                                  (playlist["id"], lib["drive"])]  # fmt: skip
    assert all(p["added_by_id"] == lib["me"] for p in added)

    artist_id = admin.get(f"/api/v1/tracks/{lib['city']}").json()["artists"][0]["id"]
    assert admin.post("/api/v1/me/following", json={"artist_id": artist_id}).status_code == 201
    assert of(emitted, "artist.followed") == [{"artist_id": artist_id, "name": "M83", "provider": None}]

    prefs = admin.get("/api/v1/me/preferences").json()
    prefs["theme"] = "light" if prefs.get("theme") != "light" else "dark"
    prefs["preferences"] = {**(prefs.get("preferences") or {}), "player": {"crossfade": 4}}
    assert admin.put("/api/v1/me/preferences", json=prefs).status_code == 200
    assert admin.patch("/api/v1/me", json={"history_enabled": False}).status_code == 200
    changes = of(emitted, "user.preference_changed")
    general = next(p for p in changes if p["area"] == "general")
    assert "theme" in general["changed"] and "preferences.player" in general["changed"]
    assert {"area": "account", "changed": ["history_enabled"]} in changes
    assert all("light" not in str(p) and "crossfade" not in str(p) for p in changes)  # names, never values
    users = {u for kind, _, u in emitted if kind in ("track.liked", "track.disliked", "playlist.track_added",
                                                     "artist.followed", "user.preference_changed")}  # fmt: skip
    assert users == {owner}


# --- system ----------------------------------------------------------------------------------------------------


MODULE = {"id": "community.flow.events", "name": "Flow Events", "version": "1.0.0", "description": "Test.",
          "author": "Tests", "license": "MIT", "sonara_api_version": "1", "minimum_sonara_version": "0.1.0",
          "runtime": "container", "entrypoint": "http://flow-events-module:8080"}  # fmt: skip


def test_system_events(emitted: Emitted, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch,
                       tmp_path: Path, vault_dir: Path) -> None:  # fmt: skip
    admin = complete_setup(client)
    actor = user_row(db, me(admin))

    scheduling.ensure_system_schedules(db)
    scheduling.record_result(db, "maintenance.disk_check", None, error=None)
    scheduling.record_result(db, "analysis.run", None, error=None)  # not maintenance
    assert of(emitted, "maintenance.completed") == [{"task": "maintenance.disk_check", "status": "succeeded",
                                                     "error": None}]  # fmt: skip

    gb = 1024**3
    usage = [StorageUsage("Data", "/data", 100 * gb, 1 * gb, 99 * gb)]
    monkeypatch.setattr("sonara.services.health.storage_usage", lambda: usage)
    maintenance.check_disk(db)
    maintenance.check_disk(db)  # still low: no repeat
    usage[0] = StorageUsage("Data", "/data", 100 * gb, 50 * gb, 50 * gb)
    maintenance.check_disk(db)  # recovered
    usage[0] = StorageUsage("Data", "/data", 100 * gb, 2 * gb, 98 * gb)
    maintenance.check_disk(db)  # low again
    low = of(emitted, "storage.threshold_reached")
    assert [p["free_bytes"] for p in low] == [1 * gb, 2 * gb] and low[0]["location"] == "Data"
    assert low[0]["threshold_bytes"] == 5 * gb and low[0]["free_percent"] == 1.0

    # backup.completed: a Sonara Vault point that holds the database (Phase 40)
    from sonara.services.vault import engine as vault_engine

    point = vault_engine.create_point_sync(db, kind="metadata", categories=["database"], destination_ids=[],
                                           origin="manual", actor_id=actor.id)  # fmt: skip
    [completed] = of(emitted, "backup.completed")
    assert completed == {"backup_id": str(point.id), "kind": "manual", "filename": vault_engine.download_name(point),
                         "size_bytes": completed["size_bytes"]} and completed["size_bytes"] > 0  # fmt: skip

    module = module_service.register(db, actor, dict(MODULE))
    module_service.update(db, actor, module, {**MODULE, "version": "1.1.0"})
    db.commit()
    assert [(p["module_id"], p["version"]) for p in of(emitted, "module.installed")] == [
        (MODULE["id"], "1.0.0")
    ]
    assert [(p["version"], p["previous_version"]) for p in of(emitted, "module.updated")] == [
        ("1.1.0", "1.0.0")
    ]

    def unreachable(*args: Any, **kwargs: Any) -> Any:
        raise module_client.ModuleCallError("unreachable", "could not connect")

    monkeypatch.setattr(module_client, "call", unreachable)
    row = db.get(Module, MODULE["id"])
    assert row is not None
    row.status = "enabled"
    module_service.check_health(db, row)
    module_service.check_health(db, row)  # still down: no repeat
    from sonara.providers.catalog import http

    http.record("musicbrainz", ok=False, error="HTTP 503")
    providers.check_availability(db)
    providers.check_availability(db)
    http.record("musicbrainz", ok=True)
    assert "musicbrainz" not in providers.check_availability(db)
    down = [(p["kind"], p["integration"]) for p in of(emitted, "integration.unavailable")]
    assert down == [("module", MODULE["id"]), ("provider", "musicbrainz")]

    assert scheduling.report_task_failure("library.scan", "OSError: disk gone") is True
    assert (
        scheduling.report_task_failure("library.scan", "OSError: disk gone") is False
    )  # quiet for ten minutes
    assert scheduling.report_task_failure("flow.step", "boom") is False  # Flow's own tasks never count
    assert of(emitted, "job.failed") == [{"task": "library.scan", "error": "OSError: disk gone"}]


# --- end to end: a workflow per area, with a condition on a new field ------------------------------------------


def test_library_flow_on_genre_assigned(lib: dict[str, Any], dispatched: list[Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    hires = create(admin, flow_on("track.genre_assigned", {"field": "track.audio_quality", "op": "eq",
                                                           "value": "hires_lossless"}), scope="system")  # fmt: skip
    genre = admin.post("/api/v1/genres", json={"name": "Night Music"}).json()
    for track in (lib["city"], lib["drive"]):
        assert admin.patch(f"/api/v1/tracks/{track}", json={"genre_ids": [genre["id"]]}).status_code == 200
    drain(dispatched)
    done = runs(db, hires)
    assert [r.trigger_data["track_id"] for r in done] == [lib["drive"]] and done[0].state == "completed"


def test_acquisition_flow_on_new_playlist_entries(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                                  dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    local = create(admin, flow_on("subscription.entry_added", {"field": "track.exists_locally", "op": "eq",
                                                               "value": True}))  # fmt: skip
    fake.add(V1, "Midnight City", uploader="M83 - Topic", artist="M83", track="Midnight City", duration_s=200)
    fake.add(V2, "Kestrel - Low Tide", uploader="Kestrel")
    fake.collection = CollectionInfo(ref=youtube.playlist(PLAYLIST), title="Fresh", uploader="Me",
                                     entries=[fake.media[V1], fake.media[V2]])  # fmt: skip
    admin.post("/api/v1/subscriptions", json={"url": f"https://www.youtube.com/playlist?list={PLAYLIST}",
                                              "name": "Fresh"})  # fmt: skip
    db.expire_all()
    for run_id in list(db.scalars(select(SourceSyncRun.id).where(SourceSyncRun.state == "queued"))):
        subscriptions.run_sync(run_id)
    drain(dispatched)
    assert [r.trigger_data["title"] for r in runs(db, local)] == ["Midnight City"]


def test_playback_flow_on_repeated_skips(lib: dict[str, Any], dispatched: list[Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    wf = create(
        admin, flow_on("playback.skipped", {"field": "listening.skip_count", "op": "gte", "value": 2})
    )
    listen(admin, lib["city"], "s1", 3_000)
    drain(dispatched)
    assert runs(db, wf) == []  # skipped once: the condition fails
    listen(admin, lib["city"], "s2", 3_000, minutes_ago=5)
    drain(dispatched)
    assert [r.trigger_data["event_id"] for r in runs(db, wf)] == ["s2"]


def test_user_flow_on_likes_in_a_playlist(lib: dict[str, Any], dispatched: list[Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    playlist = admin.post("/api/v1/playlists", json={"name": "Gym"}).json()
    admin.post(f"/api/v1/playlists/{playlist['id']}/tracks", json={"track_ids": [lib["drive"]]})
    wf = create(admin, flow_on("track.liked", {"all": [
        {"field": "track.playlist_ids", "op": "contains", "value": playlist["id"]},
        {"field": "listening.favorite", "op": "eq", "value": True}]}))  # fmt: skip
    admin.put(f"/api/v1/me/favorites/track/{lib['city']}")
    admin.put(f"/api/v1/me/favorites/track/{lib['drive']}")
    drain(dispatched)
    assert [r.trigger_data["track_id"] for r in runs(db, wf)] == [lib["drive"]]


def test_system_flow_on_failed_jobs(client: TestClient, dispatched: list[Any], db: Session) -> None:
    admin = complete_setup(client)
    no_worker = create(admin, flow_on("job.failed", {"field": "system.worker_available", "op": "eq", "value": False}),
                       scope="system", name="No worker")  # fmt: skip
    with_worker = create(admin, flow_on("job.failed", {"field": "system.workers_online", "op": "gt", "value": 0}),
                         scope="system", name="Workers")  # fmt: skip
    assert scheduling.report_task_failure("library.scan", "OSError: disk gone") is True
    drain(dispatched)
    assert [r.trigger_data["task"] for r in runs(db, no_worker)] == ["library.scan"]
    assert runs(db, with_worker) == []


# --- ownership -------------------------------------------------------------------------------------------------


def test_personal_workflows_only_see_their_owners_activity(lib: dict[str, Any], client: TestClient,
                                                           dispatched: list[Any], db: Session) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    created = admin.post("/api/v1/users", json={"username": "sam", "password": "sam-password-1",
                                                "display_name": "Sam", "roles": ["user"]})  # fmt: skip
    assert created.status_code == 201, created.text
    sam = login(TestClient(client.app, base_url="http://testserver"), "sam", "sam-password-1")
    # Sam's counts, not the admin's: the admin has played the track, Sam never has.
    likes = create(
        sam, flow_on("track.liked", {"field": "listening.play_count", "op": "eq", "value": 0}), name="L"
    )
    skips = create(sam, flow_on("playback.skipped", None), name="S")
    listen(admin, lib["city"], "a-full", 195_000)
    listen(admin, lib["city"], "a-skip", 3_000, minutes_ago=4)
    admin.put(f"/api/v1/me/favorites/track/{lib['city']}")
    drain(dispatched)
    assert runs(db, likes) == [] and runs(db, skips) == []
    sam.put(f"/api/v1/me/favorites/track/{lib['city']}")
    listen(sam, lib["city"], "s-skip", 3_000)
    drain(dispatched)
    assert [r.trigger_data["user_id"] for r in runs(db, likes)] == [created.json()["id"]]
    assert [r.trigger_data["event_id"] for r in runs(db, skips)] == ["s-skip"]


# --- fields and entities on fixture data -----------------------------------------------------------------------


def _context(db: Session, owner: User | None, data: dict[str, Any]) -> Any:
    workflow = FlowWorkflow(id=uuid.uuid4(), name="Fields", scope="personal" if owner else "system")
    return engine.trigger_context(db, workflow, owner, data, utcnow())


def _value(ctx: Any, field_id: str) -> Any:
    return conditions.field_value(field_id, ctx)[0]


def test_field_catalogue_on_fixture_data(lib: dict[str, Any], client: TestClient, db: Session) -> None:
    admin: ApiClient = lib["admin"]
    owner = user_row(db, lib["me"])
    drive, city = uuid.UUID(lib["drive"]), uuid.UUID(lib["city"])
    playlist = admin.post("/api/v1/playlists", json={"name": "Drive"}).json()
    admin.post(f"/api/v1/playlists/{playlist['id']}/tracks", json={"track_ids": [lib["drive"]]})
    admin.put(f"/api/v1/me/favorites/track/{lib['drive']}")
    admin.put(f"/api/v1/me/ratings/track/{lib['drive']}", json={"rating": 4})
    other = admin.post("/api/v1/users", json={"username": "kim", "password": "kim-password-1", "display_name": "Kim",
                                              "roles": ["user"]}).json()  # fmt: skip
    now = utcnow()
    db.add_all([
        UserTrackStatistics(user_id=owner.id, track_id=drive, play_count=3, skip_count=1, total_listened_ms=60_000,
                            last_played_at=now),
        UserTrackStatistics(user_id=uuid.UUID(other["id"]), track_id=drive, play_count=5, total_listened_ms=30_000),
        ListeningEvent(user_id=owner.id, track_id=drive, client_event_id="x", started_at=now, played_ms=4000,
                       counted=True),
    ])  # fmt: skip
    audio_id = db.get(Track, drive).primary_audio_file_id  # type: ignore[union-attr]
    db.add(AudioFeatures(audio_file_id=audio_id, analyzer_version=2, status="ok", file_size=1, file_mtime=now,
                         bpm=121.04, musical_key="A", mode="minor", camelot="8A", energy=0.8124,
                         danceability=0.5, loudness_lufs=-7.44))  # fmt: skip
    db.commit()

    ctx = _context(db, owner, {"track_id": lib["drive"]})
    expected = {
        "track.title": "Night Drive", "track.artist": "Neon Coast", "track.album": "Coastline",
        "track.genre": ["Synthwave"], "track.genre_family": ["Synthwave", "Electronic"],
        "track.subgenre": ["Synthwave"], "track.release_year": 2020, "track.codec": "flac", "track.sample_rate": 96000,
        "track.bit_depth": 24, "track.audio_quality": "hires_lossless", "track.exists_locally": True,
        "track.energy": 0.812, "track.danceability": 0.5, "track.loudness": -7.4,
        "track.bpm": 121.0, "track.key": "A minor", "track.version_types": [], "track.is_version": False,
        "track.original_exists": None, "track.has_music_video": False, "track.has_duplicates": False,
        "track.album_complete": None, "track.playlist_ids": [playlist["id"]], "track.library_root_id": lib["root"],
        "track.tags": [], "track.fingerprint_confidence": None, "track.metadata_confidence": None,
        "listening.play_count": 3, "listening.skip_count": 1, "listening.listened_time": 60,
        "listening.favorite": True, "listening.rating": 4, "listening.top_artist": True,
        "system.download_queue": 0, "system.workers_online": 0, "system.worker_available": False,
    }  # fmt: skip
    assert {k: _value(ctx, k) for k in expected} == expected
    assert expr.parse_date(_value(ctx, "listening.last_played")) == now
    assert _value(ctx, "track.file_size") > 0 and "artwork" in _value(ctx, "track.missing_metadata")
    assert "title" not in _value(ctx, "track.missing_metadata")
    assert _value(ctx, "system.free_bytes") > 0 and _value(ctx, "library.free_bytes") > 0
    assert "flow.manage" in _value(ctx, "user.permissions")
    assert isinstance(_value(ctx, "system.available_providers"), list)
    assert _value(ctx, "system.day_of_week") in {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
    # Expressions read the same values.
    assert expr.evaluate("trigger.track.camelot", ctx.roots) == "8A"
    assert expr.evaluate("system.download_queue", ctx.roots) == 0
    assert conditions.evaluate({"field": "track.audio_quality", "op": "eq", "value": "hires_lossless"}, ctx)

    # The MP3: 128 kbps, the first of an album of two, which isn't complete.
    mp3 = _context(db, owner, {"track_id": lib["city"]})
    assert (_value(mp3, "track.bitrate"), _value(mp3, "track.audio_quality")) == (128, "low_lossy")
    assert _value(mp3, "track.album_complete") is False and _value(mp3, "track.genre_family") == [
        "Synthpop",
        "Pop",
    ]
    assert _value(mp3, "listening.play_count") == 0 and _value(mp3, "listening.top_artist") is False

    # A system workflow sees server totals.
    system = _context(db, None, {"track_id": lib["drive"]})
    assert (_value(system, "listening.play_count"), _value(system, "listening.listened_time")) == (8, 90)
    assert _value(system, "listening.rating") == 4.0 and _value(system, "user.permissions") is None
    assert _value(system, "track.playlist_ids") == [playlist["id"]]

    # Another person sees only what's theirs.
    kim = user_row(db, other["id"])
    seen = Entities(db, kim)
    assert seen.get("playlist", playlist["id"]) is None  # private
    assert seen.get("track", city)["play_count"] == 0  # type: ignore[index]
    assert "permissions" not in seen.get("user", owner.id)  # type: ignore[operator]
    assert Entities(db, owner).get("user", owner.id)["permissions"]  # type: ignore[index]
    kim_track = _context(db, kim, {"track_id": lib["drive"]})
    assert _value(kim_track, "track.playlist_ids") == [] and _value(kim_track, "listening.favorite") is False


def test_entities_are_lazy_and_never_hold_secrets(lib: dict[str, Any], db: Session) -> None:
    owner = user_row(db, lib["me"])
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    entities = Entities(db, owner)
    event.listen(get_engine(), "before_cursor_execute", count)
    try:
        track = entities.get("track", lib["drive"])
        loaded = len(statements)
        assert isinstance(track, LazyDict) and track["title"] == "Night Drive" and len(statements) == loaded
        track.get("bpm")
        after_bpm = len(statements)
        assert after_bpm > loaded
        track.get("key"), track.get("camelot")  # the same analysis row
        assert len(statements) == after_bpm
        assert entities.get("track", lib["drive"]) is track  # cached per step
    finally:
        event.remove(get_engine(), "before_cursor_execute", count)
    everything = track.materialize()
    assert {"playlist_ids", "play_count", "missing_metadata", "audio_quality"} <= set(everything)
    library = entities.get("library", lib["root"])
    assert library is not None and library["free_bytes"] and "path" in library  # the admin has library.manage
    for kind, key in (("track", lib["drive"]), ("user", owner.id), ("library", lib["root"])):
        text = str(Entities(db, owner).get(kind, key))
        assert "password" not in text and "secret" not in text and "token" not in text
