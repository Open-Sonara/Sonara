"""Sonara Collections (Phase 35) experience: sharing, history and milestones, listening modes, import and export,
lifecycle and media cleanup, the overview and matrix, missing videos, Rewind collection insights, sidebar pins and
the smart playlist templates."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artist,
    AudioFile,
    Collection,
    CollectionHistory,
    CollectionJob,
    CollectionMilestone,
    CollectionRequirement,
    CollectionShare,
    Composition,
    DownloadJob,
    DuplicateBackup,
    ExternalRecording,
    ExternalRecordingIdentifier,
    Favorite,
    FollowedArtist,
    LibraryRoot,
    ListeningEvent,
    MissingOriginalRecord,
    MissingRecording,
    MusicVideo,
    Notification,
    Playlist,
    PlaylistEntry,
    RecordingRelationship,
    RecordingVersionAssignment,
    ReleaseEdition,
    ReleaseEditionStats,
    ReleaseGroup,
    Track,
    TrackArtist,
    TrackExternalId,
    TrackVideoLink,
    User,
    UserTrackStatistics,
    VideoFile,
    WishlistItem,
)
from sonara.services.collections import history, keys
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
BASE = "/api/v1/collections"


@pytest.fixture
def people(app: Any, client: TestClient) -> dict[str, Any]:
    admin = complete_setup(client)
    ids = {}
    for name, role in (("sam", "user"), ("ivy", "user"), ("lea", "library_manager")):
        r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1",
                                              "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
        ids[name] = r.json()["id"]
    return {"admin": admin, "ids": ids}


class _As:
    def __init__(self, app: Any, name: str) -> None:
        self.client = TestClient(app, base_url="http://testserver")
        self.client.__enter__()
        self.api = login(self.client, name, f"{name}-password-1")

    def __enter__(self) -> ApiClient:
        return self.api

    def __exit__(self, *exc: object) -> None:
        self.client.__exit__(None, None, None)


def _user(db: Session, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def _artist(db: Session, name: str = "Band", mbid: uuid.UUID | None = None) -> Artist:
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=mbid)
    db.add(artist)
    db.flush()
    return artist


def _album(db: Session, title: str, artist: Artist, **kw: Any) -> Album:
    album = Album(title=title, title_normalized=title.lower(), album_artist_id=artist.id, **kw)
    db.add(album)
    db.flush()
    return album


def _track(db: Session, title: str, *, artist: Artist | None = None, album: Album | None = None,
           available: bool = True, number: int | None = None, **kw: Any) -> Track:  # fmt: skip
    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None, available=available,
                  search_text=title.lower(), track_number=number, disc_number=1 if number else None, **kw)  # fmt: skip
    db.add(track)
    db.flush()
    if artist is not None:
        db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
        db.flush()
    return track


def _req(db: Session, collection_id: uuid.UUID, *, track: Track | None = None, satisfaction: str | None = None,
         state: str = "eligible", edition: ReleaseEdition | None = None, position: int | None = None, sort: int = 0,
         playable: bool | None = True, title: str | None = None, satisfied_at: datetime | None = None,
         missing: MissingRecording | None = None, identity: str | None = None, source: str = "user",
         external: uuid.UUID | None = None, release: str | None = None) -> CollectionRequirement:  # fmt: skip
    ident = identity or (f"track:{track.id}" if track is not None else f"ext:{uuid.uuid4()}")
    key = keys.position_key(edition.id, 1, position) if edition is not None and position else ident
    row = CollectionRequirement(
        collection_id=collection_id, requirement_key=key, identity_key=ident,
        kind="edition_track" if edition is not None and position else "recording",
        edition_id=edition.id if edition else None, title=title or (track.title if track else "Untitled"),
        release_title=release, disc_number=1 if position else None, position=position, sort_key=sort, state=state,
        satisfaction=satisfaction or ("owned" if track is not None else "missing"),
        satisfied_track_id=track.id if track is not None and (satisfaction or "owned") != "missing" else None,
        satisfied_at=satisfied_at or (datetime.now(UTC) if track is not None else None),
        playable=playable if track is not None else None, missing_recording_id=missing.id if missing else None,
        source=source, external_recording_id=external)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _create(api: ApiClient, **body: Any) -> dict[str, Any]:
    payload = {"kind": "custom", "name": "Mine", **body}
    r = api.post(BASE, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


# --- sharing ------------------------------------------------------------------------------------------------------


def test_sharing_scopes_permissions_and_notifications(app: Any, people: dict[str, Any], db: Session) -> None:
    ids = people["ids"]
    admin: ApiClient = people["admin"]
    track = _track(db, "Kept")
    db.commit()
    with _As(app, "sam") as sam, _As(app, "ivy") as ivy, _As(app, "lea") as lea:
        cid = _create(sam, name="Road trip")["id"]
        assert ivy.get(f"{BASE}/{cid}").status_code == 404  # private
        r = sam.put(f"{BASE}/{cid}/shares", json={"shares": [{"user_id": ids["ivy"], "access": "view"}]})
        assert r.status_code == 200, r.text
        assert r.json()["items"] == [{"user_id": ids["ivy"], "role": None, "access": "view", "name": "Ivy",
                                      "can_use": True}]  # fmt: skip
        got = ivy.get(f"{BASE}/{cid}").json()
        assert got["scope"] == "shared" and got["access"] == "view"
        assert ivy.patch(f"{BASE}/{cid}", json={"name": "Hijacked"}).status_code == 403
        assert ivy.get(f"{BASE}/{cid}/shares").status_code == 403  # only managers see and change shares
        assert ivy.put(f"{BASE}/{cid}/shares", json={"shares": []}).status_code == 403
        # the person it was shared with is told right away, even though Collections notifications come as a daily
        # digest by default (the digest doesn't summarize shares); sharing again doesn't notify twice
        from sonara.services import notifications

        assert notifications.frequency(db, uuid.UUID(ids["ivy"]), "collections") == "daily"
        note = db.scalar(select(Notification).where(Notification.user_id == uuid.UUID(ids["ivy"]),
                                                    Notification.category == "collections"))  # fmt: skip
        assert note is not None and note.data["collection_id"] == cid
        # collaborative
        sam.put(f"{BASE}/{cid}/shares", json={"shares": [{"user_id": ids["ivy"], "access": "edit"},
                                                         {"role": "library_manager", "access": "view"}]})  # fmt: skip
        assert ivy.patch(f"{BASE}/{cid}", json={"name": "Road trip 2026"}).status_code == 200
        assert lea.get(f"{BASE}/{cid}").json()["access"] == "manage"
        # validation
        assert sam.put(f"{BASE}/{cid}/shares", json={"shares": [{"user_id": str(uuid.uuid4()), "access": "view"}]
                                                     }).status_code == 404  # fmt: skip
        assert (
            sam.put(f"{BASE}/{cid}/shares", json={"shares": [{"role": "nope", "access": "view"}]}).status_code
            == 404
        )
        bad = sam.put(
            f"{BASE}/{cid}/shares",
            json={"shares": [{"user_id": ids["ivy"], "role": "user", "access": "view"}]},
        )
        assert bad.status_code == 400
        # unsharing makes it private again
        assert sam.put(f"{BASE}/{cid}/shares", json={"shares": []}).json() == {"items": []}
        assert sam.get(f"{BASE}/{cid}").json()["scope"] == "personal"
        assert ivy.get(f"{BASE}/{cid}").status_code == 404
    # system collections aren't shared
    system = _create(admin, name="Server", scope="system")["id"]
    assert admin.put(f"{BASE}/{system}/shares", json={"shares": [{"user_id": ids["sam"], "access": "view"}]}
                     ).status_code == 409  # fmt: skip
    db.expire_all()
    assert db.get(Track, track.id) is not None  # sharing never touches media
    actions = [
        r.action
        for r in db.scalars(
            select(CollectionHistory).where(CollectionHistory.collection_id == uuid.UUID(cid))
        )
    ]
    assert actions.count("shared") == 3
    assert db.scalar(select(func.count()).select_from(CollectionShare)) == 0


# --- history and milestones ----------------------------------------------------------------------------------------


def test_history_pages_filters_and_cleanup(app: Any, people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    cid = _create(admin, name="Story")["id"]
    admin.post(f"{BASE}/{cid}/pause")
    admin.post(f"{BASE}/{cid}/resume")
    admin.patch(f"{BASE}/{cid}", json={"description": "Changed"})
    first = admin.get(f"{BASE}/{cid}/history", params={"limit": 2}).json()
    assert [i["action"] for i in first["items"]] == ["updated", "resumed"]
    assert first["items"][0]["actor"]["name"] and first["items"][0]["label"] == "Collection updated"
    rest = admin.get(f"{BASE}/{cid}/history", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [i["action"] for i in rest["items"]] == ["paused", "created"] and rest["next_cursor"] is None
    only = admin.get(f"{BASE}/{cid}/history", params=[("action", "paused"), ("action", "created")]).json()
    assert [i["action"] for i in only["items"]] == ["paused", "created"]
    assert admin.get(f"{BASE}/{cid}/history", params={"cursor": "nonsense"}).status_code == 400
    # retention: old rows go, rows a milestone refers to stay
    collection = db.get(Collection, uuid.UUID(cid))
    owner = _user(db, "admin")
    assert collection is not None
    old = history.record(db, collection, "updated", details={"changed": ["x"]})
    kept = history.record(db, collection, "completed", details={})
    db.add(
        CollectionMilestone(user_id=owner.id, code="first_completed_album", history_id=kept.id, details={})
    )
    for row in (old, kept):
        row.updated_at = row.created_at = datetime.now(UTC) - timedelta(days=400)
    db.commit()
    assert history.cleanup(db, keep_days=365) == 1
    db.commit()
    assert db.get(CollectionHistory, old.id) is None and db.get(CollectionHistory, kept.id) is not None


def test_milestones_only_from_verified_events(app: Any, people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    owner = _user(db, "admin")
    artist = _artist(db, "Score Composer")
    album = _album(db, "The Film", artist, album_type="soundtrack")
    db.commit()
    cid = uuid.UUID(
        _create(admin, kind="release", name="The Film", definition={"album_id": str(album.id)})["id"]
    )
    collection = db.get(Collection, cid)
    assert collection is not None
    collection.eligible_count = collection.satisfied_count = 12
    history.record(db, collection, "completed", details={"eligible": 12})  # unverified: no milestone
    db.commit()
    assert admin.get(f"{BASE}/milestones").json()["items"] == []
    history.record(db, collection, "completed", details={"eligible": 12}, verified=True)
    db.commit()
    codes = {m["code"] for m in admin.get(f"{BASE}/milestones").json()["items"]}
    assert codes == {"first_completed_album", "first_completed_soundtrack", "largest_completed_collection"}
    # a second verified completion doesn't repeat them; a bigger collection moves the personal best
    bigger = db.get(Collection, uuid.UUID(_create(admin, kind="custom", name="Big")["id"]))
    assert bigger is not None
    bigger.eligible_count = bigger.satisfied_count = 40
    history.record(db, bigger, "completed", verified=True)
    db.commit()
    rows = list(db.scalars(select(CollectionMilestone).where(CollectionMilestone.user_id == owner.id)))
    assert len(rows) == 3
    best = next(r for r in rows if r.code == "largest_completed_collection")
    assert best.details["size"] == 40 and best.collection_id == bigger.id
    # a hundred verified acquisitions (unverified ones don't count)
    for _ in range(30):
        history.record(db, collection, "recording_acquired", merge=False)
    db.commit()
    for n in range(100):
        history.record(db, collection, "recording_acquired", verified=True, merge=n % 2 == 0)
    db.commit()
    codes = {m["code"] for m in admin.get(f"{BASE}/milestones").json()["items"]}
    assert "hundredth_acquired_recording" in codes
    # fully replicated
    collection.replicated_count = 12
    history.record(db, collection, "replication_completed", verified=True)
    # the longest monitored artist comes from the follow
    db.add(FollowedArtist(user_id=owner.id, name="Score Composer", name_key="score composer", artist_id=artist.id,
                          monitoring="full", monitoring_started_at=datetime.now(UTC) - timedelta(days=40)))  # fmt: skip
    db.commit()
    items = admin.get(f"{BASE}/milestones").json()["items"]
    by_code = {m["code"]: m for m in items}
    assert "first_fully_replicated_collection" in by_code
    assert (
        by_code["longest_monitored_artist"]["details"]["days"] == 40
        and by_code["longest_monitored_artist"]["ongoing"]
    )
    assert all("listen" not in m["description"].lower() for m in items)
    # milestones are told right away (not held for the Collections digest, which doesn't summarize them)
    assert db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == owner.id, Notification.category == "collections")) >= 4  # fmt: skip


# --- listening modes ------------------------------------------------------------------------------------------------


def test_listening_modes_queue_only_available_owned_recordings(
    app: Any, people: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = people["admin"]
    owner = _user(db, "admin")
    artist = _artist(db)
    old = _album(db, "First", artist, release_year=2001)
    new = _album(db, "Second", artist, release_year=2010)
    a1, a2 = (
        _track(db, "A1", artist=artist, album=old, number=1),
        _track(db, "A2", artist=artist, album=old, number=2),
    )
    b1 = _track(db, "B1", artist=artist, album=new, number=1)
    gone = _track(db, "B2", artist=artist, album=new, number=2, available=False)
    excluded = _track(db, "B3", artist=artist, album=new, number=3)
    unverified = _track(db, "B4", artist=artist, album=new, number=4)
    db.commit()
    cid = uuid.UUID(_create(admin, kind="recording_set", name="Band")["id"])
    for n, t in enumerate([b1, a2, a1, gone]):
        _req(db, cid, track=t, sort=n)
    _req(db, cid, track=excluded, state="excluded", sort=10)
    _req(db, cid, track=unverified, satisfaction="unverified", sort=11)
    _req(db, cid, title="Never owned", sort=12)
    db.add(UserTrackStatistics(user_id=owner.id, track_id=b1.id, play_count=9))
    db.add(UserTrackStatistics(user_id=owner.id, track_id=a2.id, play_count=2))
    db.commit()

    def listen(mode: str, **params: Any) -> dict[str, Any]:
        r = admin.get(f"{BASE}/{cid}/listen", params={"mode": mode, **params})
        assert r.status_code == 200, r.text
        return r.json()

    out = listen("in_order")
    assert [t["title"] for t in out["tracks"]] == ["B1", "A2", "A1"]
    assert out["skipped_unavailable"] == 1 and out["context"] == {
        "type": "collection",
        "id": str(cid),
        "name": "Band",
    }
    assert [t["title"] for t in listen("discography_journey")["tracks"]] == ["A1", "A2", "B1"]
    assert [t["title"] for t in listen("rediscover")["tracks"]] == ["A1", "A2", "B1"]
    assert [t["title"] for t in listen("in_order", limit=2)["tracks"]] == ["B1", "A2"]
    assert listen("in_order", limit=2)["truncated"] is True
    evolution = listen("evolution")
    assert {t["title"] for t in evolution["tracks"]} == {"A1", "A2", "B1"}
    # album marathon plays only complete albums: none known yet
    marathon = listen("album_marathon")
    assert marathon["tracks"] == [] and marathon["message"]
    db.add(
        ReleaseEditionStats(album_id=old.id, expected=2, owned=2, missing=0, provisional=False, dirty=False)
    )
    db.commit()
    assert [t["title"] for t in listen("album_marathon")["tracks"]] == ["A1", "A2"]
    # newly completed: what joined in the last 30 days, newest first
    db.execute(CollectionRequirement.__table__.update().where(CollectionRequirement.satisfied_track_id == a1.id)
               .values(satisfied_at=datetime.now(UTC) - timedelta(days=60)))  # fmt: skip
    db.commit()
    assert "A1" not in [t["title"] for t in listen("newly_completed")["tracks"]]
    assert admin.get(f"{BASE}/{cid}/listen", params={"mode": "shuffle_everything"}).status_code == 422


def test_original_and_cover_and_version_explorer(app: Any, people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    artist = _artist(db, "Writer")
    other = _artist(db, "Coverer")
    original = _track(db, "Song", artist=artist)
    cover = _track(db, "Song (Cover)", artist=other)
    live = _track(db, "Song (Live)", artist=artist)
    work = Composition(title="Song", title_normalized="song", original_track_id=original.id)
    db.add(work)
    db.flush()
    for t, conf in ((original, 0.99), (cover, 0.9), (live, 0.8)):
        db.add(RecordingRelationship(track_id=t.id, kind="recording_of", composition_id=work.id, status="confirmed",
                                     confidence=conf))  # fmt: skip
    db.add(RecordingVersionAssignment(track_id=cover.id, version_slug="cover", status="confirmed"))
    db.add(RecordingVersionAssignment(track_id=live.id, version_slug="live", status="confirmed"))
    db.commit()
    cid = uuid.UUID(_create(admin, kind="recording_set", name="Originals")["id"])
    _req(db, cid, track=original)
    db.commit()
    pairs = admin.get(f"{BASE}/{cid}/listen", params={"mode": "original_and_cover"}).json()
    assert [t["title"] for t in pairs["tracks"]] == ["Song", "Song (Cover)"]  # covers come from the library
    versions = admin.get(f"{BASE}/{cid}/listen", params={"mode": "version_explorer"}).json()
    assert [t["title"] for t in versions["tracks"]] == ["Song", "Song (Cover)", "Song (Live)"]
    # an unplayable cover is left out
    cover.available = False
    db.commit()
    pairs = admin.get(f"{BASE}/{cid}/listen", params={"mode": "original_and_cover"}).json()
    assert pairs["tracks"] == [] and pairs["skipped_unavailable"] == 1 and pairs["message"]


# --- import and export ----------------------------------------------------------------------------------------------


@pytest.fixture
def requirement_stubs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[uuid.UUID]]]:
    """Stand-ins for the identity builder's requirements.add and the monitoring builder's exclusions.apply."""
    from sonara.services.collections import exclusions, requirements

    applied: list[tuple[str, list[uuid.UUID]]] = []

    def add(db: Session, user: User, collection: Collection, items: list[dict[str, Any]], *,
            source: str = "user") -> list[CollectionRequirement]:  # fmt: skip
        out = []
        for n, item in enumerate(items):
            identity = keys.identity_key(musicbrainz_recording_id=item.get("musicbrainz_recording_id"),
                                         isrc=item.get("isrc"), external_recording_id=item.get("external_recording_id"),
                                         track_id=item.get("track_id"))  # fmt: skip
            if db.scalar(select(CollectionRequirement.id).where(CollectionRequirement.collection_id == collection.id,
                                                                CollectionRequirement.requirement_key == identity)):  # fmt: skip
                continue
            row = CollectionRequirement(collection_id=collection.id, requirement_key=identity, identity_key=identity,
                                        kind="recording", title=item.get("title"), artist_name=item.get("artist"),
                                        track_id=item.get("track_id"), external_recording_id=item.get("external_recording_id"),
                                        source=source, sort_key=n)  # fmt: skip
            db.add(row)
            out.append(row)
        db.flush()
        return out

    def apply(db: Session, user: User, collection: Collection, ids: list[uuid.UUID], action: str, *,
              reason: str | None = None) -> dict[str, Any]:  # fmt: skip
        applied.append((action, list(ids)))
        for rid in ids:
            row = db.get(CollectionRequirement, rid)
            assert row is not None
            row.state, row.exclusion_reason = ("excluded" if action == "exclude" else "ignored"), reason
        db.flush()
        return {"changed": len(ids)}

    monkeypatch.setattr(requirements, "add", add)
    monkeypatch.setattr(exclusions, "apply", apply)
    return applied


def test_export_import_round_trip_without_secrets(app: Any, people: dict[str, Any], db: Session,
                                                  requirement_stubs: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.collections import events

    emitted: list[tuple[str, dict[str, Any]]] = []
    original_emit = events.emit
    monkeypatch.setattr(
        events, "emit", lambda db, t, c, p, **kw: (emitted.append((t, p)), original_emit(db, t, c, p, **kw))
    )
    admin: ApiClient = people["admin"]
    artist = _artist(db, "Band", mbid=uuid.uuid4())
    owned = _track(db, "Owned", artist=artist, isrc="GBAYE2100001")
    db.add(TrackExternalId(provider="deezer", external_id="12345", track_id=owned.id, source="manual"))
    ext = ExternalRecording(title="Wanted", artists=["Band"], title_key="wanted", artist_key="band")
    db.add(ext)
    db.flush()
    db.add(
        ExternalRecordingIdentifier(
            provider="spotify", external_id="4uLU6hMCjMI75M1A2tKUQC", recording_id=ext.id
        )
    )
    db.commit()
    mbrec = uuid.uuid4()
    created = _create(admin, kind="recording_set", name="Mixtape", description="For the road",
                      artwork_url="https://images.example.com/cover.jpg?X-Amz-Signature=abc&X-Amz-Expires=60")  # fmt: skip
    cid = uuid.UUID(created["id"])
    _req(db, cid, track=owned, identity="isrc:GBAYE2100001", sort=0)
    _req(db, cid, identity=f"ext:{ext.id}", external=ext.id, title="Wanted", sort=1)
    _req(db, cid, identity=f"mbrec:{mbrec}", title="Skipped one", state="excluded", sort=2)
    db.commit()
    r = admin.get(f"{BASE}/{cid}/export")
    assert r.status_code == 200, r.text
    file = r.json()
    text = json.dumps(file)
    assert file["format"] == "sonara-collection" and file["public"] is True and file["artwork_url"] is None
    for secret in (str(cid), str(owned.id), str(ext.id), "storage://", "relative_path", "X-Amz", "owner"):
        assert secret not in text, secret
    reqs = {e["title"]: e for e in file["requirements"]}
    assert reqs["Owned"]["isrc"] == "GBAYE2100001" and reqs["Owned"]["provider_ids"] == {"deezer": "12345"}
    assert reqs["Wanted"]["provider_ids"] == {"spotify": "4uLU6hMCjMI75M1A2tKUQC"}
    assert (
        reqs["Skipped one"]["musicbrainz_recording_id"] == str(mbrec)
        and reqs["Skipped one"]["state"] == "excluded"
    )
    # import it back: paused, automation off, for review; identities preserved
    file["monitoring"], file["acquisition_mode"] = "full", "auto"
    r = admin.post(f"{BASE}/import", json={"content": file, "name": "Mixtape copy"})
    assert r.status_code == 201, r.text
    body = r.json()
    imported = body["collection"]
    assert (
        imported["state"] == "paused" and imported["needs_review"] is True and imported["origin"] == "import"
    )
    assert imported["monitoring"] == "disabled" and imported["acquisition_mode"] == "disabled"
    assert body["review"]["automation"]["monitoring_in_file"] == "full"
    assert (
        body["review"]["requirements"]["added"] == 3
        and body["review"]["requirements"]["exclusions_applied"] == 1
    )
    new_keys = {r.identity_key: r.state for r in db.scalars(select(CollectionRequirement).where(
        CollectionRequirement.collection_id == uuid.UUID(imported["id"])))}  # fmt: skip
    assert new_keys == {
        "isrc:GBAYE2100001": "eligible",
        f"ext:{ext.id}": "eligible",
        f"mbrec:{mbrec}": "excluded",
    }
    assert ("collection.review_required", {"count": 1, "kind": "import"}) in emitted
    assert db.scalar(select(func.count()).select_from(CollectionHistory).where(
        CollectionHistory.collection_id == uuid.UUID(imported["id"]), CollectionHistory.action == "imported")) == 1  # fmt: skip
    # CSV: one requirement per row, and it reads back
    csv_text = admin.get(f"{BASE}/{cid}/export", params={"format": "csv"})
    assert csv_text.status_code == 200 and csv_text.headers["content-type"].startswith("text/csv")
    assert "attachment" in csv_text.headers["content-disposition"]
    lines = csv_text.text.strip().splitlines()
    assert lines[0].startswith("title,artist,album") and len(lines) == 4
    r = admin.post(f"{BASE}/import", json={"text": csv_text.text, "filename": "mixtape.csv"})
    assert r.status_code == 201, r.text
    assert r.json()["review"]["requirements"]["added"] == 3
    # a backup keeps this server's ids, and only managers get one
    backup = admin.get(f"{BASE}/{cid}/export", params={"public": "false"}).json()
    assert backup["public"] is False and any(e.get("track_id") is None for e in backup["requirements"])
    with _As(app, "ivy") as ivy:
        sam_collection = _create(ivy, name="Ivy's")
        assert ivy.get(f"{BASE}/{sam_collection['id']}/export", params={"public": "false"}).status_code == 200
    # invalid files are refused without creating anything
    before = db.scalar(select(func.count()).select_from(Collection))
    assert admin.post(f"{BASE}/import", json={"content": {"format": "nope"}}).status_code == 422
    assert admin.post(f"{BASE}/import", json={"content": {**file, "format_version": 9}}).status_code == 422
    assert admin.post(f"{BASE}/import", json={"content": file, "text": "x"}).status_code == 422
    assert db.scalar(select(func.count()).select_from(Collection)) == before


def test_csv_export_never_runs_as_formulas_and_reads_back(people: dict[str, Any], db: Session,
                                                          requirement_stubs: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = people["admin"]
    cid = uuid.UUID(_create(admin, kind="recording_set", name="Odd names")["id"])
    formula = "=HYPERLINK(1)"
    _req(db, cid, identity=f"mbrec:{uuid.uuid4()}", title=formula, sort=0)
    _req(db, cid, identity=f"mbrec:{uuid.uuid4()}", title="+44", sort=1)
    db.commit()
    text = admin.get(f"{BASE}/{cid}/export", params={"format": "csv"}).text
    assert [line.split(",")[0] for line in text.splitlines()] == ["title", f"'{formula}", "'+44"]
    from sonara.services.collections import portable

    rows = portable._own_csv(text)
    assert rows is not None and [r["title"] for r in rows] == [formula, "+44"]
    assert admin.post(f"{BASE}/import", json={"text": text, "filename": "odd.csv"}).status_code == 201


def test_import_resolves_subjects_by_public_ids_and_never_widens(app: Any, people: dict[str, Any], db: Session,
                                                                 requirement_stubs: Any) -> None:  # fmt: skip
    admin: ApiClient = people["admin"]
    mbid = uuid.uuid4()
    artist = _artist(db, "Known", mbid=mbid)
    db.commit()
    base = {"format": "sonara-collection", "format_version": 1, "name": "X"}
    # an artist found by MusicBrainz id
    r = admin.post(f"{BASE}/import", json={"content": {**base, "kind": "artist", "definition": {"release_types": ["album"]},
                                                       "subject": {"artist": {"name": "Known", "musicbrainz_id": str(mbid)}}}})  # fmt: skip
    assert r.status_code == 201, r.text
    assert (
        r.json()["collection"]["artist_id"] == str(artist.id) and r.json()["collection"]["kind"] == "artist"
    )
    # an album this server doesn't have becomes a recording set of the file's recordings, never a wider collection
    r = admin.post(f"{BASE}/import", json={"content": {**base, "kind": "release", "definition": {},
                                                       "subject": {"album": {"title": "Unknown", "musicbrainz_release_id": str(uuid.uuid4())}},
                                                       "requirements": [{"title": "Track 1", "isrc": "USRC17607839"}]}})  # fmt: skip
    body = r.json()
    assert body["collection"]["kind"] == "recording_set" and body["review"]["kind_changed"] is True
    assert body["review"]["notes"] and body["review"]["requirements"]["added"] == 1
    # rules naming genres this server doesn't have are dropped; none left -> a recording set
    rules = {
        "match": "all",
        "rules": [{"field": "genre", "op": "eq", "value": {"ref": {"genre": "no-such-genre"}}}],
    }
    r = admin.post(
        f"{BASE}/import", json={"content": {**base, "kind": "dynamic", "definition": {"rules": rules}}}
    )
    assert r.json()["collection"]["kind"] == "recording_set"
    # a system file imported by someone who can't manage collections is personal
    with _As(app, "sam") as sam:
        r = sam.post(f"{BASE}/import", json={"content": {**base, "kind": "custom", "scope": "system"}})
        assert r.json()["collection"]["scope"] == "personal" and r.json()["review"]["scope_changed"] is True


def test_playlist_files_and_templates_become_recording_sets(app: Any, people: dict[str, Any], db: Session,
                                                            requirement_stubs: Any) -> None:  # fmt: skip
    from sonara.services import templates

    admin: ApiClient = people["admin"]
    m3u = "#EXTM3U\n#EXTINF:215,Band - Song One\n/music/Band/song1.mp3\n#EXTINF:180,Band - Song Two\n/music/two.mp3\n"
    r = admin.post(f"{BASE}/import", json={"text": m3u, "filename": "road.m3u", "name": "Road"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["collection"]["kind"] == "recording_set" and body["collection"]["state"] == "paused"
    assert body["review"]["requirements"]["added"] == 2
    rows = list(db.scalars(select(CollectionRequirement).where(
        CollectionRequirement.collection_id == uuid.UUID(body["collection"]["id"]))))  # fmt: skip
    assert all(r.identity_key.startswith("ext:") for r in rows)
    assert "/music/" not in json.dumps(body)  # file paths from playlists are never kept
    # the same title twice reuses one external recording (by exact title, never folded across versions)
    admin.post(
        f"{BASE}/import", json={"text": "Band - Song One\nBand - Song One (Live)", "filename": "x.txt"}
    )
    assert (
        db.scalar(
            select(func.count()).select_from(ExternalRecording).where(ExternalRecording.artist_key == "band")
        )
        == 3
    )
    # template kind "collection"
    manifest = templates.validate({"id": "io.example.mixtape", "kind": "collection", "name": "Mixtape", "version": "1.0.0",
                                   "content": {"format": "sonara-collection", "format_version": 1, "name": "Mixtape",
                                               "kind": "custom", "monitoring": "full"}})  # fmt: skip
    owner = _user(db, "admin")
    out = templates.apply(db, owner, manifest, name="From the registry")
    db.commit()
    made = db.get(Collection, uuid.UUID(out["collection_id"]))
    assert (
        made is not None
        and made.origin == "template"
        and made.state == "paused"
        and made.monitoring == "disabled"
    )
    from sonara.core.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        templates.validate({"id": "io.example.bad", "kind": "collection", "name": "Bad", "version": "1.0.0",
                            "content": {"format": "sonara-collection", "format_version": 1}})  # fmt: skip


# --- lifecycle and cleanup -----------------------------------------------------------------------------------------


def _download(db: Session, cid: uuid.UUID, key: str, **kw: Any) -> DownloadJob:
    job = DownloadJob(job_key=key, provider="youtube", source_kind="video", source_id=key, source_url=f"https://x/{key}",
                      origin={"kind": "collection", "collection_id": str(cid)}, **kw)  # fmt: skip
    db.add(job)
    db.flush()
    return job


def test_archive_and_delete_cancel_own_jobs_and_keep_everything_else(app: Any, people: dict[str, Any],
                                                                      db: Session) -> None:  # fmt: skip
    admin: ApiClient = people["admin"]
    owner = _user(db, "admin")
    track = _track(db, "Kept")
    playlist = Playlist(owner_id=owner.id, name="Keep me", position="a0")
    db.add(playlist)
    db.flush()
    db.add(PlaylistEntry(playlist_id=playlist.id, track_id=track.id, position="a0"))
    db.add(Favorite(user_id=owner.id, entity_type="track", entity_id=track.id))
    db.commit()
    cid = uuid.UUID(_create(admin, kind="recording_set", name="Temp")["id"])
    _req(db, cid, track=track)
    # creating it queued its first scan
    job = db.scalar(
        select(CollectionJob).where(CollectionJob.collection_id == cid, CollectionJob.kind == "scan")
    )
    assert job is not None and job.state == "queued"
    mine = _download(db, cid, "mine")
    wished = _download(db, cid, "wished")
    db.add(WishlistItem(user_id=owner.id, title="Wanted", download_job_id=wished.id))
    downloading = _download(db, cid, "busy", state="downloading")
    db.commit()
    assert admin.post(f"{BASE}/{cid}/archive").status_code == 200
    db.expire_all()
    assert db.get(CollectionJob, job.id).state == "cancelled"  # type: ignore[union-attr]
    assert db.get(DownloadJob, mine.id).state == "cancelled"  # type: ignore[union-attr]
    assert db.get(DownloadJob, wished.id).state == "queued"  # someone's wishlist waits for it  # type: ignore[union-attr]
    assert db.get(DownloadJob, downloading.id).state == "downloading"  # type: ignore[union-attr]
    admin.post(f"{BASE}/{cid}/restore")
    again = _download(db, cid, "again")
    db.commit()
    r = admin.delete(f"{BASE}/{cid}")
    assert r.status_code == 200 and r.json()["media_removed"] == 0
    db.expire_all()
    assert db.get(DownloadJob, again.id).state == "cancelled"  # type: ignore[union-attr]
    assert db.get(Track, track.id) is not None and db.get(Playlist, playlist.id) is not None
    assert db.scalar(select(func.count()).select_from(PlaylistEntry)) == 1
    assert db.scalar(select(func.count()).select_from(Favorite)) == 1
    assert db.scalar(select(func.count()).select_from(CollectionJob)) == 0


def test_cleanup_preview_protects_referenced_recordings(app: Any, people: dict[str, Any], db: Session,
                                                        music_dir: Path, dispatched: list[Any]) -> None:  # fmt: skip
    from sonara.services.collections import jobs

    admin: ApiClient = people["admin"]
    owner = _user(db, "admin")
    r = admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": False})
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None

    def owned(title: str) -> Track:
        track = _track(db, title)
        (music_dir / f"{title}.mp3").write_bytes(b"ID3" + title.encode() * 50)
        audio = AudioFile(track_id=track.id, library_root_id=root.id, relative_path=f"{title}.mp3", size_bytes=150,
                          mtime=datetime.now(UTC), codec="mp3", container="mp3")  # fmt: skip
        db.add(audio)
        db.flush()
        track.primary_audio_file_id = audio.id
        return track

    shared, listed, liked, free, also_free = (
        owned(n) for n in ("shared", "listed", "liked", "free", "alsofree")
    )
    no_file = _track(db, "nofile")
    playlist = Playlist(owner_id=owner.id, name="P", position="a0")
    db.add(playlist)
    db.flush()
    db.add(PlaylistEntry(playlist_id=playlist.id, track_id=listed.id, position="a0"))
    db.add(Favorite(user_id=owner.id, entity_type="track", entity_id=liked.id))
    db.commit()
    cid = uuid.UUID(_create(admin, kind="recording_set", name="Done with it")["id"])
    other = uuid.UUID(_create(admin, kind="recording_set", name="Still wanted")["id"])
    for n, t in enumerate((shared, listed, liked, free, also_free, no_file)):
        _req(db, cid, track=t, sort=n)
    _req(db, other, track=shared)
    db.commit()
    r = admin.post(f"{BASE}/{cid}/cleanup-preview")
    assert r.status_code == 202, r.text
    job_id = uuid.UUID(r.json()["job"]["id"])
    assert jobs.run(job_id) == "ready"
    preview = admin.get(f"/api/v1/collection-jobs/{job_id}").json()
    result = preview["result"]
    reasons = {i["title"]: i["reasons"] for i in result["items"]}
    assert reasons == {"shared": ["other_collections"], "listed": ["playlists"], "liked": ["favorites"], "free": [],
                       "alsofree": [], "nofile": ["no_files"]}  # fmt: skip
    assert result["removable"] == 2 and result["removable_bytes"] == 300 and preview["state"] == "ready"
    assert (music_dir / "free.mp3").exists()  # a preview removes nothing
    body = {"preview_job_id": str(job_id), "track_ids": [str(free.id)], "confirm": True}
    with _As(app, "lea") as lea:  # library managers can't remove media without library.manage
        lea_r = lea.post(f"{BASE}/{cid}/cleanup", json=body)
        assert lea_r.status_code in (403, 404)
    bad = admin.post(f"{BASE}/{cid}/cleanup", json={**body, "track_ids": [str(shared.id)]})
    assert bad.status_code == 422
    assert admin.post(f"{BASE}/{cid}/cleanup", json={**body, "confirm": False}).status_code == 422
    # something changed since the preview: it's checked again
    db.add(Favorite(user_id=owner.id, entity_type="track", entity_id=also_free.id))
    db.commit()
    r = admin.post(f"{BASE}/{cid}/cleanup", json={**body, "track_ids": [str(free.id), str(also_free.id)]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["moved"] == 1 and out["skipped"] == [{"track_id": str(also_free.id), "reasons": ["favorites"]}]
    assert not (music_dir / "free.mp3").exists() and (music_dir / "alsofree.mp3").exists()
    backup = db.scalar(select(DuplicateBackup).where(DuplicateBackup.title == "free"))
    assert backup is not None and backup.group_id is None and Path(backup.backup_path).is_file()
    assert any(name == "library.scan" for name, _ in dispatched)
    # the preview can't be used twice
    assert admin.post(f"{BASE}/{cid}/cleanup", json=body).status_code == 409
    # restorable: the file goes back into its library
    from sonara.services.library import duplicates

    duplicates.restore(db, owner, backup)
    db.commit()
    assert (music_dir / "free.mp3").exists()


# --- overview, pins, widgets and matrix ------------------------------------------------------------------------------


def test_overview_counts_widgets_and_pins(app: Any, people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    owner = _user(db, "admin")
    artist = _artist(db)
    complete_album, partial_album = _album(db, "Done", artist), _album(db, "Half", artist)
    version = _track(db, "Song (Nightcore)", artist=artist)
    unplayable = _track(db, "Offline", artist=artist)
    db.add_all([ReleaseEditionStats(album_id=complete_album.id, expected=10, owned=10, missing=0, provisional=False),
                ReleaseEditionStats(album_id=partial_album.id, expected=10, owned=6, missing=4, provisional=False),
                MissingOriginalRecord(track_id=version.id, status="missing"),
                FollowedArtist(user_id=owner.id, name="Band", name_key="band", artist_id=artist.id,
                               monitoring="full")])  # fmt: skip
    db.commit()
    cid = uuid.UUID(_create(admin, kind="recording_set", name="One")["id"])
    _create(admin, kind="custom", name="Two")
    _req(db, cid, track=unplayable, playable=False)
    _download(db, cid, "pending")
    collection = db.get(Collection, cid)
    assert collection is not None
    history.record(db, collection, "completed", verified=True)
    db.add(ReleaseGroup(title="New one", title_key="new one", artist_id=artist.id, artist_name="Band",
                        first_release_date="2099-01-01"))  # fmt: skip
    db.commit()
    r = admin.get(f"{BASE}/overview")
    assert r.status_code == 200, r.text
    body = r.json()
    counts = body["counts"]
    assert counts["collections"] == 2 and counts["monitored_artists"] == 1
    assert (
        counts["complete_albums"] == 1
        and counts["incomplete_albums"] == 1
        and counts["missing_originals"] == 1
    )
    assert counts["pending_acquisitions"] == 1 and counts["temporarily_unavailable"] == 1
    assert counts["missing_recordings"] is None or isinstance(counts["missing_recordings"], int)
    assert body["scopes"]["missing_originals"] == "library"
    assert [c["name"] for c in body["recently_completed"]] == ["One"]
    assert (
        body["recently_discovered"][0]["title"] == "New one"
        and body["recently_discovered"][0]["upcoming"] is True
    )
    assert body["widgets"]["widgets"][0] == "counters" and body["pinned"] is False
    # widgets are remembered per person
    r = admin.put("/api/v1/me/workspace/panels/collections_dashboard", json={"hidden": ["milestones"]})
    assert r.status_code == 200, r.text
    assert admin.get(f"{BASE}/overview").json()["widgets"]["hidden"] == ["milestones"]
    assert (
        admin.put("/api/v1/me/workspace/panels/collections_dashboard", json={"widgets": ["nope"]}).status_code
        == 422
    )
    # pins: the Collections page and one collection
    assert admin.put("/api/v1/me/library/items", params={"key": "page:collections"}).status_code == 204
    assert admin.put("/api/v1/me/library/pins", params={"key": "page:collections"}).status_code == 204
    assert admin.get(f"{BASE}/overview").json()["pinned"] is True
    assert admin.put("/api/v1/me/library/items", params={"key": f"collection:{cid}"}).status_code == 204
    assert admin.put("/api/v1/me/library/pins", params={"key": f"collection:{cid}"}).status_code == 204
    entries = {e["key"]: e for e in admin.get("/api/v1/me/library").json()["items"]}
    assert (
        entries[f"collection:{cid}"]["kind"] == "collection"
        and entries[f"collection:{cid}"]["pinned"] is True
    )
    with _As(app, "sam") as sam:
        assert sam.put("/api/v1/me/library/items", params={"key": f"collection:{cid}"}).status_code == 404
        assert sam.get(f"{BASE}/overview").json()["counts"]["collections"] == 0
    assert admin.delete("/api/v1/me/library/items", params={"key": f"collection:{cid}"}).status_code == 204
    # content restrictions: library-wide album numbers aren't shown (stored aggregates can't respect them)
    sam_user = _user(db, "sam")
    sam_user.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    with _As(app, "sam") as sam:
        counts = sam.get(f"{BASE}/overview").json()["counts"]
        assert counts["complete_albums"] is None and counts["restricted"] is True


def test_matrix_rows_cells_states_filters_and_pages(app: Any, people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    artist = _artist(db)
    group = ReleaseGroup(title="Album", title_key="album", primary_type="album", secondary_types=["live"])
    db.add(group)
    db.flush()
    edition = ReleaseEdition(
        release_group_id=group.id, title="Album", release_date="2001-05-01", catalog_state="complete"
    )
    single = ReleaseEdition(title="Single", release_date="1999", catalog_state="complete")
    db.add_all([edition, single])
    db.flush()
    t = [_track(db, f"T{n}", artist=artist) for n in range(6)]
    db.commit()
    cid = uuid.UUID(_create(admin, kind="recording_set", name="Matrix")["id"])
    queued = MissingRecording(identity_key="mbrec:" + str(uuid.uuid4()), title="Queued", status="queued")
    db.add(queued)
    db.flush()
    _req(db, cid, track=t[0], edition=edition, position=1)
    _req(db, cid, edition=edition, position=2, missing=queued, title="Queued")
    _req(db, cid, track=t[1], edition=edition, position=3, satisfaction="unverified")
    _req(db, cid, track=t[2], edition=edition, position=4, state="excluded")
    _req(db, cid, track=t[3], edition=edition, position=5, playable=False)
    _req(db, cid, track=t[4], edition=edition, position=6, satisfaction="owned_quality_fail")
    _req(db, cid, edition=edition, position=7, title="Missing")
    _req(db, cid, track=t[5], edition=single, position=1)
    _req(db, cid, title="Loose", release="Some tape")
    db.commit()
    r = admin.get(f"{BASE}/{cid}/matrix")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [row["title"] for row in body["rows"]] == ["Single", "Album", "Some tape"]
    assert body["columns"] == 7 and body["total_rows"] == 3
    album = body["rows"][1]
    # Phase 36: below the quality wanted is ``below_quality``; "Upgrade available" only with a real candidate
    assert [c["state"] for c in album["cells"]] == ["owned", "awaiting_acquisition", "review", "excluded",
                                                     "temporarily_unavailable", "below_quality", "missing"]  # fmt: skip
    assert all(c["state_label"] for c in album["cells"]) and album["release_types"] == ["album", "live"]
    assert album["eligible"] == 6 and album["owned"] == 3 and album["complete"] is False
    assert body["rows"][0]["complete"] is True
    assert set(body["states"]) >= {"owned", "missing", "awaiting_acquisition", "review", "excluded",
                                   "temporarily_unavailable", "below_quality", "upgrade_available"}  # fmt: skip
    assert [
        row["title"]
        for row in admin.get(f"{BASE}/{cid}/matrix", params={"status": "complete"}).json()["rows"]
    ] == ["Single"]
    assert [
        row["title"]
        for row in admin.get(f"{BASE}/{cid}/matrix", params={"release_type": "live"}).json()["rows"]
    ] == ["Album"]
    first = admin.get(f"{BASE}/{cid}/matrix", params={"limit": 1}).json()
    second = admin.get(f"{BASE}/{cid}/matrix", params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert first["rows"][0]["title"] == "Single" and second["rows"][0]["title"] == "Album"
    assert admin.get(f"{BASE}/{cid}/matrix", params={"status": "weird"}).status_code == 422


# --- missing videos ---------------------------------------------------------------------------------------------------


def test_missing_videos_listing_summary_and_limits(app: Any, people: dict[str, Any], db: Session,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.settings import get_group, put_group
    from sonara.services.videos import service as videos

    admin: ApiClient = people["admin"]
    artist = _artist(db)
    with_copy, without_copy, suggested, _nothing = (_track(db, n, artist=artist) for n in ("a copy", "b no copy",
                                                                                           "c suggested", "d nothing"))  # fmt: skip
    vids = []
    for n, (track, status) in enumerate(
        ((with_copy, "confirmed"), (without_copy, "confirmed"), (suggested, "suggested"))
    ):
        video = MusicVideo(title=track.title, kind="official", source_kind="youtube", source_ref=f"vid{n}")
        db.add(video)
        db.flush()
        db.add(TrackVideoLink(track_id=track.id, video_id=video.id, status=status))
        vids.append(video)
    db.add(
        VideoFile(
            relative_path="vid0.mp4",
            size_bytes=1000,
            mtime=datetime.now(UTC),
            source_key="youtube:video:vid0",
        )
    )
    db.commit()
    missing = admin.get(f"{BASE}/videos").json()["items"]
    assert [i["title"] for i in missing] == ["c suggested", "d nothing"]
    assert [i["state"] for i in missing] == ["suggested", "missing"]
    assert [
        i["title"] for i in admin.get(f"{BASE}/videos", params={"state": "suggested"}).json()["items"]
    ] == ["c suggested"]
    no_copy = admin.get(f"{BASE}/videos", params={"state": "no_copy"}).json()["items"]
    assert [i["title"] for i in no_copy] == ["b no copy"] and no_copy[0]["confirmed"][0][
        "local_copy"
    ] is False
    assert admin.get(f"{BASE}/videos", params={"kind": "lyric"}).json()["items"][0]["title"] == "a copy"
    assert admin.get(f"{BASE}/videos", params={"kind": "nope"}).status_code == 422
    summary = admin.get(f"{BASE}/videos/summary").json()
    assert summary["counts"] == {
        "recordings": 4,
        "with_video": 2,
        "missing": 2,
        "suggested": 1,
        "no_local_copy": 1,
    }
    assert summary["percent"] == 50.0 and summary["limits"]["downloaded_bytes"] == 1000
    # keeping a local copy goes through the video system, within the limits
    calls: list[uuid.UUID] = []

    class _Result:
        def __init__(self) -> None:
            self.job = type("J", (), {"id": uuid.uuid4(), "state": "queued"})()
            self.created = True

    monkeypatch.setattr(
        videos, "request_download", lambda db, user, video: (calls.append(video.id), _Result())[1]
    )
    with _As(app, "sam") as sam:
        assert sam.post(f"{BASE}/videos/{vids[1].id}/download").status_code == 403  # no acquisition.request
    assert admin.post(f"{BASE}/videos/{vids[2].id}/download").status_code == 409  # only confirmed videos
    r = admin.post(f"{BASE}/videos/{vids[1].id}/download")
    assert r.status_code == 202, r.text and calls == [vids[1].id]
    owner = _user(db, "admin")
    cfg = get_group(
        db,
        "collections",
        __import__("sonara.services.settings", fromlist=["CollectionSettings"]).CollectionSettings,
    )
    put_group(db, "collections", {**cfg.model_dump(mode="json"), "max_video_storage_gb": 1}, actor=owner)
    db.add(
        VideoFile(
            relative_path="big.mp4",
            size_bytes=2 * 1024**3,
            mtime=datetime.now(UTC),
            source_key="youtube:video:big",
        )
    )
    db.commit()
    r = admin.post(f"{BASE}/videos/{vids[1].id}/download")
    assert (
        r.status_code == 409 and r.json()["error"]["details"]["limit"] == "collections.max_video_storage_gb"
    )


# --- Rewind ---------------------------------------------------------------------------------------------------------


def test_rewind_collection_insights_are_separate_and_hideable(
    app: Any, people: dict[str, Any], db: Session
) -> None:
    from sonara.services.rewind import report

    admin: ApiClient = people["admin"]
    owner = _user(db, "admin")
    artist = _artist(db, "Collected")
    tracks = [_track(db, f"C{n}", artist=artist) for n in range(4)]
    now = datetime.now(UTC)
    for n in range(6):
        db.add(ListeningEvent(user_id=owner.id, track_id=tracks[0].id, client_event_id=f"e{n}",
                              started_at=now - timedelta(hours=n + 1), played_ms=200_000, counted=True))  # fmt: skip
    db.commit()
    album = _album(db, "Album", artist)
    db.commit()
    cid = uuid.UUID(
        _create(admin, kind="release", name="Album", definition={"album_id": str(album.id)})["id"]
    )
    collection = db.get(Collection, cid)
    assert collection is not None
    collection.eligible_count = 4
    for t in tracks:
        _req(db, cid, track=t)
    history.record(db, collection, "completed", verified=True)
    history.record(db, collection, "duplicate_avoided")
    db.add(
        Favorite(
            user_id=owner.id,
            entity_type="track",
            entity_id=tracks[1].id,
            created_at=now + timedelta(minutes=5),
        )
    )
    db.commit()
    year = str(now.year)
    data = admin.get(f"/api/v1/rewind/{year}").json()
    insights = {c["type"]: c for c in data["collection_insights"]}
    assert insights["collection_albums_completed"]["count"] == 1
    assert insights["collection_top_artist"]["artist"]["name"] == "Collected"
    assert insights["collection_duplicates_avoided"]["count"] == 1
    assert insights["collection_new_favorites"]["count"] == 1
    assert not any(c["type"].startswith("collection_") for c in data["cards"])  # apart from listening cards
    assert "collections" not in data  # Rewind's playlists keep that word
    prefs = admin.get("/api/v1/me/preferences").json()
    hide = {
        **prefs,
        "preferences": {**prefs["preferences"], "rewind": {"hidden_cards": ["collection_top_artist"]}},
    }
    assert admin.put("/api/v1/me/preferences", json=hide).status_code == 200
    hidden = admin.get(f"/api/v1/rewind/{year}").json()
    assert "collection_top_artist" not in {c["type"] for c in hidden["collection_insights"]}
    assert hidden["hidden_cards"] == ["collection_top_artist"]
    # someone who never used Collections gets none
    with _As(app, "sam"):
        sam_user = _user(db, "sam")
        p = report.parse(db, sam_user, year, report.user_zone(db, sam_user))[1]
        from sonara.services.collections import insights

        assert insights.collection_cards(db, sam_user, p) == []


# --- smart playlists --------------------------------------------------------------------------------------------------


def test_smart_playlist_templates_and_artist_liked(app: Any, people: dict[str, Any], db: Session,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.discovery import rules, smart

    names = {t["name"] for t in smart.templates(db) if t.get("collections")}
    assert {"Original Recordings", "Alternative Versions Collection", "Favorite Artists' Discographies",
            "Newly Released Music"} <= names  # fmt: skip
    # templates over the collection rule fields are offered because those fields exist; offline copies live on
    # devices, so there's no "Available Offline Collection"
    assert "Available Offline Collection" not in names
    fields = {"album_complete", "album_completion", "album_type", "cloud_replica", "collection"}
    assert fields <= set(rules.FIELDS)
    templates = {t["name"]: t for t in smart.templates(db) if t.get("collections")}
    assert {"Recently Completed Albums", "Almost Complete Albums", "Recently Acquired Missing Songs",
            "Complete Soundtracks", "Available Cloud Collection"} <= set(templates)  # fmt: skip
    almost = templates["Almost Complete Albums"]["rules"]["rules"][0]
    assert almost["value"] == 75 and almost["value2"] == 99
    # "Artist you liked"
    owner = _user(db, "admin")
    liked, other = _artist(db, "Liked"), _artist(db, "Other")
    mine, theirs = _track(db, "Mine", artist=liked), _track(db, "Theirs", artist=other)
    db.add(Favorite(user_id=owner.id, entity_type="artist", entity_id=liked.id))
    db.commit()
    tree = rules.validate(
        {"match": "all", "rules": [{"field": "artist_liked", "op": "eq", "value": True}]}, db
    )
    found = set(db.scalars(select(Track.id).where(rules.compile_rules(db, tree, owner.id))))
    assert mine.id in found and theirs.id not in found
    assert rules.personal(tree)
