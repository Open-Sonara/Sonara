"""Sonara Migration (Phase 38, builder ML): playlists, smart playlists, favorites, ratings, follows and tags through
the engine (preview, approval, run, rollback) with the playlist-file, iTunes XML and stand-in sources.

Recording matching (MI) isn't merged yet: tests that need matches stand in for ``identity.resolve`` with a lookup by
title; the others run against the real stub (every recording unmatched: slots and references, never a guess)."""

from __future__ import annotations

import io
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import (
    Album,
    Artist,
    Favorite,
    FollowedArtist,
    Genre,
    MigrationJob,
    MigrationJournalEntry,
    MigrationReviewItem,
    MigrationSourceMapping,
    Playlist,
    PlaylistEntry,
    PlaylistFolder,
    PreferenceChange,
    SmartPlaylist,
    Tag,
    Track,
    TrackArtist,
    TrackTag,
    User,
    UserRating,
)
from sonara.services import playlists as playlist_service
from sonara.services.migrate import engine, journal, mappings, plans, sources, uploads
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
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
WHEN = datetime(2021, 6, 1, 12, 0, tzinfo=UTC)


# --- helpers --------------------------------------------------------------------------------------------------------


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str = "user") -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _track(db: Session, title: str, artist: str = "Artist A", album: Album | None = None) -> Track:
    performer = db.scalar(select(Artist).where(Artist.name_normalized == artist.lower()))
    if performer is None:
        performer = Artist(name=artist, sort_name=artist, name_normalized=artist.lower())
        db.add(performer)
        db.flush()
    track = Track(title=title, title_normalized=title.lower(), search_text=title.lower(),
                  album_id=album.id if album else None)  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=performer.id, role="primary", position=0))
    db.flush()
    return track


def _upload(db: Session, user: User, name: str, content: bytes) -> uuid.UUID:
    return uploads.receive(db, user, name, io.BytesIO(content)).id


def _job(
    db: Session, user: User, source_id: uuid.UUID, categories: dict[str, Any], **plan: Any
) -> MigrationJob:
    created = plans.create(db, user, source_id=source_id, categories=categories, **plan)
    return engine.create_job(db, created, user)


def _files_source(db: Session, user: User, files: list[tuple[str, bytes]], **settings: Any) -> uuid.UUID:
    ids = [_upload(db, user, name, content) for name, content in files]
    return sources.create(db, user, adapter="files", upload_ids=ids, settings_=settings or None).id


def _preview(db: Session, job: MigrationJob) -> MigrationJob:
    db.commit()
    assert engine.run(job.id, worker_id="w1") == "ready"
    db.expire_all()
    fresh = db.get(MigrationJob, job.id)
    assert fresh is not None
    return fresh


def _finish(db: Session, job: MigrationJob, user: User, *, confirm: bool = False) -> MigrationJob:
    engine.approve(db, job, user, preview_fingerprint=job.preview_fingerprint, confirm_destructive=confirm)
    db.commit()
    engine.run(job.id, worker_id="w1")
    db.expire_all()
    fresh = db.get(MigrationJob, job.id)
    assert fresh is not None
    return fresh


def _run(db: Session, job: MigrationJob, user: User, *, confirm: bool = False) -> MigrationJob:
    return _finish(db, _preview(db, job), user, confirm=confirm)


def _entries(db: Session, playlist: Playlist) -> list[tuple[str | None, str | None]]:
    rows = db.execute(select(PlaylistEntry.track_id, PlaylistEntry.title_snapshot).where(
        PlaylistEntry.playlist_id == playlist.id).order_by(PlaylistEntry.position)).all()  # fmt: skip
    titles = {t.id: t.title for t in db.scalars(select(Track))}
    return [(titles.get(track_id) if track_id else None, snapshot) for track_id, snapshot in rows]


def _titles(db: Session, playlist: Playlist) -> list[str | None]:
    return [title or snapshot for title, snapshot in _entries(db, playlist)]


def _playlists(db: Session, owner: User) -> dict[str, Playlist]:
    return {p.name: p for p in db.scalars(select(Playlist).where(Playlist.owner_id == owner.id))}


def _rollback(db: Session, job: MigrationJob, category: str) -> engine.RollbackOutcome:
    handler = engine.handlers()[category]
    assert handler.rollback is not None
    entries = [e for e in journal.entries(db, job.id) if e.category == category]
    outcome = handler.rollback(db, job, entries, False)
    for state in ("reverted", "kept_modified", "kept_referenced", "review"):
        journal.mark_reverted(db, getattr(outcome, state), state)
    db.flush()
    return outcome


@pytest.fixture(autouse=True)
def _temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sonara.services.migrate.cleanup.temp_dir", lambda: tmp_path / "migration-tmp")


@pytest.fixture
def match(monkeypatch: pytest.MonkeyPatch) -> dict[str, uuid.UUID]:
    """A stand-in for recording matching: a track record matches the library track with its title (exactly)."""
    table: dict[str, uuid.UUID] = {}

    def resolve(db: Session, source: Any, records: Any, *, source_user_id: str = "", job: Any = None,
                write_mappings: bool = True, **_: Any) -> list[Resolution]:  # fmt: skip
        out = []
        for record in records:
            found = table.get((record.title or "").lower())
            out.append(Resolution(source_key=record.source_id, state="exact" if found else "unmatched",
                                  track_id=found, method="metadata" if found else None))  # fmt: skip
        return out

    monkeypatch.setattr("sonara.services.migrate.identity.resolve", resolve)
    return table


def _known(db: Session, table: dict[str, uuid.UUID], *titles: str) -> dict[str, Track]:
    out = {}
    for title in titles:
        track = _track(db, title)
        table[title.lower()] = track.id
        out[title] = track
    return out


class _Records(BaseAdapter):
    """A built source whose records the test hands in (per category, per source account)."""

    id: ClassVar[str] = "test_records"
    name: ClassVar[str] = "Test records"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal", "server")
    categories: ClassVar[dict[str, Support]] = {c: Support("full") for c in (
        "playlists", "smart_playlists", "favorites", "ratings", "follows", "tags")}  # fmt: skip
    RECORDS: ClassVar[dict[str, list[Any]]] = {}

    def _for(self, category: str, user: str) -> list[Any]:
        return [r for r in self.RECORDS.get(category, []) if category == "tags" or r.source_user_id == user]

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        return CategoryEstimate(category=category, records=len(self.RECORDS.get(category, [])))

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        yield Page(records=self._for(category, source_user_id), cursor=None)


@pytest.fixture
def records() -> Iterator[dict[str, list[Any]]]:
    registry.register(_Records())
    _Records.RECORDS = {}
    try:
        yield _Records.RECORDS
    finally:
        registry.unregister("test_records")
        _Records.RECORDS = {}


@pytest.fixture
def hooks_seen(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from sonara.services import hooks

    seen: list[str] = []
    original = hooks.emit

    def emit(db: Session, event_type: str, *args: Any, **kwargs: Any) -> Any:
        seen.append(event_type)
        return original(db, event_type, *args, **kwargs)

    monkeypatch.setattr(hooks, "emit", emit)
    return seen


# --- playlists from files -----------------------------------------------------------------------------------------

ROAD_TRIP = b"""#EXTM3U
#PLAYLIST:Road Trip
#EXTINF:200,Artist A - First
/music/a/first.flac
#EXTINF:180,Artist B - Second
/music/b/second.mp3
#EXTINF:200,Artist A - First
/music/a/first.flac
#EXTINF:100,Artist C - Missing One
/music/c/missing.mp3
"""


def test_playlist_files_keep_order_duplicates_and_slots_that_fill_later(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    complete_setup(client)
    admin = _user(db)
    source_id = _files_source(db, admin, [("trip.m3u8", ROAD_TRIP)])
    job = _preview(db, _job(db, admin, source_id, {"playlists": {"enabled": True}}))
    line = job.preview["categories"]["playlists"]
    assert line["records"] == 1 and line["details"]["entries"] == 4 and line["details"]["complete"] is True
    assert db.scalar(select(func.count()).select_from(Playlist)) == 0  # the preview writes nothing

    # matching isn't merged: every entry is an empty slot that keeps its title, artist and place
    job = _finish(db, job, admin)
    assert job.state == "completed_with_errors", (
        job.report
    )  # finished, with unmatched recordings waiting for review
    assert job.counters["review"] == 3 and job.counters["imported"] == 1
    road = _playlists(db, admin)["Road Trip"]
    assert road.kind == "imported" and road.entry_count == 4
    assert _entries(db, road) == [(None, "First"), (None, "Second"), (None, "First"), (None, "Missing One")]
    entry_maps = db.scalars(select(MigrationSourceMapping).where(MigrationSourceMapping.entity_type == "playlist_entry")
                            .order_by(MigrationSourceMapping.source_entity_id)).all()  # fmt: skip
    assert [m.source_entity_id.rsplit("#", 1)[1] for m in entry_maps] == ["0", "1", "2", "3"]
    reviews = db.scalars(
        select(MigrationReviewItem).where(MigrationReviewItem.kind == "unmatched_recording")
    ).all()
    by_title = {r.payload["title"]: r.payload["playlists"] for r in reviews}
    assert sorted(by_title) == ["First", "Missing One", "Second"]
    assert [w["position"] for w in by_title["First"]] == [1, 3]  # the duplicate is listed with both places
    written = journal.summary(db, job.id)
    assert written["playlists"] == {"created": 1} and written["playlist_entries"] == {"created": 4}

    # later, once the recordings resolve, a new run fills the slots in place (no second playlist, no duplicates)
    table: dict[str, uuid.UUID] = {}
    known = _known(db, table, "First", "Second")

    def resolve(db_: Session, source: Any, recs: Any, **_: Any) -> list[Resolution]:
        return [Resolution(source_key=r.source_id, state="exact" if (r.title or "").lower() in table else "unmatched",
                           track_id=table.get((r.title or "").lower())) for r in recs]  # fmt: skip

    monkeypatch.setattr("sonara.services.migrate.identity.resolve", resolve)
    again = _run(db, _job(db, admin, source_id, {"playlists": {"enabled": True}}), admin)
    assert again.state in ("completed", "completed_with_errors"), again.report
    db.expire_all()
    road = _playlists(db, admin)["Road Trip"]
    assert len(_playlists(db, admin)) == 1
    assert _entries(db, road) == [("First", "First"), ("Second", "Second"), ("First", "First"),
                                  (None, "Missing One")]  # fmt: skip
    assert road.entry_count == 4 and known["First"].id in {
        e.track_id for e in db.scalars(select(PlaylistEntry).where(PlaylistEntry.playlist_id == road.id))
    }


def test_conflict_modes_against_an_existing_playlist(
    client: TestClient, db: Session, match: dict[str, uuid.UUID]
) -> None:
    complete_setup(client)
    admin = _user(db)
    known = _known(db, match, "First", "Second", "Third")
    content = b"#EXTM3U\n#PLAYLIST:Mix\n#EXTINF:1,Artist A - First\n/m/1.flac\n#EXTINF:1,Artist A - Second\n/m/2.flac\n"

    def existing(name: str) -> Playlist:
        playlist = playlist_service.create_playlist(db, admin, name=name)
        playlist_service.bulk_add_entries(db, playlist, [playlist_service.BulkEntry(track_id=known["Third"].id),
                                                         playlist_service.BulkEntry(track_id=known["First"].id)],
                                          added_by_id=admin.id)  # fmt: skip
        playlist_service._recount(db, playlist)
        return playlist

    results: dict[str, list[str | None]] = {}
    for mode in ("separate", "merge", "append", "skip", "ask"):
        target = existing(f"Mix {mode}")
        body = content.replace(b"#PLAYLIST:Mix", f"#PLAYLIST:Mix {mode}".encode())
        source_id = _files_source(db, admin, [(f"{mode}.m3u", body)])
        job = _run(db, _job(db, admin, source_id, {"playlists": {"enabled": True, "conflict": mode}}), admin)
        assert job.state == ("completed_with_errors" if mode == "ask" else "completed"), (mode, job.report)
        db.expire_all()
        same = list(
            db.scalars(select(Playlist).where(Playlist.owner_id == admin.id, Playlist.name == f"Mix {mode}"))
        )
        results[mode] = _titles(db, db.get(Playlist, target.id))  # type: ignore[arg-type]
        if mode == "separate":
            assert len(same) == 2
        else:
            assert len(same) == 1
    assert results["separate"] == ["Third", "First"]  # untouched; the import sits beside it
    assert results["merge"] == ["Third", "First", "Second"]  # only what it lacked (count-aware)
    assert results["append"] == ["Third", "First", "First", "Second"]  # the source's entries after its own
    assert results["skip"] == ["Third", "First"]
    assert results["ask"] == ["Third", "First"]
    review = db.scalar(select(MigrationReviewItem).where(MigrationReviewItem.kind == "playlist_conflict"))
    assert review is not None and review.payload["existing_name"] == "Mix ask"
    assert review.actions == ["keep_separate", "choose", "skip", "defer"]


def test_replace_needs_the_approved_preview_and_rolls_back(
    client: TestClient, db: Session, match: dict[str, uuid.UUID]
) -> None:
    complete_setup(client)
    admin = _user(db)
    known = _known(db, match, "First", "Second", "Old")
    target = playlist_service.create_playlist(db, admin, name="Mix")
    playlist_service.bulk_add_entries(db, target, [playlist_service.BulkEntry(track_id=known["Old"].id)],
                                      added_by_id=admin.id)  # fmt: skip
    playlist_service._recount(db, target)
    source_id = _files_source(db, admin, [("mix.m3u", b"#EXTM3U\n#PLAYLIST:Mix\n#EXTINF:1,A - First\n/m/1.flac\n"
                                                      b"#EXTINF:1,A - Second\n/m/2.flac\n")])  # fmt: skip
    job = _preview(db, _job(db, admin, source_id, {"playlists": {"enabled": True, "conflict": "replace"}}))
    [destructive] = job.preview["destructive"]
    assert destructive["kind"] == "replace_playlists" and destructive["count"] == 1
    assert destructive["examples"] == ["Mix"] and destructive["category"] == "playlists"
    with pytest.raises(ValidationFailed):
        engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint)
    db.rollback()
    job = _finish(db, db.get(MigrationJob, job.id), admin, confirm=True)  # type: ignore[arg-type]
    assert job.state == "completed", job.report
    db.expire_all()
    target = db.get(Playlist, target.id)  # type: ignore[assignment]
    assert _titles(db, target) == ["First", "Second"] and target.entry_count == 2
    replaced = db.scalar(select(MigrationJournalEntry).where(MigrationJournalEntry.op == "replaced"))
    assert replaced is not None and replaced.before is not None and len(replaced.before["entries"]) == 1

    outcome = _rollback(db, job, "playlists")
    assert replaced.id in outcome.reverted and not outcome.kept_modified
    db.expire_all()
    assert _titles(db, db.get(Playlist, target.id)) == ["Old"]  # type: ignore[arg-type]


def test_replace_without_approval_asks_instead(
    client: TestClient, db: Session, match: dict[str, uuid.UUID]
) -> None:
    complete_setup(client)
    admin = _user(db)
    _known(db, match, "First")
    playlist_service.create_playlist(db, admin, name="Mix")
    source_id = _files_source(
        db, admin, [("mix.m3u", b"#EXTM3U\n#PLAYLIST:Mix\n#EXTINF:1,A - First\n/m/1.flac\n")]
    )
    job = _job(db, admin, source_id, {"playlists": {"enabled": True, "conflict": "replace"}})
    db.commit()
    # the job runs without a preview that listed the replacement (approved before the playlist existed)
    playlist = db.scalar(select(Playlist).where(Playlist.name == "Mix"))
    assert playlist is not None
    playlist.name = "Mix (renamed for the preview)"
    job = _preview(db, job)
    assert not job.preview["destructive"]
    db.execute(text("UPDATE playlists SET name = 'Mix' WHERE id = :id"), {"id": playlist.id})
    job = _finish(db, job, admin)
    assert job.state == "completed_with_errors"
    review = db.scalar(select(MigrationReviewItem).where(MigrationReviewItem.kind == "playlist_conflict"))
    assert review is not None
    assert _titles(db, db.get(Playlist, playlist.id)) == []  # type: ignore[arg-type]


def test_playlists_over_ten_thousand_entries_are_split_into_parts(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    lines = "\n".join(["#EXTM3U", "#PLAYLIST:Everything"] + [f"/music/{n}.flac" for n in range(10_010)])
    source_id = _files_source(db, admin, [("all.m3u", lines.encode())])
    options = {"playlists": {"enabled": True, "options": {"review_unmatched": False}}}
    job = _preview(db, _job(db, admin, source_id, options))
    line = job.preview["categories"]["playlists"]
    assert line["details"]["splits"] == 1 and any("part" in w for w in line["warnings"])
    job = _finish(db, job, admin)
    assert job.state == "completed", job.report
    found = _playlists(db, admin)
    assert found["Everything"].entry_count == 10_000 and found["Everything (part 2)"].entry_count == 10


def test_rollback_removes_only_what_the_job_created_and_nobody_changed(
    client: TestClient, db: Session, match: dict[str, uuid.UUID]
) -> None:
    complete_setup(client)
    admin = _user(db)
    known = _known(db, match, "First", "Second")
    files = [(f"{name}.m3u", f"#EXTM3U\n#PLAYLIST:{name}\n#EXTINF:1,A - First\n/m/1.flac\n".encode())
             for name in ("Kept as is", "Renamed", "Added to")]  # fmt: skip
    source_id = _files_source(db, admin, files)
    job = _run(db, _job(db, admin, source_id, {"playlists": {"enabled": True}}), admin)
    assert job.state == "completed"
    found = _playlists(db, admin)
    found["Renamed"].name = "My own name now"
    playlist_service.bulk_add_entries(db, found["Added to"], [playlist_service.BulkEntry(track_id=known["Second"].id)],
                                      added_by_id=admin.id)  # fmt: skip
    db.flush()
    outcome = _rollback(db, job, "playlists")
    db.expire_all()
    left = _playlists(db, admin)
    assert set(left) == {"My own name now", "Added to"}
    assert len(outcome.kept_modified) >= 2 and outcome.notes
    assert _titles(db, left["Added to"]) == ["First", "Second"]
    # Phase 43: the history of what went into playlists is that of the playlists that stayed
    changes = db.scalars(select(PreferenceChange)).all()
    assert {(c.kind, c.source, c.playlist_id) for c in changes} == {
        ("playlist_added", "migration", p.id) for p in left.values()
    }


def test_folders_from_itunes_and_smart_playlists_as_labelled_snapshots(
    client: TestClient, db: Session, match: dict[str, uuid.UUID]
) -> None:
    complete_setup(client)
    admin = _user(db)
    _known(db, match, "Midnight City", "Wait")
    upload = _upload(db, admin, "Library.xml", (FIXTURES / "itunes_library.xml").read_bytes())
    source = sources.create(db, admin, adapter="itunes_xml", upload_ids=[upload])
    job = _preview(db, _job(db, admin, source.id, {"playlists": {"enabled": True}, "smart_playlists": {"enabled": True},
                                                   "ratings": {"enabled": True}, "favorites": {"enabled": True}}))  # fmt: skip
    smart_line = job.preview["categories"]["smart_playlists"]
    assert (
        smart_line["details"]["snapshots"] == 1
        and smart_line["details"]["compatibility"][0]["outcome"] == "snapshot"
    )
    job = _finish(db, job, admin)
    assert job.state in ("completed", "completed_with_errors"), job.report
    found = _playlists(db, admin)
    night = found["Night Drive"]
    folder = db.get(PlaylistFolder, night.folder_id)
    assert folder is not None and folder.name == "Electronic"
    assert _titles(db, night) == ["Wait", "Midnight City", "Wait", "Cloud Song"]
    most = found["Most Played"]
    assert most.kind == "imported" and most.description.startswith(SMART_LABEL)
    assert _titles(db, most) == ["Midnight City", "Cloud Song"]
    # Rating 80 of 100 is 4 stars, the original kept; the computed one and the album rating aren't ratings here
    rating = db.scalar(select(UserRating).where(UserRating.user_id == admin.id))
    assert rating is not None and rating.rating == 4
    mapping = db.scalar(select(MigrationSourceMapping).where(MigrationSourceMapping.entity_type == "rating",
                                                             MigrationSourceMapping.dest_id.isnot(None)))  # fmt: skip
    assert mapping is not None and mapping.details["value"] == 80 and mapping.details["scale_max"] == 100
    album_rating = db.scalar(select(MigrationSourceMapping).where(
        MigrationSourceMapping.source_entity_id.like("rating-album:%")))  # fmt: skip
    assert album_rating is not None and album_rating.state == "skipped"
    favorites = {
        (f.entity_type, f.entity_id) for f in db.scalars(select(Favorite).where(Favorite.user_id == admin.id))
    }
    assert ("track", match["midnight city"]) in favorites


# --- favorites, ratings, follows, tags ----------------------------------------------------------------------------


def _track_record(title: str, user: str = "") -> rec.TrackRecord:
    return rec.TrackRecord(source_id=f"t:{title}", title=title, artists=["Artist A"])


def test_favorites_ratings_and_follows_are_written_in_bulk_without_per_row_hooks(
    client: TestClient,
    db: Session,
    match: dict[str, uuid.UUID],
    records: dict[str, list[Any]],
    hooks_seen: list[str],
) -> None:
    complete_setup(client)
    admin = _user(db)
    known = _known(db, match, "First", "Second", "Third")
    records["favorites"] = [
        rec.FavoriteRecord(source_id="f1", track=_track_record("First"), created_at=WHEN),
        rec.FavoriteRecord(source_id="f2", track=_track_record("Nowhere"), created_at=WHEN),
        rec.FavoriteRecord(source_id="f3", kind="artist", name="Artist A", created_at=WHEN),
    ]
    records["ratings"] = [
        rec.RatingRecord(source_id="r1", value=8, scale_max=10, track=_track_record("First")),
        rec.RatingRecord(source_id="r2", value=0, scale_max=10, track=_track_record("Second")),
        rec.RatingRecord(source_id="r3", value=10, scale_max=10, track=_track_record("Third")),
        rec.RatingRecord(source_id="r4", value=7, scale_max=10, kind="album", name="Some Album"),
    ]
    records["follows"] = [rec.FollowRecord(source_id="a1", name="Artist A", followed_at=WHEN),
                          rec.FollowRecord(source_id="a2", name="Somebody New",
                                           musicbrainz_artist_id=str(uuid.uuid4()))]  # fmt: skip
    source = sources.create(db, admin, adapter="test_records")
    categories = {"favorites": {"enabled": True}, "follows": {"enabled": True},
                  "ratings": {"enabled": True, "options": {"favorite_from_rating_at_least": 5}}}  # fmt: skip
    job = _run(db, _job(db, admin, source.id, categories), admin)
    assert job.state in ("completed", "completed_with_errors"), job.report
    assert not {"track.liked", "album.liked", "artist.liked", "artist.followed", "track.rated"} & set(
        hooks_seen
    )

    likes = {(f.entity_type, f.entity_id): f.created_at for f in db.scalars(select(Favorite))}
    artist = db.scalar(select(Artist).where(Artist.name_normalized == "artist a"))
    assert artist is not None
    assert likes[("track", known["First"].id)] == WHEN and likes[("artist", artist.id)] == WHEN
    assert ("track", known["Third"].id) in likes  # 5 stars and the plan asked for favorites from 5 stars
    assert ("track", known["Second"].id) not in likes  # unrated
    ratings = {r.track_id: r.rating for r in db.scalars(select(UserRating))}
    assert ratings == {known["First"].id: 4, known["Third"].id: 5}  # 0 means unrated: no row
    unmatched = mappings.get(db, source.id, "favorite", "f2")
    assert (
        unmatched is not None and unmatched.state == "unmatched" and unmatched.dest_id is None
    )  # never a fake track
    album = mappings.get(db, source.id, "rating", "r4")
    assert album is not None and album.state == "skipped"
    follows = {f.name: f for f in db.scalars(select(FollowedArtist))}
    assert follows["Artist A"].followed_at == WHEN and follows["Artist A"].artist_id == artist.id
    assert follows["Somebody New"].monitoring == "disabled" and follows["Somebody New"].followed
    created = journal.summary(db, job.id)
    assert created["favorites"]["created"] >= 3 and created["followed_artists"]["created"] == 2
    # Phase 43: likes and ratings have a history from here on; a rating's date isn't in the source, and says so
    changes = {(c.kind, c.entity_id): c for c in db.scalars(select(PreferenceChange))}
    assert {c.source for c in changes.values()} == {"migration"}
    liked, rated = changes[("liked", known["First"].id)], changes[("rated", known["First"].id)]
    assert (liked.occurred_at, liked.date_known) == (WHEN, True)
    assert (rated.old, rated.new, rated.date_known) == (None, 4, False)
    assert ("liked", artist.id) in changes and ("rated", known["Second"].id) not in changes

    # rollback: what nobody changed since goes away
    _rollback(db, job, "ratings")
    _rollback(db, job, "favorites")
    _rollback(db, job, "follows")
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(UserRating)) == 0
    assert db.scalar(select(func.count()).select_from(Favorite)) == 0
    assert db.scalar(select(func.count()).select_from(FollowedArtist)) == 0
    assert db.scalar(select(func.count()).select_from(PreferenceChange)) == 0


def test_follows_past_the_cap_wait_for_review(
    client: TestClient, db: Session, records: dict[str, list[Any]]
) -> None:
    complete_setup(client)
    admin = _user(db)
    db.execute(text("INSERT INTO system_settings (key, value) VALUES ('watch', CAST(:v AS jsonb)) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"),
               {"v": '{"max_followed_artists_per_user": 2}'})  # fmt: skip
    records["follows"] = [rec.FollowRecord(source_id=f"a{n}", name=f"Band {n}") for n in range(3)]
    source = sources.create(db, admin, adapter="test_records")
    job = _preview(db, _job(db, admin, source.id, {"follows": {"enabled": True}}))
    assert any("limit" in w for w in job.preview["categories"]["follows"]["warnings"])
    job = _finish(db, job, admin)
    assert db.scalar(select(func.count()).select_from(FollowedArtist)) == 2
    [review] = db.scalars(select(MigrationReviewItem).where(MigrationReviewItem.kind == "over_limit")).all()
    assert review.payload["maximum"] == 2 and review.source_key == "a2"
    assert job.counters["review"] == 1


def test_tags_need_an_administrators_server_plan(
    client: TestClient, db: Session, match: dict[str, uuid.UUID], records: dict[str, list[Any]]
) -> None:
    admin_client = complete_setup(client)
    admin = _user(db)
    _person(admin_client, "listener")
    listener = _user(db, "listener")
    personal = sources.create(db, listener, adapter="test_records")
    with pytest.raises(ValidationFailed) as refused:
        plans.create(db, listener, source_id=personal.id, categories={"tags": {"enabled": True}})
    assert "administrator" in str(refused.value.details)
    db.rollback()

    known = _known(db, match, "First", "Second")
    records["tags"] = [rec.TagRecord(source_id="tag1", name="Road trip",
                                     tracks=[_track_record("First"), _track_record("Second")])]  # fmt: skip
    server = sources.create(db, admin, adapter="test_records", scope="server")
    job = _run(db, _job(db, admin, server.id, {"tags": {"enabled": True}}), admin)
    assert job.state == "completed", job.report
    tag = db.scalar(select(Tag).where(Tag.slug == "road-trip"))
    assert tag is not None
    tagged = set(db.scalars(select(TrackTag.track_id).where(TrackTag.tag_id == tag.id)))
    assert tagged == {known["First"].id, known["Second"].id}
    _rollback(db, job, "tags")
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Tag)) == 0


def test_two_peoples_imports_stay_apart(
    client: TestClient, db: Session, match: dict[str, uuid.UUID], records: dict[str, list[Any]]
) -> None:
    admin_client = complete_setup(client)
    admin = _user(db)
    for name in ("alice", "bob"):
        _person(admin_client, name)
    alice, bob = _user(db, "alice"), _user(db, "bob")
    known = _known(db, match, "First", "Second")
    records["favorites"] = [rec.FavoriteRecord(source_id="fa", source_user_id="u-alice", track=_track_record("First")),
                            rec.FavoriteRecord(source_id="fb", source_user_id="u-bob", track=_track_record("Second"))]  # fmt: skip
    records["playlists"] = [
        rec.PlaylistRecord(source_id="pa", name="Alice's", source_user_id="u-alice",
                           items=[rec.PlaylistItem(track=_track_record("First"), position=0)]),
        rec.PlaylistRecord(source_id="pb", name="Bob's", source_user_id="u-bob",
                           items=[rec.PlaylistItem(track=_track_record("Second"), position=0)]),
    ]  # fmt: skip
    server = sources.create(db, admin, adapter="test_records", scope="server")
    plan = plans.create(db, admin, source_id=server.id, categories={"favorites": {"enabled": True},
                                                                    "playlists": {"enabled": True}})  # fmt: skip
    plans.set_user_mapping(db, admin, plan, source_user_id="u-alice", action="existing", user_id=alice.id)
    plans.set_user_mapping(db, admin, plan, source_user_id="u-bob", action="existing", user_id=bob.id)
    job = _run(db, engine.create_job(db, plan, admin), admin)
    assert job.state == "completed", job.report
    likes = {(f.user_id, f.entity_id) for f in db.scalars(select(Favorite))}
    assert likes == {(alice.id, known["First"].id), (bob.id, known["Second"].id)}
    assert set(_playlists(db, alice)) == {"Alice's"} and set(_playlists(db, bob)) == {"Bob's"}
    assert not _playlists(db, admin)


# --- smart playlists ----------------------------------------------------------------------------------------------


def test_navidrome_smart_playlists_translate_or_wait_for_a_decision(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    rock = db.scalar(select(Genre).where(Genre.slug == "rock"))
    if rock is None:
        rock = Genre(name="Rock", slug="rock")
        db.add(rock)
        db.flush()
    complete = {"name": "Loved rock", "comment": "Rock I love", "all": [{"is": {"genre": "rock"}}, {"is": {"loved": True}}],
                "sort": "-playCount", "limit": 50}  # fmt: skip
    partial = {"name": "Live", "all": [{"is": {"loved": True}}, {"contains": {"comment": "live"}}]}
    source_id = _files_source(db, admin, [("loved.nsp", json.dumps(complete).encode()),
                                          ("live.nsp", json.dumps(partial).encode())])  # fmt: skip
    job = _preview(db, _job(db, admin, source_id, {"smart_playlists": {"enabled": True}}))
    rows = {r["name"]: r for r in job.preview["categories"]["smart_playlists"]["details"]["compatibility"]}
    assert rows["Loved rock"]["outcome"] == "smart" and rows["Loved rock"]["translated"] == 2
    assert rows["Live"]["outcome"] == "review" and rows["Live"]["untranslated"]
    job = _finish(db, job, admin)
    loved = _playlists(db, admin)["Loved rock"]
    sp = db.get(SmartPlaylist, loved.id)
    assert loved.kind == "smart" and sp is not None and loved.description == "Rock I love"
    assert sp.rules == {"match": "all", "rules": [{"field": "genre", "op": "eq", "value": str(rock.id)},
                                                  {"field": "favorite", "op": "eq", "value": True}]}  # fmt: skip
    assert (sp.sort, sp.sort_direction, sp.limit_tracks) == ("play_count", "desc", 50)
    assert "Live" not in _playlists(db, admin)  # nothing is created while its rules wait for a decision
    review = db.scalar(
        select(MigrationReviewItem).where(MigrationReviewItem.kind == "unsupported_smart_rule")
    )
    assert review is not None and review.actions == ["confirm", "choose", "skip", "defer"]
    kept = mappings.get(db, review.source_id, "smart_playlist", review.source_key)
    assert kept is not None and "comment" in kept.details["rules_text"]

    # confirmed in the review center: the next run creates it with the rules that translate, and says so
    mappings.decide(db, kept, "confirmed", by=admin)
    again = _run(db, _job(db, admin, source_id, {"smart_playlists": {"enabled": True}}), admin)
    assert again.state == "completed", again.report
    live = _playlists(db, admin)["Live"]
    live_sp = db.get(SmartPlaylist, live.id)
    assert live_sp is not None and live_sp.rules == {"match": "all", "rules": [
        {"field": "favorite", "op": "eq", "value": True}]}  # fmt: skip
    assert "couldn't be translated" in live.description
    named = select(func.count()).select_from(Playlist).where(Playlist.name == "Loved rock")
    assert db.scalar(named) == 1  # the first one isn't made twice

    # rollback removes the smart playlists nobody changed
    _rollback(db, again, "smart_playlists")
    _rollback(db, job, "smart_playlists")
    db.expire_all()
    assert not _playlists(db, admin)


def test_smart_playlists_excluding_untranslatable_rules_up_front(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    document = {"name": "Recent", "all": [{"inTheLast": {"dateAdded": 30}}, {"startsWith": {"title": "The"}}]}
    nothing = {"name": "Nothing left", "all": [{"endsWith": {"title": "mix"}}]}
    source_id = _files_source(db, admin, [("recent.nsp", json.dumps(document).encode()),
                                          ("nothing.nsp", json.dumps(nothing).encode())])  # fmt: skip
    options = {"smart_playlists": {"enabled": True, "options": {"untranslatable": "exclude"}}}
    job = _run(db, _job(db, admin, source_id, options), admin)
    found = _playlists(db, admin)
    sp = db.get(SmartPlaylist, found["Recent"].id)
    assert sp is not None and sp.rules == {
        "match": "all",
        "rules": [{"field": "added", "op": "in_last", "value": 30}],
    }
    # a playlist none of whose conditions translate would match everything: it waits for a decision instead
    assert "Nothing left" not in found
    assert db.scalar(select(MigrationReviewItem).where(MigrationReviewItem.kind == "unsupported_smart_rule"))
    assert job.counters["review"] == 1


# --- the CSV column mapping route ---------------------------------------------------------------------------------


@pytest.fixture
def columns_route(app: Any) -> None:
    from sonara.api.v1 import migrate_library

    if not any(
        getattr(r, "path", "") == f"{API}/migration/sources/{{source_id}}/columns" for r in app.routes
    ):
        wrapper = APIRouter(prefix=API)
        wrapper.include_router(migrate_library.router)
        app.include_router(wrapper)


def test_csv_column_mapping_preview_and_corrections(
    client: TestClient, db: Session, app: Any, columns_route: None
) -> None:
    admin_client = complete_setup(client)
    admin = _user(db)
    upload_id = _upload(db, admin, "odd.csv", b"Kappale,Esittaja\nFirst,Artist A\nSecond,Artist B\n")
    source = sources.create(db, admin, adapter="files", upload_ids=[upload_id])
    db.commit()
    r = admin_client.get(f"{API}/migration/sources/{source.id}/columns")
    assert r.status_code == 200, r.text
    [preview] = r.json()["files"]
    assert preview["missing_title"] is True and preview["headers"] == ["Kappale", "Esittaja"]
    r = admin_client.patch(f"{API}/migration/sources/{source.id}",
                           json={"settings": {"csv_columns": {str(upload_id): {"title": "Kappale",
                                                                               "artist": "Esittaja"}}}})  # fmt: skip
    assert r.status_code == 200, r.text
    [corrected] = admin_client.get(f"{API}/migration/sources/{source.id}/columns").json()["files"]
    assert (
        corrected["columns"] == {"title": "Kappale", "artist": "Esittaja"} and not corrected["missing_title"]
    )
    assert corrected["sample"][0] == {"title": "First", "artist": "Artist A"}

    raw = TestClient(app, base_url="http://testserver")
    _person(admin_client, "other")
    other = login(raw, "other", "other-password-1")
    assert other.get(f"{API}/migration/sources/{source.id}/columns").status_code == 404
