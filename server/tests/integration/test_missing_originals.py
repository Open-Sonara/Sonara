"""Phase 33: missing originals (stored state, validation, links on arrival), acquisition preferences, the originals
rule, reverse discovery and the missing originals collection."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.models import (
    DownloadJob,
    LibraryScan,
    MissingOriginalRecord,
    RecordingRelationship,
    Track,
    User,
    WishlistItem,
)
from sonara.providers.catalog import http
from sonara.services.external_discovery import missing, originals, reverse, wishlist
from sonara.services.external_discovery.policy import automatic_count, policy
from sonara.services.library import scanner
from sonara.services.versions import service as versions
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.fakes import CHANNEL, FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration


def dz(
    tid: int, title: str, artist: str, seconds: int = 200, year: str | None = None, isrc: str | None = None
) -> dict[str, Any]:
    return {"id": tid, "title": title, "duration": seconds, "isrc": isrc, "link": f"https://www.deezer.com/track/{tid}",
            "artist": {"id": tid * 10, "name": artist}, "album": {"title": f"{artist} LP"},
            "preview": f"https://cdns-preview.example/{tid}.mp3", "release_date": year, "explicit_lyrics": False}  # fmt: skip


class FakeCatalog:
    """Deezer's search: each query gets the tracks of the first key it contains."""

    def __init__(self) -> None:
        self.results: dict[str, list[dict[str, Any]]] = {
            "shooting stars": [dz(601, "Shooting Stars", "Bag Raiders", 200, "2009-01-01"),
                               dz(602, "Shooting Stars (Nightcore)", "Someone"),
                               dz(603, "Shooting Stars", "Someone Else", 205)],
            "northern lights": [dz(701, "Northern Lights", "Aurora Band", 235)],
            "midnight sun": [dz(801, "Midnight Sun", "Sol", 195), dz(802, "Midnight Sun", "Luna", 190)],
            "open road nightcore": [dz(901, "Open Road (Nightcore)", "NC Channel", 165),
                                    dz(902, "Nightcore - Open Road [Highway Band]", "NC Channel", 160)],
            "open road music box": [dz(911, "Open Road (Music Box) - Highway Band", "Lullaby Box", 180)],
            "open road cover": [dz(921, "Open Road (Highway Band cover)", "Cover Kid", 210)],
        }  # fmt: skip
        self.queries: list[str] = []
        self.musicbrainz: dict[str, dict[str, Any]] = {}  # ws/2 paths -> JSON
        self.mb_calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "musicbrainz.org":
            self.mb_calls.append(request.url.path)
            found = self.musicbrainz.get(request.url.path.removeprefix("/ws/2/"))
            return httpx.Response(200, json=found) if found is not None else httpx.Response(404)
        if request.url.host != "api.deezer.com":
            return httpx.Response(404)
        q = request.url.params.get("q", "").lower()
        if request.url.path.startswith("/track/"):
            wanted = int(request.url.path.rsplit("/", 1)[1])
            found = next((t for items in self.results.values() for t in items if t["id"] == wanted), None)
            return httpx.Response(200, json=found or {"error": {"type": "DataException", "code": 800}})
        if request.url.path == "/search":
            self.queries.append(q)
            for key, items in self.results.items():
                if key in q:
                    return httpx.Response(200, json={"data": items})
        return httpx.Response(200, json={"data": []})


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> FakeCatalog:
    from sonara.providers.metadata import musicbrainz as mb
    from sonara.services.external_discovery import sources

    fake = FakeCatalog()
    monkeypatch.setattr(http, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(mb, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(mb, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(sources, "LISTENBRAINZ_INTERVAL_MS", 0)
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    return fake


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services import hooks

    seen: list[tuple[str, dict[str, Any]]] = []
    original = hooks.emit

    def emit(db: Session, event_type: str, payload: dict[str, Any], **kw: Any) -> int:
        seen.append((event_type, payload))
        return original(db, event_type, payload, **kw)

    monkeypatch.setattr(hooks, "emit", emit)
    return seen


@pytest.fixture
def acquired(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, bool]]:
    """Stand in for the acquisition engine: a queued download job per request."""
    calls: list[tuple[str, str, bool]] = []

    def acquire(db: Session, user: User, item: WishlistItem, url: str | None = None, *, automatic: bool = False,
                strict_sources: bool = False) -> WishlistItem:  # fmt: skip
        job = DownloadJob(job_key=f"acquire:test:{item.id}", state="queued", provider="test", source_kind="track",
                          source_id=str(item.id), source_url=f"https://example.com/{item.id}", requested_by_id=user.id)  # fmt: skip
        db.add(job)
        db.flush()
        item.download_job_id, item.status, item.automatic = job.id, "queued", item.automatic or automatic
        calls.append((item.title, item.origin, automatic))
        return item

    monkeypatch.setattr(wishlist, "acquire", acquire)
    return calls


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, catalog: FakeCatalog) -> dict[str, Any]:
    make_mp3(
        music_dir / "nc.mp3",
        title="Shooting Stars (Nightcore)",
        artist="NightcoreReality",
        album="NC",
        seconds=160,
    )
    make_mp3(
        music_dir / "live.mp3",
        title="Northern Lights (Live)",
        artist="Aurora Band",
        album="Live",
        seconds=240,
    )
    make_mp3(
        music_dir / "sun.mp3", title="Midnight Sun (Sped Up)", artist="Speedy", album="Fast", seconds=150
    )
    make_mp3(
        music_dir / "road.mp3",
        title="Open Road",
        artist="Highway Band",
        album="Somewhere",
        genre="Rock",
        seconds=200,
    )
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    versions.run_pending()
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    # The nightcore names its original artist (as a download from an edit upload would).
    admin.put(f"/api/v1/tracks/{tracks['Shooting Stars (Nightcore)']['id']}/credits",
              json={"credits": [{"name": "Bag Raiders", "role": "original_artist"}]})  # fmt: skip
    db.expire_all()
    return {
        "admin": admin,
        "tracks": tracks,
        "user": user,
        "id": lambda title: uuid.UUID(tracks[title]["id"]),
    }


def _prefs(admin: ApiClient, **changes: Any) -> dict[str, Any]:
    body = {**admin.get("/api/v1/me/discovery-preferences").json(), **changes}
    response = admin.put("/api/v1/me/discovery-preferences", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _user(db: Session, lib: dict[str, Any]) -> User:
    db.expire_all()
    user = db.get(User, lib["user"].id)
    assert user is not None
    return user


def _track(db: Session, lib: dict[str, Any], title: str) -> Track:
    track = db.get(Track, lib["id"](title))
    assert track is not None
    return track


def _search(db: Session, lib: dict[str, Any], *titles: str) -> None:
    for title in titles:
        originals.search(db, _track(db, lib, title))
    db.commit()


def _record(db: Session, lib: dict[str, Any], title: str) -> MissingOriginalRecord:
    db.expire_all()
    record = db.get(MissingOriginalRecord, lib["id"](title))
    assert record is not None
    return record


# --- bugs --------------------------------------------------------------------------------------------------------


def test_dismissing_a_candidate_stops_it_for_that_person(lib: dict[str, Any], db: Session, app: Any,
                                                          acquired: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    nc = lib["tracks"]["Shooting Stars (Nightcore)"]
    found = admin.post(f"/api/v1/tracks/{nc['id']}/original/search").json()
    assert [c["recording"]["artists"] for c in found["candidates"]] == [["Bag Raiders"]]
    candidate = found["candidates"][0]
    _prefs(admin, original_overrides={"nightcore": "auto"}, auto_acquire=True)
    after = admin.post(f"/api/v1/tracks/{nc['id']}/original/action",
                       json={"action": "dismiss", "candidate_id": candidate["id"]}).json()  # fmt: skip
    assert after["candidates"] == []  # gone for them
    # Nothing automatic acquires it for them: neither their mode nor an originals rule.
    assert originals.apply(db, _user(db, lib), _track(db, lib, "Shooting Stars (Nightcore)")) == "none"
    rule = admin.post(
        "/api/v1/discover/acquisition-rules", json={"name": "Originals", "kind": "originals"}
    ).json()
    admin.post("/api/v1/playlists", json={"name": "NC", "track_ids": [nc["id"]]})
    assert admin.post(f"/api/v1/discover/acquisition-rules/{rule['id']}/run").json()["requested"] == 0
    assert acquired == [] and admin.get("/api/v1/me/wishlist").json()["items"] == []
    # Someone else still sees it: a dismissal is one person's.
    admin.post(
        "/api/v1/users", json={"username": "listener", "password": "listener-pass-1", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        listener = login(c, "listener", "listener-pass-1")
        assert len(listener.get(f"/api/v1/tracks/{nc['id']}/original").json()["candidates"]) == 1


def test_the_originals_rule_follows_each_persons_preferences(lib: dict[str, Any], db: Session,
                                                              acquired: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    titles = ("Shooting Stars (Nightcore)", "Northern Lights (Live)", "Midnight Sun (Sped Up)")
    admin.post(
        "/api/v1/playlists", json={"name": "Mine", "track_ids": [lib["tracks"][t]["id"] for t in titles]}
    )
    _search(db, lib, *titles)
    assert (
        _record(db, lib, "Midnight Sun (Sped Up)").identity_source == "none"
    )  # Speedy has no "Midnight Sun"
    rule = admin.post(
        "/api/v1/discover/acquisition-rules", json={"name": "Originals", "kind": "originals"}
    ).json()
    run = f"/api/v1/discover/acquisition-rules/{rule['id']}/run"
    # Automatic acquisition allowed, but every type is "suggest" (the default): nothing is acquired.
    _prefs(admin, auto_acquire=True)
    assert admin.post(run).json()["requested"] == 0 and acquired == []
    # Everything automatic except live recordings, with a daily limit of one.
    _prefs(admin, original_mode="auto", original_overrides={"live": "disabled"}, auto_per_day=1)
    result = admin.post(run).json()
    assert result["requested"] == 1 and [a[0] for a in acquired] == ["Shooting Stars"]
    assert admin.post(run).json()["requested"] == 0  # the daily limit counts the rule's acquisitions too
    # The title-only guess for Midnight Sun (artist unknown) is never acquired, whatever the limits.
    _prefs(admin, auto_per_day=10)
    admin.post(run)
    assert [a[0] for a in acquired] == ["Shooting Stars"]
    # A minimum confidence above the match stops it too.
    db.execute(text("DELETE FROM discovery_wishlist"))
    db.commit()
    acquired.clear()
    _prefs(admin, min_confidence=0.95)
    assert admin.post(run).json()["requested"] == 0 and acquired == []


def test_older_versions_are_searched_with_originals_per_run(
    lib: dict[str, Any], db: Session, catalog: FakeCatalog
) -> None:
    admin: ApiClient = lib["admin"]
    group = admin.get("/api/v1/settings/discovery").json()
    assert admin.put("/api/v1/settings/discovery", json={**group, "originals_per_run": 1}).status_code == 200
    first = originals.run()
    assert first["searched"] == 1 and first["records_created"] == 3
    second = originals.run()
    assert second["searched"] == 1
    third = originals.run()
    assert third["searched"] == 1
    db.expire_all()
    stamps = list(db.scalars(select(MissingOriginalRecord.last_searched_at)))
    assert len(stamps) == 3 and all(stamps)  # each version was searched once, oldest first
    assert originals.run()["searched"] == 0  # none is searched again within a week
    db.execute(text("UPDATE missing_original_records SET last_searched_at = now() - interval '8 days'"))
    db.commit()
    assert originals.run()["searched"] == 1


def test_the_daily_limit_counts_when_acquisitions_were_requested(lib: dict[str, Any], db: Session,
                                                                  acquired: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    _prefs(admin, original_overrides={"nightcore": "auto"}, auto_per_day=1)
    user = _user(db, lib)
    live = _track(db, lib, "Northern Lights (Live)")
    # Wishlisted three days ago, acquired automatically just now: it counts for today.
    old = WishlistItem(user_id=user.id, title="Northern Lights", artists=["Aurora Band"], origin="original",
                       related_track_id=live.id, automatic=True, created_at=datetime.now(UTC) - timedelta(days=3))  # fmt: skip
    db.add(old)
    db.flush()
    job = DownloadJob(job_key="acquire:test:old", state="queued", provider="test", source_kind="track", source_id="old",
                      source_url="https://example.com/old", requested_by_id=user.id)  # fmt: skip
    db.add(job)
    db.flush()
    old.download_job_id = job.id
    db.commit()
    assert automatic_count(db, user, 1) == 1
    _search(db, lib, "Shooting Stars (Nightcore)")
    assert originals.apply(db, _user(db, lib), _track(db, lib, "Shooting Stars (Nightcore)")) == "wishlisted"
    assert acquired == []  # the limit was reached by the earlier request
    # A request made three days ago no longer counts.
    db.execute(
        text(
            "UPDATE download_jobs SET created_at = now() - interval '3 days' WHERE job_key = 'acquire:test:old'"
        )
    )
    db.commit()
    assert automatic_count(db, user, 1) == 0 and automatic_count(db, user, 7) == 1


def test_loop_guards_cover_rule_and_reverse_acquisitions(
    lib: dict[str, Any], db: Session, acquired: list[Any]
) -> None:
    admin: ApiClient = lib["admin"]
    user = _user(db, lib)
    road = _track(db, lib, "Open Road")
    for n in range(3):
        admin.post("/api/v1/playback/events", json={"client_event_id": f"r{n}", "track_id": str(road.id), "played_ms": 190_000,
                                                    "started_at": (datetime.now(UTC) - timedelta(hours=n + 1)).isoformat(), "final": True})  # fmt: skip
    _prefs(admin, reverse_enabled=True, reverse_types=["nightcore"])
    assert reverse.run_for_user(db, _user(db, lib)) == 1  # Open Road seeds reverse discovery
    # Once an originals rule acquired it, it never seeds reverse discovery (nor an original search) again.
    db.add(WishlistItem(user_id=user.id, title="Open Road", artists=["Highway Band"], origin="rule", automatic=True,
                        track_id=road.id, status="added"))  # fmt: skip
    db.commit()
    assert reverse.run_for_user(db, _user(db, lib)) == 0


# --- the record --------------------------------------------------------------------------------------------------


def test_missing_original_record_lifecycle(lib: dict[str, Any], db: Session, acquired: list[Any],
                                            events: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    user = _user(db, lib)
    assert missing.reconcile(db)["records_created"] == 3
    db.commit()
    record = _record(db, lib, "Shooting Stars (Nightcore)")
    assert record.status == "missing" and record.original_artist == "Bag Raiders"
    assert db.get(MissingOriginalRecord, lib["id"]("Open Road")) is None  # an original has none
    _search(db, lib, "Shooting Stars (Nightcore)")
    record = _record(db, lib, "Shooting Stars (Nightcore)")
    assert record.status == "candidate" and record.identity_source == "credit" and record.confidence == 0.92
    assert record.candidate_provider == "deezer" and record.candidate_external_id == "601"
    assert (
        record.evidence["length_ratio"] == pytest.approx(1.25, abs=0.01)
        and record.last_searched_at is not None
    )
    assert record.earliest is not None and record.earliest["release_year"] == 2009
    assert record.direct_source is not None and record.direct_source["title"] == "Shooting Stars"
    discovered = [p for e, p in events if e == "track.original_discovered"]
    assert discovered == [{"track_id": str(record.track_id), "confidence": 0.92, "resolved": False,
                           "candidate": {"title": "Shooting Stars", "artist": "Bag Raiders", "provider": "deezer",
                                         "external_id": "601", "recording_id": str(record.candidate_recording_id)}}]  # fmt: skip
    _search(db, lib, "Shooting Stars (Nightcore)")
    assert (
        len([e for e, _ in events if e == "track.original_discovered"]) == 1
    )  # the same candidate: no new event
    # Wishlisted, then requested.
    nc = lib["tracks"]["Shooting Stars (Nightcore)"]
    cid = admin.get(f"/api/v1/tracks/{nc['id']}/original").json()["candidates"][0]["id"]
    admin.post(f"/api/v1/tracks/{nc['id']}/original/action", json={"action": "wishlist", "candidate_id": cid})
    assert _record(db, lib, "Shooting Stars (Nightcore)").status == "wishlisted"
    admin.post(f"/api/v1/tracks/{nc['id']}/original/action", json={"action": "acquire", "candidate_id": cid})
    assert _record(db, lib, "Shooting Stars (Nightcore)").status == "acquiring"
    item = db.scalar(select(WishlistItem).where(WishlistItem.user_id == user.id))
    assert item is not None
    wishlist.remove(db, item)
    db.commit()
    assert _record(db, lib, "Shooting Stars (Nightcore)").status == "candidate"
    # Ignored: never searched by the hourly pass; resumed later.
    admin.post(f"/api/v1/tracks/{nc['id']}/original/action", json={"action": "ignore"})
    assert _record(db, lib, "Shooting Stars (Nightcore)").status == "ignored"
    db.execute(text("UPDATE missing_original_records SET last_searched_at = NULL"))
    db.commit()
    assert lib["id"]("Shooting Stars (Nightcore)") not in missing.due(db, 10)
    admin.post(f"/api/v1/tracks/{nc['id']}/original/action", json={"action": "unignore"})
    assert _record(db, lib, "Shooting Stars (Nightcore)").status == "candidate"
    # Rejected for everyone: the next search doesn't offer it again.
    out = admin.post(
        f"/api/v1/tracks/{nc['id']}/original/action", json={"action": "reject", "candidate_id": cid}
    ).json()
    assert out["candidates"] == [] and _record(db, lib, "Shooting Stars (Nightcore)").status == "rejected"
    _search(db, lib, "Shooting Stars (Nightcore)")
    assert _record(db, lib, "Shooting Stars (Nightcore)").candidate_recording_id is None
    # It stops being a version: the record goes.
    admin.put(f"/api/v1/tracks/{nc['id']}/version-types", json={"types": []})
    assert missing.reconcile(db)["records_removed"] == 1


def test_the_migration_backfills_records_from_relationships(lib: dict[str, Any], db: Session) -> None:
    path = (
        Path(__file__).resolve().parents[2] / "migrations" / "versions" / "20261214_0054_missing_originals.py"
    )
    spec = importlib.util.spec_from_file_location("m0054", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    _search(db, lib, "Shooting Stars (Nightcore)")
    user = _user(db, lib)
    db.add(WishlistItem(user_id=user.id, title="Northern Lights", artists=["Aurora Band"], origin="original",
                        related_track_id=lib["id"]("Northern Lights (Live)"), status="queued"))  # fmt: skip
    db.execute(text("DELETE FROM missing_original_records"))
    db.commit()
    for statement in (migration.BACKFILL, migration.BACKFILL_CANDIDATES, migration.BACKFILL_WISHLIST):
        db.execute(text(statement))
    db.commit()
    rows = {r.track_id: r for r in db.scalars(select(MissingOriginalRecord))}
    assert set(rows) == {
        lib["id"](t)
        for t in ("Shooting Stars (Nightcore)", "Northern Lights (Live)", "Midnight Sun (Sped Up)")
    }
    nc = rows[lib["id"]("Shooting Stars (Nightcore)")]
    assert (
        nc.status == "candidate" and nc.original_artist == "Bag Raiders" and nc.candidate_external_id == "601"
    )
    assert rows[lib["id"]("Northern Lights (Live)")].status == "acquiring"
    assert rows[lib["id"]("Midnight Sun (Sped Up)")].status == "missing"


def test_the_original_is_linked_when_it_arrives(lib: dict[str, Any], db: Session, fake: FakeProvider, music_dir: Path,
                                                events: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    assert admin.post("/api/v1/library/roots", json={"name": "Managed", "path": str(music_dir.parent / f"managed-{music_dir.name}"),
                                                     "managed": True, "create": True}).status_code == 201  # fmt: skip
    fake.add("ssVid000001", "Bag Raiders - Shooting Stars", uploader="Bag Raiders", duration_s=200)
    fake.search_results["bag raiders shooting stars"] = ["ssVid000001"]
    grant(admin, "channel", "https://www.youtube.com/channel/" + CHANNEL)
    nc = lib["tracks"]["Shooting Stars (Nightcore)"]
    cid = admin.post(f"/api/v1/tracks/{nc['id']}/original/search").json()["candidates"][0]["id"]
    queued = admin.post(
        f"/api/v1/tracks/{nc['id']}/original/action", json={"action": "acquire", "candidate_id": cid}
    ).json()
    assert queued["wishlist"]["status"] == "queued"
    assert run_jobs(db) == ["completed"]
    wishlist.reconcile()
    db.expire_all()
    item = db.scalar(
        select(WishlistItem).where(WishlistItem.related_track_id == lib["id"]("Shooting Stars (Nightcore)"))
    )
    assert item is not None and item.status == "added" and item.track_id is not None
    links = {r.kind: r for r in db.scalars(select(RecordingRelationship).where(
        RecordingRelationship.track_id == lib["id"]("Shooting Stars (Nightcore)")))}  # fmt: skip
    assert links["derived_from"].related_track_id == item.track_id
    assert {(r.method, r.origin, r.status) for r in links.values()} == {
        ("acquired_original", "discovery", "confirmed")
    }
    record = _record(db, lib, "Shooting Stars (Nightcore)")
    assert record.status == "resolved" and record.original_track_id == item.track_id
    assert any(e == "track.original_discovered" and p["resolved"] and p["original_track_id"] == str(item.track_id)
               for e, p in events)  # fmt: skip
    # Detection runs again for both and keeps the links (neither rewritten nor dropped); the song isn't pruned.
    versions.run_pending()
    db.expire_all()
    kept = list(db.scalars(select(RecordingRelationship).where(
        RecordingRelationship.track_id == lib["id"]("Shooting Stars (Nightcore)"), RecordingRelationship.origin == "discovery")))  # fmt: skip
    assert {r.kind for r in kept} == {"recording_of", "derived_from"} and {r.method for r in kept} == {
        "acquired_original"
    }
    original = admin.get(f"/api/v1/tracks/{nc['id']}/original").json()
    assert original["status"] == "in_library" and original["original_track"]["id"] == str(item.track_id)
    # The version's playlists stay as they were: the original is never swapped in.
    pl = admin.post("/api/v1/playlists", json={"name": "NC", "track_ids": [nc["id"]]}).json()
    entries = admin.get(f"/api/v1/playlists/{pl['id']}/entries").json()["items"]
    assert [e["track"]["id"] for e in entries] == [nc["id"]]


def test_musicbrainz_names_the_recording_an_edit_was_made_from(lib: dict[str, Any], db: Session, catalog: FakeCatalog,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.providers.metadata import musicbrainz as mb

    monkeypatch.setattr(mb, "_cache_get", lambda _key: None)
    monkeypatch.setattr(mb, "_cache_put", lambda _key, _data: None)
    edit_id, parent_id = "77777777-7777-4777-8777-777777777777", "88888888-8888-4888-8888-888888888888"
    catalog.musicbrainz[f"recording/{edit_id}"] = {"id": edit_id, "relations": [
        {"type": "edit", "target-type": "recording", "direction": "forward", "recording": {"id": parent_id}}]}  # fmt: skip
    catalog.musicbrainz[f"recording/{parent_id}"] = {"id": parent_id, "title": "Northern Lights", "isrcs": ["GBAAA0900001"],
                                                     "artist-credit": [{"name": "Aurora Band"}], "length": 236000,
                                                     "first-release-date": "2009-03-02"}  # fmt: skip
    catalog.results["northern lights"] = [
        dz(701, "Northern Lights", "Aurora Band", 235, "2009-03-02", isrc="GBAAA0900001")
    ]
    live = _track(db, lib, "Northern Lights (Live)")
    live.musicbrainz_recording_id = uuid.UUID(edit_id)
    db.commit()
    _search(db, lib, "Northern Lights (Live)")
    record = _record(db, lib, "Northern Lights (Live)")
    assert record.identity_source == "musicbrainz" and str(record.musicbrainz_recording_id) == parent_id
    assert (
        record.confidence is not None
        and record.confidence >= 0.97
        and record.evidence["isrc"] == "GBAAA0900001"
    )
    assert record.direct_source is not None and record.direct_source["external_id"] == "701"
    lookups = [f"/ws/2/recording/{edit_id}", f"/ws/2/recording/{parent_id}"]
    assert [c for c in catalog.mb_calls if c in lookups] == lookups
    _search(db, lib, "Northern Lights (Live)")  # the parent is looked up once, then kept
    assert [c for c in catalog.mb_calls if c in lookups] == lookups


# --- preferences and administrator limits ------------------------------------------------------------------------


def test_administrator_defaults_floor_and_caps(lib: dict[str, Any], db: Session, acquired: list[Any]) -> None:
    admin: ApiClient = lib["admin"]
    group = admin.get("/api/v1/settings/discovery").json()
    assert group["default_original_mode"] == "suggest" and group["min_confidence_floor"] == 0.7
    saved = admin.put("/api/v1/settings/discovery", json={**group, "default_original_mode": "wishlist",
                                                          "default_original_overrides": {"live": "disabled"}})  # fmt: skip
    assert saved.status_code == 200, saved.text
    assert (
        admin.put(
            "/api/v1/settings/discovery", json={**group, "default_original_overrides": {"Bad Slug": "auto"}}
        ).status_code
        == 422
    )
    prefs = admin.get("/api/v1/me/discovery-preferences").json()
    assert prefs["original_mode"] == "wishlist" and prefs["original_overrides"] == {"live": "disabled"}
    assert prefs["original_defaults"] is True and prefs["limits"]["max_auto_per_day"] == 10
    _search(db, lib, "Shooting Stars (Nightcore)", "Northern Lights (Live)")
    assert originals.apply(db, _user(db, lib), _track(db, lib, "Northern Lights (Live)")) == "disabled"
    assert originals.apply(db, _user(db, lib), _track(db, lib, "Shooting Stars (Nightcore)")) == "wishlisted"
    db.commit()
    # Saving other preferences keeps following the defaults; changing a mode makes them yours.
    assert _prefs(admin, auto_per_day=3)["original_defaults"] is True
    mine = _prefs(admin, original_overrides={"live": "disabled", "nightcore": "auto"})
    assert mine["original_defaults"] is False and mine["original_mode"] == "wishlist"
    # "Restore defaults": unchanged modes sent with original_defaults go back to the administrator's.
    back = _prefs(admin, original_defaults=True)
    assert back["original_defaults"] is True and back["original_overrides"] == {"live": "disabled"}
    # The administrator's floor and caps win over a person's own settings.
    db.execute(text("DELETE FROM discovery_wishlist"))
    db.commit()
    group = admin.get("/api/v1/settings/discovery").json()
    admin.put("/api/v1/settings/discovery", json={**group, "max_auto_per_day": 0})
    assert policy(db, _user(db, lib)).per_day == 0
    assert originals.apply(db, _user(db, lib), _track(db, lib, "Shooting Stars (Nightcore)")) == "wishlisted"
    assert acquired == []
    admin.put("/api/v1/settings/discovery", json={**group, "min_confidence_floor": 0.95})
    db.execute(text("DELETE FROM discovery_wishlist"))
    db.commit()
    assert originals.apply(db, _user(db, lib), _track(db, lib, "Shooting Stars (Nightcore)")) == "uncertain"
    # Excluded version types are never acted on.
    admin.put("/api/v1/settings/discovery", json=group)
    admin.put("/api/v1/me/version-preferences", json={"excluded_types": ["nightcore"]})
    assert originals.apply(db, _user(db, lib), _track(db, lib, "Shooting Stars (Nightcore)")) == "suggest"
    assert acquired == []


def test_reverse_discovery_quality_caps_and_events(lib: dict[str, Any], db: Session, acquired: list[Any],
                                                   events: list[Any], catalog: FakeCatalog) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    road = lib["tracks"]["Open Road"]
    for n in range(3):
        admin.post("/api/v1/playback/events", json={"client_event_id": f"r{n}", "track_id": road["id"], "played_ms": 190_000,
                                                    "started_at": (datetime.now(UTC) - timedelta(hours=n + 1)).isoformat(), "final": True})  # fmt: skip
    _prefs(
        admin,
        reverse_enabled=True,
        reverse_types=["nightcore", "music_box", "cover"],
        reverse_max_per_composition=5,
    )
    admin.put("/api/v1/me/version-preferences", json={"excluded_types": ["cover"]})
    assert reverse.run_for_user(db, _user(db, lib)) == 2
    db.commit()
    found = admin.get(f"/api/v1/tracks/{road['id']}/versions/external").json()["items"]
    titles = [c["recording"]["title"] for c in found]
    # A nightcore of "Open Road" that doesn't name Highway Band is left out; music box versions are searched now;
    # covers were excluded in the version preferences, so they were never searched.
    assert sorted(titles) == ["Nightcore - Open Road [Highway Band]", "Open Road (Music Box) - Highway Band"]
    assert not any("cover" in q for q in catalog.queries)
    assert len({c["score"] for c in found}) == 2 and all(c["score"] != 0.7 for c in found)
    new = [p for e, p in events if e == "track.alternative_version_discovered"]
    assert len(new) == 2 and {p["track_id"] for p in new} == {road["id"]}
    assert {tuple(p["version_types"]) for p in new} == {("nightcore",), ("music_box",)}
    # Automatic acquisition of what reverse discovery finds: within the limits, as origin "reverse".
    _prefs(admin, reverse_acquire=True, auto_per_day=1, min_confidence=0.8)
    db.execute(text("DELETE FROM discovery_candidates WHERE section = 'alternative_versions'"))
    db.commit()
    reverse.run_for_user(db, _user(db, lib))
    db.commit()
    assert acquired == [("Nightcore - Open Road [Highway Band]", "reverse", True)]
    assert len([e for e, _ in events if e == "track.alternative_version_discovered"]) == 4


def test_find_versions_on_demand(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    road = lib["tracks"]["Open Road"]
    assert admin.get(f"/api/v1/tracks/{road['id']}/versions/external").json()["items"] == []
    out = admin.post(
        f"/api/v1/tracks/{road['id']}/versions/search", json={"version_types": ["nightcore", "music_box"]}
    )
    assert out.status_code == 200, out.text
    assert {c["recording"]["title"] for c in out.json()["items"]} == {"Nightcore - Open Road [Highway Band]",
                                                                       "Open Road (Music Box) - Highway Band"}  # fmt: skip
    assert len(admin.get(f"/api/v1/tracks/{road['id']}/versions/external").json()["items"]) == 2
    rows = reverse.find_versions(db, _track(db, lib, "Open Road"), user=_user(db, lib), types=["nightcore"])
    assert [r.seed for r in rows] == ["nightcore"]


# --- chosen by a person --------------------------------------------------------------------------------------------


def test_a_person_chooses_the_original(
    lib: dict[str, Any], db: Session, catalog: FakeCatalog, app: Any
) -> None:
    admin: ApiClient = lib["admin"]
    sun = lib["tracks"]["Midnight Sun (Sped Up)"]["id"]
    found = admin.post(f"/api/v1/tracks/{sun}/original/search").json()
    assert found["identity"] == "none" and not found["established"]
    assert [c["recording"]["artists"] for c in found["candidates"]] == [["Sol"], ["Luna"]]

    # Any candidate can be confirmed, not only the best: it comes first and a person has now said who it is.
    luna = found["candidates"][1]
    out = admin.post(
        f"/api/v1/tracks/{sun}/original/action", json={"action": "confirm", "candidate_id": luna["id"]}
    )
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["confirmed"] and body["candidates"][0]["id"] == luna["id"]
    assert (body["identity"], body["established"], body["artist"]) == ("person", True, "Luna")
    # Searches stop replacing a confirmed choice (and don't ask the services again).
    asked = len(catalog.queries)
    again = admin.post(f"/api/v1/tracks/{sun}/original/search").json()
    assert again["confirmed"] and again["candidates"][0]["id"] == luna["id"] and len(catalog.queries) == asked

    # Your own words: every result is offered, unfiltered, and nothing becomes a candidate until it's chosen.
    looked = admin.post(f"/api/v1/tracks/{sun}/original/lookup", json={"q": "Northern Lights Aurora Band"})
    assert looked.status_code == 200, looked.text
    [aurora] = looked.json()["items"]
    assert aurora["title"] == "Northern Lights"
    assert len(admin.get(f"/api/v1/tracks/{sun}/original").json()["candidates"]) == 2
    chosen = admin.post(f"/api/v1/tracks/{sun}/original/choose", json={"recording_id": aurora["id"]}).json()
    first = chosen["candidates"][0]
    assert chosen["confirmed"] and first["recording"]["id"] == aurora["id"] and first["confidence"] == 1.0
    assert "Chosen by a person." in [r["text"] for r in first["reasons"]]
    record = _record(db, lib, "Midnight Sun (Sped Up)")
    assert (record.candidate_provider, record.candidate_external_id, record.status) == (
        "deezer",
        "701",
        "candidate",
    )

    # A pasted link to a track on an enabled service, also one rejected for everyone before (choosing lifts it).
    sol = next(c for c in chosen["candidates"] if c["recording"]["artists"] == ["Sol"])
    admin.post(f"/api/v1/tracks/{sun}/original/action", json={"action": "reject", "candidate_id": sol["id"]})
    linked = admin.post(
        f"/api/v1/tracks/{sun}/original/choose", json={"url": "https://www.deezer.com/track/801"}
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["candidates"][0]["recording"]["artists"] == ["Sol"] and linked.json()["confirmed"]
    bad = admin.post(f"/api/v1/tracks/{sun}/original/choose", json={"url": "https://example.com/song"})
    assert bad.status_code == 422
    assert admin.post(f"/api/v1/tracks/{sun}/original/choose", json={}).status_code == 422
    gone = admin.post(
        f"/api/v1/tracks/{sun}/original/choose", json={"url": "https://www.deezer.com/track/999"}
    )
    assert gone.status_code in (404, 424)

    # A track in the library: an edit is linked to it at once (made from it), confirmed in your name.
    assert admin.post(f"/api/v1/tracks/{sun}/original/choose", json={"track_id": sun}).status_code == 422
    road = lib["tracks"]["Open Road"]["id"]
    done = admin.post(f"/api/v1/tracks/{sun}/original/choose", json={"track_id": road})
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "in_library" and done.json()["original_track"]["id"] == road
    db.expire_all()
    derived = db.scalar(select(RecordingRelationship).where(RecordingRelationship.track_id == uuid.UUID(sun),
                                                            RecordingRelationship.kind == "derived_from"))  # fmt: skip
    assert derived is not None and (derived.status, derived.origin, str(derived.related_track_id)) == (
        "confirmed",
        "user",
        road,
    )
    assert _record(db, lib, "Midnight Sun (Sped Up)").status == "resolved"

    # A performance (a live version) performs the song of the track chosen, which becomes its original recording.
    live = lib["tracks"]["Northern Lights (Live)"]["id"]
    out = admin.post(f"/api/v1/tracks/{live}/original/choose", json={"track_id": road})
    assert out.status_code == 200, out.text
    assert out.json()["status"] == "in_library" and out.json()["original_track"]["id"] == road
    # The original itself isn't a version; people who don't review versions can't choose.
    assert admin.post(f"/api/v1/tracks/{road}/original/choose", json={"track_id": live}).status_code == 409
    admin.post(
        "/api/v1/users", json={"username": "listener", "password": "listener-pass-1", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        listener = login(c, "listener", "listener-pass-1")
        nc = lib["tracks"]["Shooting Stars (Nightcore)"]["id"]
        assert (
            listener.post(f"/api/v1/tracks/{nc}/original/choose", json={"track_id": road}).status_code == 403
        )
        assert listener.post(f"/api/v1/tracks/{nc}/original/lookup", json={"q": "x"}).status_code == 403


# --- the collection ----------------------------------------------------------------------------------------------


def test_missing_originals_collection_and_bulk_actions(lib: dict[str, Any], db: Session, app: Any,
                                                       acquired: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    _search(db, lib, "Shooting Stars (Nightcore)", "Northern Lights (Live)", "Midnight Sun (Sped Up)")
    page = admin.get("/api/v1/library/missing-originals").json()
    assert page["total"] == 3 and page["counts"]["candidate"] == 3
    rows = {r["track"]["title"]: r for r in page["items"]}
    nc = rows["Shooting Stars (Nightcore)"]
    assert nc["relationship"] == "derived_from" and nc["version_types"] == ["nightcore"]
    assert nc["original_artist"] == "Bag Raiders" and nc["established"] and nc["confidence"] == 0.92
    assert nc["candidate"]["recording"]["artists"] == ["Bag Raiders"] and nc["availability"] == "unknown"
    assert nc["wishlist"] is None and nc["status"] == "candidate"
    assert rows["Northern Lights (Live)"]["relationship"] == "recording_of"
    sun = rows["Midnight Sun (Sped Up)"]
    assert not sun["established"] and sun["confidence"] <= 0.5 and sun["original_artist"] is None
    assert [r["track"]["title"] for r in admin.get("/api/v1/library/missing-originals",
                                                   params={"version_type": "live"}).json()["items"]] == ["Northern Lights (Live)"]  # fmt: skip
    assert admin.get("/api/v1/library/missing-originals", params={"q": "midnight"}).json()["total"] == 1
    ids = [rows[t]["track"]["id"] for t in ("Shooting Stars (Nightcore)", "Northern Lights (Live)")]
    act = "/api/v1/library/missing-originals/actions"
    # Bulk wishlist: both originals land on the wishlist, linked to their versions.
    results = admin.post(act, json={"track_ids": ids, "action": "wishlist"}).json()["items"]
    assert [r["ok"] for r in results] == [True, True] and {r["status"] for r in results} == {"wishlisted"}
    wished = admin.get("/api/v1/library/missing-originals", params={"status": "wishlisted"}).json()["items"]
    assert {r["wishlist"]["origin"] for r in wished} == {"original"}
    # Bulk confirm and reject (people who review versions).
    assert admin.post(act, json={"track_ids": [ids[0]], "action": "confirm"}).json()["items"][0]["ok"]
    assert admin.get("/api/v1/library/missing-originals", params={"q": "shooting"}).json()["items"][0][
        "confirmed"
    ]
    rejected = admin.post(act, json={"track_ids": [sun["track"]["id"]], "action": "reject"}).json()["items"][
        0
    ]
    assert rejected["ok"] and rejected["status"] == "candidate"  # the next candidate (Luna) takes its place
    # Bulk ignore: out of the open list, counted as ignored.
    admin.post(act, json={"track_ids": [sun["track"]["id"]], "action": "ignore"})
    after = admin.get("/api/v1/library/missing-originals").json()
    assert after["total"] == 2 and after["counts"]["ignored"] == 1
    # Each one on its own: a missing record fails alone.
    mixed = admin.post(act, json={"track_ids": [ids[0], str(uuid.uuid4())], "action": "confirm"}).json()[
        "items"
    ]
    assert [r["ok"] for r in mixed] == [True, False]
    # Listeners may look and wishlist, not confirm or acquire.
    admin.post(
        "/api/v1/users", json={"username": "listener", "password": "listener-pass-1", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        listener = login(c, "listener", "listener-pass-1")
        assert listener.get("/api/v1/library/missing-originals").json()["total"] == 2
        assert listener.post(act, json={"track_ids": ids, "action": "confirm"}).status_code == 403
        assert listener.post(act, json={"track_ids": ids, "action": "acquire"}).status_code == 403
        assert listener.post(act, json={"track_ids": ids, "action": "always"}).status_code == 403
        assert listener.post(act, json={"track_ids": [ids[1]], "action": "dismiss"}).json()["items"][0]["ok"]
        assert listener.get(f"/api/v1/tracks/{ids[1]}/original").json()["candidates"] == []
    # Bulk acquire for an administrator; "always" turns on automatic originals for the type.
    assert (
        admin.post(act, json={"track_ids": [ids[1]], "action": "acquire"}).json()["items"][0]["status"]
        == "acquiring"
    )
    always = admin.post(act, json={"track_ids": [ids[0]], "action": "always"}).json()["items"][0]
    assert (
        always["ok"]
        and admin.get("/api/v1/me/discovery-preferences").json()["original_overrides"]["nightcore"] == "auto"
    )
    # Searching the services again is limited to 20 at a time.
    too_many = admin.post(act, json={"track_ids": [str(uuid.uuid4()) for _ in range(21)], "action": "search"})
    assert too_many.status_code == 422
