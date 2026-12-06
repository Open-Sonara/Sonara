"""Sonara Migration (Phase 38), the review queue end to end: every kind offers only actions that work and each one
reaches the service that owns the decision (metadata choices as locked edits, smart playlist rules, playlists chosen
to merge into, plays merged, favorites and follows chosen among same-named artists), decisions stick across later
runs and are never asked about twice, people mapped from someone else's source decide only for themselves, and bulk
actions are safe for every kind they touch."""

from __future__ import annotations

import io
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artist,
    Favorite,
    FollowedArtist,
    ListeningEvent,
    ListeningEventSource,
    MigrationJob,
    MigrationReviewItem,
    Playlist,
    PlaylistEntry,
    SmartPlaylist,
    Track,
    TrackArtist,
    User,
)
from sonara.services import playlists as playlist_service
from sonara.services.metadata import history as metadata_history
from sonara.services.migrate import engine, mappings, plans, reviews, sources, uploads
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CategoryEstimate,
    Page,
    Scope,
    Support,
)
from sonara.services.migrate.identity import Resolution
from sonara.services.migrate.playlists import SMART_LABEL
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
WHEN = datetime(2022, 3, 1, 20, 0, tzinfo=UTC)
FAVORITE_ONLY = {"match": "all", "rules": [{"field": "favorite", "op": "eq", "value": True}]}


# --- helpers --------------------------------------------------------------------------------------------------------


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str = "user") -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def _artist(db: Session, name: str, **extra: Any) -> Artist:
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower(), **extra)
    db.add(artist)
    db.flush()
    return artist


def _track(db: Session, title: str, artist: str = "Artist A") -> Track:
    performer = db.scalar(select(Artist).where(Artist.name_normalized == artist.lower())) or _artist(
        db, artist
    )
    track = Track(title=title, title_normalized=title.lower(), search_text=title.lower())
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=performer.id, role="primary", position=0))
    db.flush()
    return track


def _files_source(db: Session, user: User, files: list[tuple[str, bytes]]) -> uuid.UUID:
    ids = [uploads.receive(db, user, name, io.BytesIO(content)).id for name, content in files]
    return sources.create(db, user, adapter="files", upload_ids=ids).id


def _job(db: Session, user: User, source_id: uuid.UUID, categories: dict[str, Any]) -> MigrationJob:
    return engine.create_job(db, plans.create(db, user, source_id=source_id, categories=categories), user)


def _run(db: Session, job: MigrationJob, user: User, *, confirm: bool = False) -> MigrationJob:
    db.commit()
    assert engine.run(job.id, worker_id="w1") == "ready"
    db.expire_all()
    ready = db.get(MigrationJob, job.id)
    assert ready is not None
    engine.approve(
        db, ready, user, preview_fingerprint=ready.preview_fingerprint, confirm_destructive=confirm
    )
    db.commit()
    engine.run(job.id, worker_id="w1")
    db.expire_all()
    done = db.get(MigrationJob, job.id)
    assert done is not None
    return done


def _open(db: Session, kind: str | None = None) -> list[MigrationReviewItem]:
    query = select(MigrationReviewItem).where(MigrationReviewItem.state.in_(("open", "deferred")))
    if kind is not None:
        query = query.where(MigrationReviewItem.kind == kind)
    return list(db.scalars(query.order_by(MigrationReviewItem.created_at)))


def _resolve(api: ApiClient, item_id: Any, action: str, data: dict[str, Any] | None = None) -> Any:
    return api.post(f"{API}/migration/reviews/{item_id}/resolve", json={"action": action, "data": data or {}})


def _titles(db: Session, playlist_id: uuid.UUID) -> list[str | None]:
    rows = db.execute(select(PlaylistEntry.track_id, PlaylistEntry.title_snapshot).where(
        PlaylistEntry.playlist_id == playlist_id).order_by(PlaylistEntry.position)).all()  # fmt: skip
    titles = {t.id: t.title for t in db.scalars(select(Track))}
    return [titles.get(track_id) if track_id else snapshot for track_id, snapshot in rows]


def _playlist(db: Session, owner: User, name: str, tracks: list[Track]) -> Playlist:
    playlist = playlist_service.create_playlist(db, owner, name=name)
    playlist_service.bulk_add_entries(db, playlist, [playlist_service.BulkEntry(track_id=t.id) for t in tracks],
                                      added_by_id=owner.id)  # fmt: skip
    playlist_service._recount(db, playlist)
    return playlist


def _event(db: Session, user: User, track: Track, at: datetime, *, source_id: uuid.UUID | None = None,
           key: str | None = None) -> ListeningEvent:  # fmt: skip
    event = ListeningEvent(user_id=user.id, track_id=track.id, client_event_id=f"t-{uuid.uuid4().hex[:24]}",
                           started_at=at, played_ms=180_000, duration_ms=180_000,
                           origin="migration" if source_id else None, migration_source_id=source_id)  # fmt: skip
    db.add(event)
    db.flush()
    if source_id is not None and key is not None:
        db.add(ListeningEventSource(event_id=event.id, source_id=source_id, source_event_id=key))
        db.flush()
    return event


@pytest.fixture(autouse=True)
def _temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sonara.services.migrate.cleanup.temp_dir", lambda: tmp_path / "migration-tmp")


@pytest.fixture
def match(monkeypatch: pytest.MonkeyPatch) -> dict[str, uuid.UUID]:
    """Recording matching by exact title (what these tests decide is the review, not the matching)."""
    table: dict[str, uuid.UUID] = {}

    def resolve(db: Session, source: Any, records: Any, **_: Any) -> list[Resolution]:
        out = []
        for record in records:
            found = table.get((record.title or "").lower())
            out.append(Resolution(source_key=record.source_id, state="exact" if found else "unmatched",
                                  track_id=found, method="metadata" if found else None))  # fmt: skip
        return out

    monkeypatch.setattr("sonara.services.migrate.identity.resolve", resolve)
    return table


class _Records(BaseAdapter):
    """A built source whose records the test hands in."""

    id: ClassVar[str] = "review_records"
    name: ClassVar[str] = "Review test records"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    categories: ClassVar[dict[str, Support]] = {
        c: Support("full") for c in ("playlists", "smart_playlists", "favorites", "follows")
    }
    RECORDS: ClassVar[dict[str, list[Any]]] = {}

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        return CategoryEstimate(category=category, records=len(self.RECORDS.get(category, [])))

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        yield Page(records=list(self.RECORDS.get(category, [])), cursor=None)


@pytest.fixture
def records() -> Iterator[dict[str, list[Any]]]:
    registry.register(_Records())
    _Records.RECORDS = {}
    try:
        yield _Records.RECORDS
    finally:
        registry.unregister("review_records")
        _Records.RECORDS = {}


# --- every kind, every action -----------------------------------------------------------------------------------

# decided through the plan's user mapping, which needs a server source with accounts: test_migrate_center covers it
# (test_accounts_made_at_approval_are_claimed_through_their_invitation)
COVERED_ELSEWHERE = {("user_mapping_conflict", "correct_mapping")}


def test_every_kind_and_every_action_it_offers_is_decided(client: TestClient, db: Session) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    source_id = _files_source(db, admin, [("mix.m3u", b"#EXTM3U\n#EXTINF:1,A - B\n/m/b.flac\n")])
    job = _job(db, admin, source_id, {"playlists": {"enabled": True}})
    known = _track(db, "Known Song")
    nova = _artist(db, "Nova")
    album = Album(title="Known Album", title_normalized="known album", album_artist_id=nova.id)
    db.add(album)
    mine = _playlist(db, admin, "Mine", [known])
    db.flush()

    def case(kind: str, action: str) -> tuple[dict[str, Any], str | None, dict[str, Any]]:
        """A realistic item of the kind (what its writer puts in it) and what a person sends with the action."""
        if kind in ("unmatched_recording", "incorrect_version"):
            data = {"choose": {"track_id": str(known.id)}, "search": {"query": "Known Song"},
                    "correct_mapping": {"dest_type": "track", "dest_id": str(known.id)}}.get(action, {})  # fmt: skip
            return ({"title": "Known Song", "artists": ["Artist A"], "entity_type": "track",
                     "candidates": [{"dest_type": "track", "dest_id": str(known.id), "title": "Known Song"}]},
                    "playlists", data)  # fmt: skip
        if kind == "duplicate_candidate":
            return {"title": "Known Song", "entity_type": "track"}, "library", {}
        if kind == "ambiguous_artist":
            pick = {"dest_type": "artist", "dest_id": str(nova.id)}
            return ({"name": "Nova", "entity_type": "artist", "artist_ids": [str(nova.id)],
                     "candidates": [{**pick, "title": "Nova"}]}, "library",
                    pick if action in ("choose", "correct_mapping") else {})  # fmt: skip
        if kind == "conflicting_edition":
            pick = {"dest_type": "album", "dest_id": str(album.id)}
            return ({"album": "Known Album", "entity_type": "album", "candidates": [{**pick, "title": "Known Album"}]},
                    "library", pick if action in ("choose", "correct_mapping") else {})  # fmt: skip
        if kind == "metadata_conflict":
            track = _track(db, f"Old title {action}")
            return ({"track_id": str(track.id), "title": track.title,
                     "fields": {"title": {"source": f"New title {action}", "current": track.title}}},
                    "library", {"fields": {"title": "current"}} if action == "choose" else {})  # fmt: skip
        if kind == "unsupported_smart_rule":
            return ({"name": "Live", "can_create_without": True, "can_snapshot": True, "untranslated": ["comment"]},
                    "smart_playlists", {"rules": FAVORITE_ONLY} if action == "choose" else {})  # fmt: skip
        if kind == "user_mapping_conflict":
            return {"name": "erin", "entity_type": "user"}, "users", {}
        if kind in ("unresolved_path", "unavailable_file"):
            return {"file": "b/song.flac", "reason": "unmapped_folder"}, "library", {}
        if kind == "ambiguous_listen":
            imported = _event(db, admin, known, WHEN, source_id=source_id, key=f"ev-{action}")
            native = _event(db, admin, known, WHEN + timedelta(seconds=20))
            return ({"event_id": str(imported.id), "started_at": WHEN.isoformat(), "source_user_id": "",
                     "candidates": [{"event_id": str(native.id), "started_at": native.started_at.isoformat(),
                                     "played_ms": 180_000, "native": True}]},
                    "history", {"event_id": str(native.id)} if action == "choose" else {})  # fmt: skip
        if kind == "unsupported_quality_rule":
            return {"profile": "Lossless", "rule": "VBR", "reason": "not expressible"}, "quality_profiles", {}
        if kind == "unsupported_monitoring_rule":
            return {"name": "Band", "kind": "release", "message": "Not in the catalog yet."}, "monitoring", {}
        if kind == "over_limit":
            return (
                {"name": "Band", "limit": "watch.max_followed_artists_per_user", "maximum": 2},
                "follows",
                {},
            )
        if kind == "playlist_conflict":
            return ({"name": "Mine", "existing_playlist_id": str(mine.id), "existing_name": "Mine"}, "playlists",
                    {"playlist_id": str(mine.id), "mode": "merge"} if action == "choose" else {})  # fmt: skip
        assert kind == "rollback_conflict"
        return {"table": "playlists", "target_id": str(uuid.uuid4()), "op": "created"}, "playlists", {}

    walked: set[tuple[str, str]] = set()
    for kind, actions in reviews.KIND_ACTIONS.items():
        for action in actions:
            if (kind, action) in COVERED_ELSEWHERE:
                continue
            payload, category, data = case(kind, action)
            item_id = reviews.add(db, job=job, source_id=source_id, owner_id=admin.id, kind=kind,
                                  source_key=f"{kind}:{action}", category=category, payload=payload,
                                  actions=list(actions))  # fmt: skip
            db.commit()
            r = _resolve(admin_api, item_id, action, data)
            assert r.status_code == 200, (kind, action, r.text)
            expected = {"search": "open", "defer": "deferred", "dismiss": "dismissed"}.get(action, "resolved")
            assert r.json()["state"] == expected, (kind, action)
            walked.add((kind, action))
    every = {(k, a) for k, actions in reviews.KIND_ACTIONS.items() for a in actions}
    assert walked | COVERED_ELSEWHERE == every


def test_writers_offer_only_actions_their_kind_takes(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    source_id = _files_source(db, admin, [("mix.m3u", b"#EXTM3U\n")])

    def add(kind: str, actions: list[str]) -> Any:
        return reviews.add(db, job=None, source_id=source_id, owner_id=admin.id, kind=kind, source_key="k",
                           category="playlists", actions=actions)  # fmt: skip

    with pytest.raises(ValueError, match="can't be decided"):
        add("over_limit", ["confirm", "skip"])  # nothing to confirm: it was answered 422
    with pytest.raises(ValueError, match="can't be decided"):
        add("metadata_conflict", ["correct_mapping"])
    with pytest.raises(ValueError, match="search is offered only with choose"):
        add("unmatched_recording", ["search", "skip"])
    assert add("over_limit", ["retry", "skip", "defer"]) is not None


# --- what each decision does --------------------------------------------------------------------------------------


def test_metadata_choices_are_locked_edits_and_leave_the_recording_mapping_alone(
    client: TestClient, app: Any, db: Session
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    admin = _user(db)
    source_id = _files_source(db, admin, [("mix.m3u", b"#EXTM3U\n")])
    track = _track(db, "Wrong Title")
    track.release_year = 1999
    matched = mappings.upsert(db, source_id, "track", "t-1", dest_type="track", dest_id=track.id, state="exact",
                              method="metadata")  # fmt: skip
    fields = {
        "title": {"source": "Right Title", "current": "Wrong Title"},
        "year": {"source": 2001, "current": 1999},
    }
    item = reviews.add(db, job=None, source_id=source_id, owner_id=admin.id, kind="metadata_conflict",
                       source_key="metadata:t-1", category="library", mapping_id=matched.id,
                       payload={"track_id": str(track.id), "title": track.title, "fields": fields},
                       actions=["choose", "confirm", "skip", "defer"])  # fmt: skip
    db.commit()

    # every field needs a choice, each one of the item's fields
    partial = _resolve(admin_api, item, "choose", {"fields": {"title": "source"}})
    assert partial.status_code == 422 and "year" in partial.text
    assert (
        _resolve(admin_api, item, "choose", {"fields": {"title": "source", "genre": "source"}}).status_code
        == 422
    )
    assert (
        _resolve(admin_api, item, "choose", {"fields": {"title": "mine", "year": "current"}}).status_code
        == 422
    )

    r = _resolve(admin_api, item, "choose", {"fields": {"title": "source", "year": "current"}})
    assert r.status_code == 200, r.text
    db.expire_all()
    decided = db.get(MigrationReviewItem, item)
    assert decided is not None and decided.resolution_data == {
        "fields": {"title": "source", "year": "current"}
    }
    fresh = db.get(Track, track.id)
    assert fresh is not None and fresh.title == "Right Title" and fresh.release_year == 1999
    assert {"title", "year"} <= set(
        metadata_history.locked_fields(db, "track", track.id)
    )  # later runs leave both
    kept = mappings.get(db, source_id, "track", "t-1")
    assert kept is not None and kept.decision is None and kept.dest_id == track.id  # the match is untouched

    # skip keeps Sonara's values, as the person's choice; never the recording's mapping
    other = _track(db, "Keep Me")
    skipped = reviews.add(db, job=None, source_id=source_id, owner_id=admin.id, kind="metadata_conflict",
                          source_key="metadata:t-2", category="library",
                          payload={"track_id": str(other.id), "title": "Keep Me",
                                   "fields": {"title": {"source": "Other", "current": "Keep Me"}}},
                          actions=["choose", "confirm", "skip", "defer"])  # fmt: skip
    db.commit()
    assert _resolve(admin_api, skipped, "skip").status_code == 200
    db.expire_all()
    assert db.get(Track, other.id).title == "Keep Me"  # type: ignore[union-attr]
    assert "title" in metadata_history.locked_fields(db, "track", other.id)
    assert mappings.get(db, source_id, "track", "t-2") is None

    # choosing metadata values is a metadata edit: someone who can't edit metadata can't decide it
    _person(admin_api, "editorless")
    person = _user(db, "editorless")
    theirs = reviews.add(db, job=None, source_id=source_id, owner_id=person.id, kind="metadata_conflict",
                         source_key="metadata:t-3", category="favorites",
                         payload={"track_id": str(other.id), "fields": {"title": {"source": "X", "current": "Y"}}},
                         actions=["confirm", "defer"])  # fmt: skip
    db.commit()
    assert _resolve(_as(app, "editorless"), theirs, "confirm").status_code == 403


def test_smart_playlist_decisions_apply_on_the_next_run(
    client: TestClient, db: Session, records: dict[str, list[Any]]
) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    partial = {"all": [{"is": {"loved": True}}, {"contains": {"comment": "live"}}]}
    slots = [
        rec.PlaylistItem(track=rec.TrackRecord(source_id="t1", title="Live One", artists=["A"]), position=0)
    ]
    records["smart_playlists"] = [
        rec.SmartPlaylistRecord(source_id="s-rules", name="Rules", format="nsp", rules={"name": "Rules", **partial}),
        rec.SmartPlaylistRecord(source_id="s-without", name="Without", format="nsp",
                                rules={"name": "Without", **partial}),
        rec.SmartPlaylistRecord(source_id="s-snap", name="Snap", format="nsp", rules={"name": "Snap", **partial},
                                items=slots),
    ]  # fmt: skip
    source = sources.create(db, admin, adapter="review_records")
    categories = {"smart_playlists": {"enabled": True}}
    job = _run(db, _job(db, admin, source.id, categories), admin)
    asked = {i.source_key: i for i in _open(db, "unsupported_smart_rule")}
    assert set(asked) == {"s-rules", "s-without", "s-snap"} and job.counters["review"] == 3
    # each choice only where it can work: a snapshot needs the source to list the tracks
    assert "keep_separate" not in asked["s-rules"].actions and "keep_separate" in asked["s-snap"].actions
    # the rules that translate, as the starting point for replacement rules
    assert asked["s-rules"].payload["translated_rules"]["rules"] == FAVORITE_ONLY

    bad = _resolve(admin_api, asked["s-rules"].id, "choose",
                   {"rules": {"match": "all", "rules": [{"field": "nonsense", "op": "eq", "value": 1}]}})  # fmt: skip
    assert bad.status_code == 422  # the editor's validator
    rules = {"match": "any", "rules": [{"field": "favorite", "op": "eq", "value": True},
                                       {"field": "play_count", "op": "gt", "value": 3}]}  # fmt: skip
    chose = _resolve(
        admin_api, asked["s-rules"].id, "choose", {"rules": rules, "sort": "play_count", "limit_tracks": 25}
    )
    assert chose.status_code == 200, chose.text
    assert _resolve(admin_api, asked["s-without"].id, "confirm").status_code == 200
    assert _resolve(admin_api, asked["s-snap"].id, "keep_separate").status_code == 200

    again = _run(db, _job(db, admin, source.id, categories), admin)
    assert not _open(db, "unsupported_smart_rule"), again.report  # never asked twice
    assert [i.kind for i in _open(db)] == ["unmatched_recording"]  # only the snapshot's track nobody has
    made = {p.name: p for p in db.scalars(select(Playlist).where(Playlist.owner_id == admin.id))}
    replaced = db.get(SmartPlaylist, made["Rules"].id)
    assert replaced is not None and replaced.rules["match"] == "any" and len(replaced.rules["rules"]) == 2
    assert (replaced.sort, replaced.limit_tracks) == ("play_count", 25)
    without = db.get(SmartPlaylist, made["Without"].id)
    assert made["Without"].kind == "smart" and without is not None and without.rules == FAVORITE_ONLY
    assert made["Snap"].kind != "smart" and SMART_LABEL in (made["Snap"].description or "")

    # a later "keep separate" on a same-named playlist (the same mapping) doesn't undo the rule decision
    mapping = mappings.get(db, source.id, "smart_playlist", "s-without")
    assert mapping is not None
    mappings.decide(db, mapping, "separate", by=admin, note="name conflict")
    db.commit()
    third = _run(db, _job(db, admin, source.id, categories), admin)
    assert not _open(db, "unsupported_smart_rule"), third.report


def test_playlist_conflicts_merge_append_or_replace_a_chosen_playlist_on_the_next_run(
    client: TestClient, app: Any, db: Session, match: dict[str, uuid.UUID]
) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    tracks = {t: _track(db, t) for t in ("First", "Second", "Third", "Old")}
    for title, track in tracks.items():
        match[title.lower()] = track.id
    targets = {mode: _playlist(db, admin, f"Mine {mode}", [tracks["Third"], tracks["First"]])
               for mode in ("merge", "append")}  # fmt: skip
    targets["replace"] = _playlist(db, admin, "Mine replace", [tracks["Old"]])
    sources_by_mode: dict[str, uuid.UUID] = {}
    items: dict[str, MigrationReviewItem] = {}
    for mode in ("merge", "append", "replace"):
        _playlist(db, admin, f"Mix {mode}", [])  # the same-named one the conflict is about
        body = f"#EXTM3U\n#PLAYLIST:Mix {mode}\n#EXTINF:1,A - First\n/m/1.flac\n#EXTINF:1,A - Second\n/m/2.flac\n"
        source_id = _files_source(db, admin, [(f"{mode}.m3u", body.encode())])
        sources_by_mode[mode] = source_id
        job = _run(db, _job(db, admin, source_id, {"playlists": {"enabled": True, "conflict": "ask"}}), admin)
        asked = [i for i in _open(db, "playlist_conflict") if i.source_id == source_id]
        assert len(asked) == 1, (mode, job.state, job.waiting_for, job.counters, job.report)
        items[mode] = asked[0]

    # only the person's own manual playlists, and replacing is an administrator's confirmed choice
    _person(admin_api, "listener")
    theirs = _playlist(db, _user(db, "listener"), "Not yours", [])
    db.commit()
    assert (
        _resolve(admin_api, items["merge"].id, "choose", {"playlist_id": str(theirs.id)}).status_code == 422
    )
    assert _resolve(admin_api, items["merge"].id, "choose", {"playlist_id": str(targets["merge"].id),
                                                             "mode": "overwrite"}).status_code == 422  # fmt: skip
    unconfirmed = _resolve(admin_api, items["replace"].id, "choose",
                           {"playlist_id": str(targets["replace"].id), "mode": "replace"})  # fmt: skip
    assert unconfirmed.status_code == 422 and "confirm_destructive" in unconfirmed.text
    for mode in ("merge", "append"):
        r = _resolve(
            admin_api, items[mode].id, "choose", {"playlist_id": str(targets[mode].id), "mode": mode}
        )
        assert r.status_code == 200, r.text
    r = _resolve(admin_api, items["replace"].id, "choose", {"playlist_id": str(targets["replace"].id),
                                                            "mode": "replace", "confirm_destructive": True})  # fmt: skip
    assert r.status_code == 200, r.text

    for mode, source_id in sources_by_mode.items():
        job = _run(db, _job(db, admin, source_id, {"playlists": {"enabled": True, "conflict": "ask"}}), admin)
        assert job.counters["review"] == 0, (mode, job.report)
    assert _titles(db, targets["merge"].id) == ["Third", "First", "Second"]  # only what it lacked
    assert _titles(db, targets["append"].id) == ["Third", "First", "First", "Second"]
    assert _titles(db, targets["replace"].id) == ["First", "Second"]  # journaled for rollback
    assert not _open(db, "playlist_conflict")
    # a replacement happens once: the next run keeps the chosen playlist up to date without replacing it again
    playlist_service.bulk_add_entries(db, db.get(Playlist, targets["replace"].id), [  # type: ignore[arg-type]
        playlist_service.BulkEntry(track_id=tracks["Old"].id)], added_by_id=admin.id)  # fmt: skip
    db.commit()
    _run(
        db,
        _job(db, admin, sources_by_mode["replace"], {"playlists": {"enabled": True, "conflict": "ask"}}),
        admin,
    )
    assert _titles(db, targets["replace"].id) == ["First", "Second", "Old"]


def test_a_person_who_cannot_replace_chooses_merge_or_append(
    client: TestClient, app: Any, db: Session
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    listener, me = _as(app, "listener"), _user(db, "listener")
    source_id = _files_source(db, me, [("mix.m3u", b"#EXTM3U\n")])
    mine = _playlist(db, me, "Mine", [])
    item = reviews.add(db, job=None, source_id=source_id, owner_id=me.id, kind="playlist_conflict",
                       source_key="mix", category="playlists", payload={"name": "Mix"},
                       actions=["keep_separate", "choose", "skip", "defer"])  # fmt: skip
    db.commit()
    refused = _resolve(listener, item, "choose", {"playlist_id": str(mine.id), "mode": "replace",
                                                  "confirm_destructive": True})  # fmt: skip
    assert refused.status_code == 403
    assert (
        _resolve(listener, item, "choose", {"playlist_id": str(mine.id), "mode": "append"}).status_code == 200
    )


def test_an_ambiguous_play_merges_into_the_chosen_one_and_stays_merged(
    client: TestClient, db: Session
) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    source_id = _files_source(db, admin, [("mix.m3u", b"#EXTM3U\n")])
    track = _track(db, "Played")
    imported = _event(db, admin, track, WHEN, source_id=source_id, key="ev-1")
    first = _event(db, admin, track, WHEN + timedelta(seconds=15))
    second = _event(db, admin, track, WHEN - timedelta(seconds=15))
    stranger = _track(db, "Elsewhere")
    payload = {"event_id": str(imported.id), "started_at": WHEN.isoformat(), "source_user_id": "",
               "candidates": [{"event_id": str(first.id)}, {"event_id": str(second.id)}]}  # fmt: skip
    item = reviews.add(db, job=None, source_id=source_id, owner_id=admin.id, kind="ambiguous_listen",
                       source_key="ev-1", category="history", payload=payload,
                       actions=["keep_separate", "choose", "dismiss"])  # fmt: skip
    db.commit()
    outsider = _event(db, admin, stranger, WHEN)
    db.commit()
    assert (
        _resolve(admin_api, item, "choose", {"event_id": str(outsider.id)}).status_code == 422
    )  # not listed
    imported_id, second_id = imported.id, second.id
    r = _resolve(admin_api, item, "choose", {"event_id": str(second_id)})
    assert r.status_code == 200, r.text
    db.expire_all()
    left = set(db.scalars(select(ListeningEvent.id).where(ListeningEvent.id.in_([imported_id, second_id]))))
    assert left == {second_id}  # the imported duplicate is gone, the chosen play stays
    provenance = db.scalar(select(ListeningEventSource).where(ListeningEventSource.source_event_id == "ev-1"))
    assert (
        provenance is not None and provenance.event_id == second_id
    )  # a later run sees the play as imported
    decided = mappings.get(db, source_id, "listen", "ev-1")
    assert decided is not None and decided.decision == "confirmed" and decided.dest_id == second_id
    # never asked again for the same play
    assert reviews.add(db, job=None, source_id=source_id, owner_id=admin.id, kind="ambiguous_listen",
                       source_key="ev-1", category="history", payload=payload,
                       actions=["keep_separate", "choose", "dismiss"]) is None  # fmt: skip


def test_favorite_and_follow_choices_among_same_named_artists_hold_on_the_next_run(
    client: TestClient, db: Session, records: dict[str, list[Any]]
) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    nova_a = _artist(db, "Nova", musicbrainz_id=uuid.uuid4())
    nova_b = _artist(db, "Nova")
    _track(db, "Nova song", "Nova")  # credits the first Nova
    # two different artists called Echo (MusicBrainz tells them apart), neither followed yet
    followed_a = FollowedArtist(user_id=admin.id, name="Echo", name_key="echo", followed=False,
                                musicbrainz_artist_id=uuid.uuid4())  # fmt: skip
    followed_b = FollowedArtist(user_id=admin.id, name="Echo", name_key="echo", followed=False,
                                musicbrainz_artist_id=uuid.uuid4())  # fmt: skip
    db.add_all([followed_a, followed_b])
    records["favorites"] = [
        rec.FavoriteRecord(source_id="fav-nova", kind="artist", name="Nova", created_at=WHEN)
    ]
    records["follows"] = [rec.FollowRecord(source_id="fol-echo", name="Echo", followed_at=WHEN)]
    source = sources.create(db, admin, adapter="review_records")
    categories = {"favorites": {"enabled": True}, "follows": {"enabled": True}}
    _run(db, _job(db, admin, source.id, categories), admin)
    [favorite] = [i for i in _open(db, "ambiguous_artist") if i.category == "favorites"]
    [follow] = [i for i in _open(db, "ambiguous_artist") if i.category == "follows"]
    # what tells them apart, by name: never bare ids
    assert {c["dest_id"] for c in favorite.payload["candidates"]} == {str(nova_a.id), str(nova_b.id)}
    assert all(c["title"] == "Nova" and c["detail"] for c in favorite.payload["candidates"])
    assert {c["dest_id"] for c in follow.payload["candidates"]} == {str(followed_a.id), str(followed_b.id)}
    assert all(c["dest_type"] == "followed_artist" for c in follow.payload["candidates"])

    assert (
        _resolve(
            admin_api, favorite.id, "choose", {"dest_type": "artist", "dest_id": str(nova_b.id)}
        ).status_code
        == 200
    )
    strange = _resolve(admin_api, follow.id, "choose", {"dest_type": "artist", "dest_id": str(nova_a.id)})
    assert strange.status_code == 422  # a follow points at one of the person's followed artists
    r = _resolve(
        admin_api, follow.id, "choose", {"dest_type": "followed_artist", "dest_id": str(followed_b.id)}
    )
    assert r.status_code == 200, r.text

    again = _run(db, _job(db, admin, source.id, categories), admin)
    assert again.counters["review"] == 0 and not _open(db), again.report
    liked = db.scalar(select(Favorite).where(Favorite.user_id == admin.id, Favorite.entity_type == "artist"))
    assert liked is not None and liked.entity_id == nova_b.id and liked.created_at == WHEN
    db.expire_all()
    assert db.get(FollowedArtist, followed_b.id).followed is True  # type: ignore[union-attr]
    assert db.get(FollowedArtist, followed_a.id).followed is False  # type: ignore[union-attr]
    assert (
        db.scalar(select(func.count()).select_from(FollowedArtist).where(FollowedArtist.user_id == admin.id))
        == 2
    )


# --- decisions stick ------------------------------------------------------------------------------------------------


def test_a_decided_record_is_never_asked_about_again(client: TestClient, db: Session) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    source_id = _files_source(db, admin, [("mix.m3u", b"#EXTM3U\n")])

    def add(kind: str, key: str, actions: list[str], **payload: Any) -> uuid.UUID | None:
        return reviews.add(db, job=None, source_id=source_id, owner_id=admin.id, kind=kind, source_key=key,
                           category="follows", payload={"name": key, **payload}, actions=actions)  # fmt: skip

    first = add("unmatched_recording", "rec-1", ["choose", "search", "skip", "defer"], entity_type="track")
    db.commit()
    assert _resolve(admin_api, first, "skip").status_code == 200
    assert add("unmatched_recording", "rec-1", ["choose", "skip", "defer"], entity_type="track") is None

    # a follow a person matched to one of theirs can still be over the limit later: only skipping settles that
    followed = FollowedArtist(user_id=admin.id, name="Echo", name_key="echo")
    db.add(followed)
    db.flush()
    chosen = add("ambiguous_artist", "fol-1", ["choose", "skip", "defer"], entity_type="follow")
    db.commit()
    assert (
        _resolve(
            admin_api, chosen, "choose", {"dest_type": "followed_artist", "dest_id": str(followed.id)}
        ).status_code
        == 200
    )
    assert add("ambiguous_artist", "fol-1", ["choose", "skip", "defer"], entity_type="follow") is None
    over = add("over_limit", "fol-1", ["retry", "skip", "defer"])
    assert over is not None
    db.commit()
    assert _resolve(admin_api, over, "skip").status_code == 200
    assert add("over_limit", "fol-1", ["retry", "skip", "defer"]) is None

    # deferring or dismissing decides nothing: the next run may ask again
    later = add("unmatched_recording", "rec-2", ["choose", "skip", "defer"], entity_type="track")
    db.commit()
    assert _resolve(admin_api, later, "dismiss").status_code == 422  # not offered
    assert _resolve(admin_api, later, "defer").status_code == 200
    assert add("unmatched_recording", "rec-2", ["choose", "skip", "defer"], entity_type="track") == later


def test_people_mapped_from_someone_elses_source_decide_only_for_themselves(
    client: TestClient, app: Any, db: Session
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    admin, me = _user(db), _user(db, "listener")
    listener = _as(app, "listener")
    source_id = _files_source(db, admin, [("mix.m3u", b"#EXTM3U\n")])  # the administrator's source
    wrong, right = _track(db, "Wrong"), _track(db, "Right")
    shared = mappings.upsert(db, source_id, "track", "rec-1", dest_type="track", dest_id=wrong.id, state="possible",
                             method="metadata")  # fmt: skip
    item = reviews.add(db, job=None, source_id=source_id, owner_id=me.id, kind="unmatched_recording",
                       source_key="rec-1", category="playlists", mapping_id=shared.id,
                       payload={"title": "Right", "artists": ["Artist A"], "entity_type": "track",
                                "source_user_id": "u-listener"},
                       actions=["confirm", "choose", "search", "keep_separate", "skip", "defer"])  # fmt: skip
    db.commit()
    r = _resolve(listener, item, "choose", {"track_id": str(right.id)})
    assert r.status_code == 200, r.text
    db.expire_all()
    own = mappings.get(db, source_id, "track", "rec-1", source_user_id="u-listener")
    assert own is not None and own.decision == "confirmed" and own.dest_id == right.id
    library = mappings.get(db, source_id, "track", "rec-1")
    assert library is not None and library.decision is None and library.dest_id == wrong.id  # everyone else's


def test_bulk_actions_are_safe_for_every_kind_they_touch(client: TestClient, db: Session) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    source_id = _files_source(db, admin, [("mix.m3u", b"#EXTM3U\n")])
    suggested, other = _track(db, "Suggested"), _track(db, "Other")
    meta_track = _track(db, "Current")

    def add(
        kind: str, key: str, actions: list[str], category: str = "playlists", **payload: Any
    ) -> uuid.UUID:
        made = reviews.add(db, job=None, source_id=source_id, owner_id=admin.id, kind=kind, source_key=key,
                           category=category, payload=payload, actions=actions)  # fmt: skip
        assert made is not None
        return made

    recording = add("unmatched_recording", "rec-1", ["confirm", "choose", "skip", "defer"], entity_type="track",
                    title="Suggested", candidates=[{"dest_type": "track", "dest_id": str(suggested.id)}])  # fmt: skip
    metadata = add("metadata_conflict", "metadata:1", ["choose", "confirm", "skip", "defer"], category="library",
                   track_id=str(meta_track.id), fields={"title": {"source": "From source", "current": "Current"}})  # fmt: skip
    smart = add("unsupported_smart_rule", "smart-1", ["confirm", "choose", "skip", "defer"],
                category="smart_playlists", can_create_without=True)  # fmt: skip
    quality = add("unsupported_quality_rule", "q:VBR", ["confirm", "defer", "dismiss"], category="quality_profiles",
                  rule="VBR")  # fmt: skip
    db.commit()

    # one choice for many items never carries a per-item argument: confirm takes each item's own suggestion
    r = admin_api.post(f"{API}/migration/reviews/resolve", json={
        "ids": [str(recording), str(metadata), str(smart), str(quality)], "action": "confirm",
        "data": {"track_id": str(other.id)}})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["resolved"] == 2
    assert {s["id"]: s["reason"] for s in r.json()["skipped"]} == {
        str(metadata): "Decide this one on its own.", str(smart): "Decide this one on its own."}  # fmt: skip
    db.expire_all()
    picked = mappings.get(db, source_id, "track", "rec-1")
    assert picked is not None and picked.dest_id == suggested.id
    assert db.get(Track, meta_track.id).title == "Current"  # type: ignore[union-attr]

    # skip in bulk: Sonara's values for a metadata conflict, the playlist left out, plays can't be skipped
    listen = add("ambiguous_listen", "ev-1", ["keep_separate", "choose", "dismiss"], category="history")
    db.commit()
    r = admin_api.post(f"{API}/migration/reviews/resolve", json={"ids": [str(metadata), str(smart), str(listen)],
                                                                 "action": "skip"})  # fmt: skip
    assert r.status_code == 200 and r.json()["resolved"] == 2
    assert [s["id"] for s in r.json()["skipped"]] == [str(listen)]
    db.expire_all()
    assert db.get(Track, meta_track.id).title == "Current"  # type: ignore[union-attr]
    assert "title" in metadata_history.locked_fields(db, "track", meta_track.id)
    assert mappings.skipped(mappings.get(db, source_id, "smart_playlist", "smart-1"))
