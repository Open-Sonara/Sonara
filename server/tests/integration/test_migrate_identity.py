"""Phase 38 (Sonara Migration), builder MI: recording identity, mappings, duplicates, references, the indexed
wishlist resolver, metadata policies and artwork (§54.13 to §54.17, §54.27; decisions §7)."""

from __future__ import annotations

import hashlib
import io
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import event, func, insert, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Artwork,
    AudioFile,
    AuditLog,
    ExternalRecording,
    ExternalRecordingIdentifier,
    Favorite,
    ImportedPlayStatistic,
    ListeningEvent,
    ListeningEventSource,
    MetadataLock,
    MigrationJob,
    MigrationJournalEntry,
    MigrationPlan,
    MigrationReviewItem,
    MigrationSource,
    MigrationSourceMapping,
    Playlist,
    PlaylistEntry,
    RecordingFingerprint,
    RecordingVersionAssignment,
    Track,
    TrackArtist,
    TrackExternalId,
    TrackSource,
    User,
    UserRating,
    WishlistItem,
)
from sonara.services.external_discovery import engine as ext_engine
from sonara.services.external_discovery import wishlist
from sonara.services.migrate import (
    duplicates,
    engine,
    identity,
    mappings,
    metadata,
    paths,
    plans,
    references,
    sources,
)
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import AdapterContext, BaseAdapter, Page, Scope, Support
from sonara.services.migrate.base import NotSupported
from sonara.services.migrate.base import settings as migration_settings
from sonara.services.migrate.records import TrackRecord
from tests.helpers import complete_setup

pytestmark = pytest.mark.integration
API = "/api/v1"


def isrc(n: int, prefix: str = "GBAYE") -> str:
    return f"{prefix}06{n:05d}"


def mbid(n: int) -> str:
    return f"00000001-0000-4000-8000-{n:012d}"


class _Library(BaseAdapter):
    """A server source that never contacts anything: it serves the records a test puts in ``RECORDS``."""

    id: ClassVar[str] = "test_library"
    name: ClassVar[str] = "Test library"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    categories: ClassVar[dict[str, Support]] = {c: Support("full") for c in ("library", "metadata", "artwork",
                                                                              "wishlist")}  # fmt: skip
    RECORDS: ClassVar[dict[str, list[Any]]] = {}

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category not in self.RECORDS:
            raise NotSupported(f"no {category}")
        yield Page(records=list(self.RECORDS[category]), cursor=None, total=len(self.RECORDS[category]))


@pytest.fixture
def lib(app: Any, client: TestClient, db: Session, music_dir: Any) -> Iterator[dict[str, Any]]:
    admin = complete_setup(client)
    r = admin.post(f"{API}/users", json={"username": "sam", "password": "sam-password-1", "display_name": "Sam",
                                         "roles": ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    r = admin.post(f"{API}/library/roots", json={"name": "Music", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    registry.register(_Library())
    _Library.RECORDS = {}
    try:
        yield {"admin": admin, "root_id": uuid.UUID(r.json()["id"]), "app": app}
    finally:
        registry.unregister("test_library")
        _Library.RECORDS = {}


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _artist(db: Session, name: str = "Band", mb: str | None = None) -> Artist:
    artist = Artist(
        name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=uuid.UUID(mb) if mb else None
    )
    db.add(artist)
    db.flush()
    return artist


def _album(db: Session, title: str, artist: Artist, **kw: Any) -> Album:
    album = Album(title=title, title_normalized=title.lower(), album_artist_id=artist.id, **kw)
    db.add(album)
    db.flush()
    return album


def _track(db: Session, lib: dict[str, Any], title: str, *, artist: Artist, album: Album | None = None,
           number: int | None = None, code: str | None = None, recording: str | None = None,
           duration_ms: int | None = 200_000, path: str | None = None, content: bytes | None = None,
           version: str | None = None, year: int | None = None) -> Track:  # fmt: skip
    from sonara.services.library.text import version_tags

    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None, disc_number=1,
                  track_number=number, isrc=code, duration_ms=duration_ms, available=True, release_year=year,
                  musicbrainz_recording_id=uuid.UUID(recording) if recording else None,
                  version_tags=version_tags(title), search_text=f"{title.lower()} {artist.name.lower()}")  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    audio = AudioFile(track_id=track.id, library_root_id=lib["root_id"], relative_path=path or f"{track.id}.flac",
                      size_bytes=8_000_000, mtime=utcnow(), codec="flac", container="flac", bitrate_kbps=900,
                      sample_rate_hz=44100, duration_ms=duration_ms, lossless=True, status="present",
                      content_hash=hashlib.sha256(content).digest() if content else None)  # fmt: skip
    db.add(audio)
    db.flush()
    track.primary_audio_file_id = audio.id
    if version:
        db.add(RecordingVersionAssignment(track_id=track.id, version_slug=version, status="confirmed", origin="user",
                                          confidence=1.0))  # fmt: skip
    db.flush()
    return track


def _source(db: Session, admin: User, name: str = "Old server") -> MigrationSource:
    return sources.create(db, admin, adapter="test_library", name=name)


def _job(db: Session, admin: User, source: MigrationSource, categories: tuple[str, ...] = ("library",), *,
         matching: dict[str, Any] | None = None, metadata_policy: dict[str, Any] | None = None) -> MigrationJob:  # fmt: skip
    plan = plans.create(db, admin, source_id=source.id, categories={c: {"enabled": True} for c in categories},
                        matching=matching, metadata_policy=metadata_policy)  # fmt: skip
    return engine.create_job(db, plan, admin)


def _ctx(
    db: Session, job: MigrationJob, category: str, *, user_id: uuid.UUID | None = None
) -> engine.StageContext:
    rows = engine._ensure_stages(db, job, [category])
    apply_row = next(r for r in rows if r.category == category and r.stage == "apply")
    source = db.get(MigrationSource, job.source_id)
    plan = db.get(MigrationPlan, job.plan_id)
    assert source is not None and plan is not None
    cfg = migration_settings(db)
    return engine.StageContext(db=db, job=job, stage=apply_row, source=source, plan=plan,
                               adapter=registry.get(source.adapter, db),
                               adapter_ctx=AdapterContext(db=db, source=source, settings=cfg), category=category,
                               options=plans.options(plan, category),
                               scope=engine.UserScope("", user_id or job.owner_id), settings=cfg)  # fmt: skip


def _run(ctx: engine.StageContext, handler_category: str, records: list[TrackRecord]) -> engine.BatchResult:
    handler = engine.handler_for(handler_category)
    assert handler is not None and handler.match is not None
    return handler.apply(ctx, handler.match(ctx, records))


def _rec(source_id: str, title: str, artists: list[str] | None = None, **kw: Any) -> TrackRecord:
    return TrackRecord(
        source_id=source_id, title=title, artists=artists if artists is not None else ["Band"], **kw
    )


def _count(db: Session, model: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


# --- exact and verified matches -------------------------------------------------------------------------------------


def test_exact_matches_by_path_and_checksum(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _user(db)
    band = _artist(db)
    by_path = _track(db, lib, "First", artist=band, path="Band/First.flac")
    by_sum = _track(db, lib, "Second", artist=band, content=b"second-audio")
    source = _source(db, admin)
    records = [_rec("1", "Renamed At The Source", path="/srv/music/Band/First.flac"),
               _rec("2", "Second", checksum="sha256:" + hashlib.sha256(b"second-audio").hexdigest()),
               _rec("3", "Nowhere", artists=["Nobody"], path="/elsewhere/x.flac")]  # fmt: skip

    # without a path mapping for the source, its paths can't be used: honestly unmatched, never guessed
    found = identity.resolve(db, source, records)
    assert [r.state for r in found] == ["unmatched", "exact", "unmatched"]
    assert found[0].track_id is None

    def map_many(db_: Session, source_: MigrationSource, items: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for p in items:
            out[p] = (paths.MappedPath(lib["root_id"], p.removeprefix("/srv/music/"), Path(p))
                      if p.startswith("/srv/music/") else None)  # fmt: skip
        return out

    monkeypatch.setattr(paths, "map_many", map_many)
    found = identity.resolve(db, source, records)
    assert [(r.state, r.method, r.track_id) for r in found[:2]] == [("exact", "path", by_path.id),
                                                                     ("exact", "checksum", by_sum.id)]  # fmt: skip
    assert found[0].usable() and found[1].usable() and not found[2].usable()
    rows = mappings.get_many(db, source.id, "track", ["1", "2", "3"])
    assert {k: (m.state, m.dest_id) for k, m in rows.items()} == {
        "1": ("exact", by_path.id),
        "2": ("exact", by_sum.id),
        "3": ("unmatched", None),
    }
    assert "path" not in str(rows["1"].details)  # a mapping's snapshot never keeps the source's paths


def test_verified_by_identifiers_and_global_ids_kept_only_for_global_providers(
    lib: dict[str, Any], db: Session
) -> None:
    admin = _user(db)
    band = _artist(db)
    by_mbid = _track(db, lib, "Alpha", artist=band, recording=mbid(1))
    by_isrc = _track(db, lib, "Beta", artist=band, code=isrc(2))
    by_spotify = _track(db, lib, "Gamma", artist=band)
    db.add(
        TrackExternalId(provider="spotify", external_id="sp-gamma", track_id=by_spotify.id, source="import")
    )
    source = _source(db, admin)
    job = _job(db, admin, source)
    records = [_rec("plex-1", "Alpha (2011 Remaster)", musicbrainz_recording_id=mbid(1)),
               _rec("plex-2", "Beta", isrc=isrc(2).lower(), provider_ids={"deezer": "dz-2", "plex": "rk-2"}),
               _rec("plex-3", "Gamma", provider_ids={"spotify": "sp-gamma"})]  # fmt: skip
    found = identity.resolve(db, source, records, job=job)
    assert [(r.state, r.method, r.track_id) for r in found] == [
        ("verified", "mbid", by_mbid.id),
        ("verified", "isrc", by_isrc.id),
        ("verified", "provider_id", by_spotify.id),
    ]
    links = {(r.provider, r.external_id): r.track_id for r in db.scalars(select(TrackExternalId))}
    # Deezer is a global id: kept for the matched track; the server's own ids live only in mappings (MD8)
    assert links[("deezer", "dz-2")] == by_isrc.id and not any(p == "plex" for p, _ in links)
    created = list(db.scalars(select(MigrationJournalEntry.target_id).where(
        MigrationJournalEntry.target_table == "track_external_ids")))  # fmt: skip
    assert created == ["deezer:dz-2"]


def test_derivatives_carrying_the_originals_isrc_are_conflicting(lib: dict[str, Any], db: Session) -> None:
    admin = _user(db)
    band = _artist(db)
    original = _track(db, lib, "Song", artist=band, code=isrc(7))
    source = _source(db, admin)
    records = [_rec("n", "Song (Nightcore)", isrc=isrc(7)), _rec("c", "Song (Acoustic Cover)", isrc=isrc(7)),
               _rec("l", "Song (Live)", isrc=isrc(7)), _rec("o", "Song", isrc=isrc(7)),
               _rec("t", "Song (Live at Wembley)")]  # fmt: skip
    found = {r.source_key: r for r in identity.resolve(db, source, records)}
    for key in ("n", "c", "l"):
        assert found[key].state == "conflicting" and found[key].track_id is None, key
        assert not found[key].usable() and "another version" in (found[key].reason or "")
    assert (found["o"].state, found["o"].track_id) == ("verified", original.id)
    # by title alone a live recording is never the song
    assert found["t"].track_id is None and found["t"].state in ("unmatched", "possible")

    # the other way round: a nightcore edit in the library (assigned) never stands in for the song
    edit = _track(db, lib, "Other", artist=band, code=isrc(8), version="nightcore")
    other = identity.resolve(db, source, [_rec("x", "Other", isrc=isrc(8))])[0]
    assert other.state == "conflicting" and other.track_id is None
    assert other.candidates and other.candidates[0]["track_id"] == str(edit.id)


def test_ambiguous_candidates_go_to_review_and_a_clear_one_is_high(lib: dict[str, Any], db: Session) -> None:
    admin = _user(db)
    band = _artist(db, "The Band")
    _track(db, lib, "Twin", artist=band, album=_album(db, "One", band))
    _track(db, lib, "Twin", artist=band, album=_album(db, "Two", band))
    single = _track(db, lib, "Unique Song", artist=band)
    source = _source(db, admin)
    twin, unique = identity.resolve(
        db,
        source,
        [
            _rec("a", "Twin", ["The Band"], duration_ms=200_000),
            _rec("b", "Unique Song", ["The Band"], duration_ms=201_000),
        ],
    )
    assert twin.state == "review" and twin.track_id is None and len(twin.candidates) == 2
    assert (unique.state, unique.track_id, unique.method) == ("high", single.id, "metadata")


# --- decisions, scoping, scale ------------------------------------------------------------------------------------


def test_sticky_decisions_survive_later_runs(lib: dict[str, Any], db: Session) -> None:
    admin = _user(db)
    band = _artist(db)
    first = _track(db, lib, "Tune", artist=band, code=isrc(1))
    chosen = _track(db, lib, "Tune (Album Version)", artist=band)
    other = _track(db, lib, "Other Tune", artist=band, code=isrc(3))
    source = _source(db, admin)
    records = [_rec("1", "Tune", isrc=isrc(1)), _rec("3", "Other Tune", isrc=isrc(3))]
    assert [r.track_id for r in identity.resolve(db, source, records)] == [first.id, other.id]
    m1, m3 = (mappings.get(db, source.id, "track", k) for k in ("1", "3"))
    assert m1 is not None and m3 is not None
    mappings.decide(db, m1, "confirmed", by=admin, dest_type="track", dest_id=chosen.id)
    mappings.decide(db, m3, "rejected", by=admin)
    again = identity.resolve(db, source, records)
    assert (again[0].state, again[0].track_id, again[0].method) == ("verified", chosen.id, "manual")
    assert (again[1].state, again[1].track_id) == ("rejected", None)
    db.refresh(m1)
    assert (m1.decision, m1.dest_id) == ("confirmed", chosen.id)


def test_source_ids_are_scoped_to_their_source(lib: dict[str, Any], db: Session) -> None:
    admin = _user(db)
    band = _artist(db)
    a = _track(db, lib, "From A", artist=band, code=isrc(11))
    b = _track(db, lib, "From B", artist=band, code=isrc(12))
    one, two = _source(db, admin, "Server one"), _source(db, admin, "Server two")
    assert identity.resolve(db, one, [_rec("42", "From A", isrc=isrc(11))])[0].track_id == a.id
    assert identity.resolve(db, two, [_rec("42", "From B", isrc=isrc(12))])[0].track_id == b.id
    assert identity.resolve(db, one, [_rec("42", "From A", isrc=isrc(11))])[0].track_id == a.id
    rows = list(
        db.scalars(select(MigrationSourceMapping).where(MigrationSourceMapping.source_entity_id == "42"))
    )
    assert {(m.source_id, m.dest_id) for m in rows} == {(one.id, a.id), (two.id, b.id)}


def test_nothing_is_silently_truncated_past_3000(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.collections import matching as cmatch

    admin = _user(db)
    band = _artist(db, "Rare Artist")
    by_title = _track(db, lib, "Needle In The Haystack", artist=band)
    by_code = _track(db, lib, "Coded", artist=band, code=isrc(99))
    source = _source(db, admin)
    records = [_rec(str(n), "", ["Nobody"]) for n in range(3100)]
    records[3050] = _rec("3050", "Needle In The Haystack", ["Rare Artist"], duration_ms=200_000)
    records[3099] = _rec("3099", "Coded", ["Rare Artist"], isrc=isrc(99))
    found = identity.resolve(db, source, records, write_mappings=False)
    assert len(found) == 3100 and [r.source_key for r in found] == [r.source_id for r in records]
    assert (found[3050].state, found[3050].track_id) == ("high", by_title.id)
    assert found[3099].track_id == by_code.id

    # a matcher batch that couldn't score everything says so instead of calling it "not found"
    monkeypatch.setattr(cmatch, "MAX_SCORED", 1)
    few = identity.resolve(db, source, [_rec("a", "Needle In The Haystack", ["Rare Artist"], duration_ms=200_000),
                                        _rec("b", "Something Else", ["Rare Artist"])], write_mappings=False)  # fmt: skip
    assert few[0].track_id == by_title.id
    assert (few[1].state, few[1].reason) == ("unmatched", "Not compared with the library in this batch.")


def test_repeated_runs_create_nothing_new(lib: dict[str, Any], db: Session) -> None:
    admin = _user(db)
    band = _artist(db, "Nova", mb=mbid(500))
    album = _album(db, "Night", band)
    _track(db, lib, "Known", artist=band, album=album, code=isrc(21))
    source = _source(db, admin)
    job = _job(db, admin, source, matching={"review_unmatched": True})
    records = [_rec("1", "Known", ["Nova"], album="Night", isrc=isrc(21), provider_ids={"tidal": "t-1"}),
               _rec("2", "Missing Song", ["Nova"], album="Night"),
               _rec("3", "Missing Song (Live)", ["Nova"], album="Night")]  # fmt: skip
    ctx = _ctx(db, job, "library")
    first = _run(ctx, "library", records)
    assert (first.matched, first.skipped) == (1, 2) and first.review == 2

    def counts() -> tuple[int, ...]:
        return (_count(db, MigrationSourceMapping), _count(db, ExternalRecording), _count(db, MigrationReviewItem),
                _count(db, TrackExternalId), _count(db, Track), _count(db, Artist), _count(db, Album))  # fmt: skip

    before = counts()
    second = _run(_ctx(db, job, "library"), "library", records)
    assert counts() == before and (second.matched, second.skipped) == (1, 2)
    # the two missing recordings are two references (a live recording isn't the song), never library tracks
    refs = {
        m.source_entity_id: m.external_recording_id
        for m in mappings.get_many(db, source.id, "track", ["2", "3"]).values()
    }
    assert refs["2"] and refs["3"] and refs["2"] != refs["3"]


def test_artists_same_name_various_and_featured(lib: dict[str, Any], db: Session) -> None:
    admin = _user(db)
    nova_a = _artist(db, "Nova", mb=mbid(601))
    nova_b = _artist(db, "Nova")
    guest = _artist(db, "Guest")
    owned = _track(db, lib, "B Side", artist=nova_b, code=isrc(31))
    source = _source(db, admin)
    job = _job(db, admin, source)
    records = [_rec("1", "A Side", ["Nova"], musicbrainz_artist_ids=[mbid(601)]),
               _rec("2", "B Side", ["Nova", "Guest"], isrc=isrc(31), extra={"artist_ids": ["n-b", "g-1"]}),
               _rec("3", "Unknown Song", ["Nova"]),
               _rec("4", "Compilation Track", ["Guest"], album="Hits", album_artist="Various Artists"),
               _rec("5", "Another", ["Various Artists"])]  # fmt: skip
    _run(_ctx(db, job, "library"), "library", records)
    artists = {m.source_entity_id: m for m in db.scalars(select(MigrationSourceMapping).where(
        MigrationSourceMapping.entity_type == "artist"))}  # fmt: skip
    assert (artists[f"mbart:{mbid(601)}"].state, artists[f"mbart:{mbid(601)}"].dest_id) == (
        "verified",
        nova_a.id,
    )
    assert (artists["id:n-b"].state, artists["id:n-b"].dest_id) == (
        "high",
        nova_b.id,
    )  # the matched track credits her
    assert (artists["id:g-1"].dest_id, artists["name:guest"].dest_id) == (
        guest.id,
        guest.id,
    )  # featured: own mapping
    ambiguous = artists["name:nova"]
    assert ambiguous.state == "review" and ambiguous.dest_id is None  # same name, nothing tells them apart
    review = db.scalar(select(MigrationReviewItem).where(MigrationReviewItem.kind == "ambiguous_artist"))
    assert review is not None and sorted(review.payload["artist_ids"]) == sorted(
        [str(nova_a.id), str(nova_b.id)]
    )
    # what tells them apart, by name (never bare ids)
    assert {c["dest_id"] for c in review.payload["candidates"]} == {str(nova_a.id), str(nova_b.id)}
    assert all(c["title"] and c["dest_type"] == "artist" for c in review.payload["candidates"])
    assert not any("various" in k for k in artists)  # Various Artists is no one to map
    assert _count(db, Artist) == 3 and owned.id  # nothing created


# --- references and the indexed resolver -----------------------------------------------------------------------------


def test_reference_recordings_are_version_aware(lib: dict[str, Any], db: Session) -> None:
    from sonara.providers.catalog.base import ExternalTrack

    song = references.reference_recording(db, _rec("1", "Song", ["Band"], isrc=isrc(41)))
    live = references.reference_recording(db, _rec("2", "Song (Live)", ["Band"]))
    nightcore = references.reference_recording(db, _rec("3", "Song (Nightcore)", ["Band"], isrc=isrc(41)))
    assert len({song, live, nightcore}) == 3
    assert references.reference_recording(db, _rec("9", "Song", ["Band"])) == song
    assert references.reference_recording(db, _rec("8", "Song (Live)", ["Band"])) == live
    # a provider's "Song (Live)" joins the live row, never the song (MD9)
    row = ext_engine.upsert_recording(db, ExternalTrack("deezer", "dz-live", "Song (Live)", artists=["Band"]))
    assert row.id == live
    assert db.get(ExternalRecordingIdentifier, ("deezer", "dz-live")) is not None
    assert _count(db, Track) == 0  # never a bare track (prune_orphans would delete it)


def _backlog(db: Session, user: User, n: int) -> None:
    """``n`` open wishlist entries, each for its own recording (bulk: a migrated backlog)."""
    recs = [{"id": uuid.uuid4(), "title": f"Backlog {i}", "artists": ["Someone"], "title_key": f"backlog {i}",
             "artist_key": "someone", "isrc": f"QZBAK{i:07d}"} for i in range(n)]  # fmt: skip
    db.execute(insert(ExternalRecording), recs)
    db.execute(insert(WishlistItem), [{"id": uuid.uuid4(), "user_id": user.id, "recording_id": r["id"],
                                       "title": r["title"], "artists": r["artists"], "isrc": r["isrc"],
                                       "status": "interested", "origin": "migration",
                                       "title_key": r["title_key"]} for r in recs])  # fmt: skip
    db.flush()


def test_indexed_resolver_fills_a_slot_and_a_wishlist_entry_from_a_10k_backlog(
    lib: dict[str, Any], db: Session
) -> None:
    admin = _user(db)
    _backlog(db, admin, 10_000)
    wanted = ExternalRecording(title="Arrival", artists=["Band"], title_key="arrival", artist_key="band",
                                          isrc=isrc(51))  # fmt: skip
    titled = ExternalRecording(title="Typed In", artists=["Band"], title_key="typed in", artist_key="band")
    db.add_all([wanted, titled])
    db.flush()
    item = WishlistItem(user_id=admin.id, recording_id=wanted.id, title="Arrival", artists=["Band"], isrc=isrc(51),
                        origin="migration")  # fmt: skip
    typed = WishlistItem(user_id=admin.id, title="Typed In", artists=["Band"], origin="manual")  # no key yet
    playlist = Playlist(owner_id=admin.id, name="Migrated", position="a0")
    db.add_all([item, typed, playlist])
    db.flush()
    slot = PlaylistEntry(
        playlist_id=playlist.id, position="a0", external_recording_id=wanted.id, title_snapshot="Arrival"
    )
    db.add(slot)
    db.flush()
    band = _artist(db)
    nightcore = _track(db, lib, "Arrival (Nightcore)", artist=band, code=isrc(51))
    statements: list[str] = []

    def count(*args: Any) -> None:
        statements.append(str(args[2])[:80])

    conn = db.connection()
    event.listen(conn, "before_cursor_execute", count)
    try:
        started = time.monotonic()
        assert (
            wishlist.on_tracks_added(db, [nightcore.id]) == 0
        )  # the original's ISRC on a nightcore edit: no
        arrival = _track(db, lib, "Arrival", artist=band, code=isrc(51))
        typed_in = _track(db, lib, "Typed In", artist=band)
        statements.clear()
        assert wishlist.on_tracks_added(db, [arrival.id, typed_in.id]) == 2
        elapsed = time.monotonic() - started
    finally:
        event.remove(conn, "before_cursor_execute", count)
    db.refresh(item)
    db.refresh(typed)
    db.refresh(slot)
    assert (item.status, item.track_id, typed.status, typed.track_id) == (
        "added",
        arrival.id,
        "added",
        typed_in.id,
    )
    assert slot.track_id == arrival.id
    assert elapsed < 10 and len(statements) < 120, (elapsed, len(statements))  # indexed: no backlog scan
    assert (
        db.scalar(select(func.count()).select_from(WishlistItem).where(WishlistItem.status == "added")) == 2
    )


def test_scheduled_resolver_picks_up_tracks_added_since_its_last_pass(
    lib: dict[str, Any], db: Session
) -> None:
    admin = _user(db)
    rec = ExternalRecording(
        title="Later", artists=["Band"], title_key="later", artist_key="band", isrc=isrc(61)
    )
    db.add(rec)
    db.flush()
    item = WishlistItem(user_id=admin.id, recording_id=rec.id, title="Later", artists=["Band"], isrc=isrc(61))
    db.add(item)
    db.flush()
    assert wishlist.resolve_recent(db) == (0, 0)  # the first pass only notes when it ran
    _track(db, lib, "Later", artist=_artist(db), code=isrc(61))
    assert wishlist.resolve_recent(db) == (1, 0)
    db.refresh(item)
    assert item.status == "added"


def test_references_reconcile_slots_history_and_mappings(lib: dict[str, Any], db: Session) -> None:
    admin = _user(db)
    source = _source(db, admin)
    job = _job(db, admin, source)
    found = identity.resolve(db, source, [_rec("77", "Comes Later", ["Band"], isrc=isrc(71))], job=job,
                             references=True)[0]  # fmt: skip
    assert found.state == "unmatched" and found.external_recording_id is not None
    ref = found.external_recording_id
    playlist = Playlist(owner_id=admin.id, name="Old", position="a0")
    db.add(playlist)
    db.flush()
    slot = PlaylistEntry(playlist_id=playlist.id, position="a0", external_recording_id=ref)
    played = ListeningEvent(user_id=admin.id, client_event_id="mig-1", started_at=utcnow(), played_ms=1000,
                            migration_source_id=source.id, external_recording_id=ref)  # fmt: skip
    db.add_all([slot, played])
    db.flush()
    assert references.reconcile(db) == 0
    track = _track(db, lib, "Comes Later", artist=_artist(db), code=isrc(71))
    assert references.reconcile(db) >= 3  # the slot, the listen and the mapping
    db.refresh(slot)
    db.refresh(played)
    mapping = mappings.get(db, source.id, "track", "77")
    assert slot.track_id == track.id and played.track_id == track.id
    assert mapping is not None and (mapping.state, mapping.dest_id) == ("high", track.id)


def test_history_links_a_single_uncorroborated_close_match_at_the_end_of_the_import(
    lib: dict[str, Any], db: Session
) -> None:
    """A streaming history names no lengths, so a play of a library recording is a close match nothing corroborates
    (``review``): its reference recording is that track by the catalog's same-version resolution, so the plays are
    linked when the person's pass ends rather than when the track is next added; the mapping stays in review. A song
    the library has twice stays unmatched."""
    from datetime import timedelta

    from sonara.services.migrate import history
    from sonara.services.migrate.records import ListenRecord

    admin = _user(db)
    band = _artist(db, "Aurora Fields")
    lanterns = _album(db, "Lanterns", band)
    glasshouse = _track(db, lib, "Glasshouse", artist=band, album=lanterns, number=1)
    _track(db, lib, "Twin", artist=band, album=lanterns, number=2)
    _track(db, lib, "Twin", artist=band, album=_album(db, "Elsewhere", band), number=1)
    source = _source(db, admin)
    job = _job(db, admin, source, ("history",))
    ctx = _ctx(db, job, "history")
    at = utcnow().replace(microsecond=0) - timedelta(days=400)
    plays = [("Glasshouse", "Lanterns"), ("Glasshouse", "Lanterns"), ("Twin", None)]
    records = [ListenRecord(source_event_id=f"play-{n}", started_at=at + timedelta(days=n), played_ms=180_000,
                            track=TrackRecord(source_id=f"name:aurora fields|{title.lower()}", title=title,
                                              artists=["Aurora Fields"], album=album))
               for n, (title, album) in enumerate(plays)]  # fmt: skip
    result = history.write_listens(ctx, records)
    assert (result.imported, result.matched) == (3, 0)
    close = mappings.get(db, source.id, "track", "name:aurora fields|glasshouse")
    assert close is not None and (close.state, close.dest_id) == ("review", None)
    history.finish(ctx)
    events = list(db.scalars(select(ListeningEvent).where(ListeningEvent.migration_job_id == job.id)))
    linked = {e.external_recording_id: e.track_id for e in events}
    ref = db.get(
        ExternalRecording, next(e.external_recording_id for e in events if e.title_snapshot == "Glasshouse")
    )
    assert ref is not None and ref.local_track_id == glasshouse.id
    assert sorted((e.title_snapshot, e.track_id == glasshouse.id) for e in events) == [
        ("Glasshouse", True), ("Glasshouse", True), ("Twin", False)]  # fmt: skip
    assert next(e.track_id for e in events if e.title_snapshot == "Twin") is None and len(linked) == 2
    db.refresh(close)
    assert (close.state, close.dest_id) == ("review", None)


# --- corrections and duplicates -------------------------------------------------------------------------------------


def test_corrections_repoint_what_the_job_created(lib: dict[str, Any], db: Session) -> None:
    admin = _user(db)
    band = _artist(db)
    wrong = _track(db, lib, "Wrong", artist=band, code=isrc(81))
    right = _track(db, lib, "Right", artist=band)
    source = _source(db, admin)
    job = _job(db, admin, source)
    identity.resolve(db, source, [_rec("5", "Right", isrc=isrc(81))], job=job)
    mapping = mappings.get(db, source.id, "track", "5")
    assert mapping is not None and mapping.dest_id == wrong.id
    playlist = Playlist(owner_id=admin.id, name="P", position="a0")
    db.add(playlist)
    db.flush()
    entry = PlaylistEntry(playlist_id=playlist.id, position="a0", track_id=wrong.id)
    db.add_all([entry, Favorite(user_id=admin.id, entity_type="track", entity_id=wrong.id),
                UserRating(user_id=admin.id, track_id=wrong.id, rating=4),
                ImportedPlayStatistic(user_id=admin.id, source_id=source.id, source_key="5", track_id=wrong.id,
                                      play_count=9)])  # fmt: skip
    db.flush()
    for table, key in (("playlist_entries", entry.id), ("favorites", f"{admin.id}:track:{wrong.id}"),
                       ("user_ratings", f"{admin.id}:{wrong.id}")):  # fmt: skip
        db.add(MigrationJournalEntry(job_id=job.id, op="created", target_table=table, target_id=str(key)))
    db.flush()
    sam = _user(db, "sam")
    with pytest.raises(Forbidden):
        identity.correct(db, mapping, dest_type="track", dest_id=right.id, by=sam)
    identity.correct(db, mapping, dest_type="track", dest_id=right.id, by=admin)
    db.expire_all()
    assert (mapping.decision, mapping.dest_id, mapping.method) == ("confirmed", right.id, "manual")
    assert db.get(PlaylistEntry, entry.id).track_id == right.id  # type: ignore[union-attr]
    assert db.get(Favorite, (admin.id, "track", right.id)) is not None
    assert db.get(UserRating, (admin.id, right.id)) is not None
    assert db.scalar(select(ImportedPlayStatistic.track_id)) == right.id
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "migration.mapping_corrected"))
    assert audit is not None and audit.details["moved"]["playlist_entries"] == 1
    # the next run keeps the correction
    assert identity.resolve(db, source, [_rec("5", "Right", isrc=isrc(81))])[0].track_id == right.id


def test_duplicate_checks(lib: dict[str, Any], db: Session) -> None:
    admin = _user(db)
    band = _artist(db)
    track = _track(db, lib, "Dup", artist=band, content=b"dup-bytes")
    source = _source(db, admin)
    digest = "sha256:" + hashlib.sha256(b"dup-bytes").hexdigest()
    check = duplicates.check
    assert (
        check(db, kind="track", source_id=source.id, source_entity_id="t1", checksum=digest).reason
        == "checksum"
    )
    db.add(RecordingFingerprint(fingerprint=b"x", file_sha256=hashlib.sha256(b"old-file").digest(), track_id=track.id,
                                confidence=0.95))  # fmt: skip
    db.flush()
    old = "sha256:" + hashlib.sha256(b"old-file").hexdigest()
    assert (
        check(db, kind="track", source_id=source.id, source_entity_id="t2", checksum=old).reason
        == "fingerprint"
    )
    assert not check(db, kind="track", source_id=source.id, source_entity_id="t3").duplicate
    mappings.upsert(db, source.id, "favorite", "f1", dest_type="favorite", dest_id=track.id, state="exact")
    assert check(db, kind="favorite", source_id=source.id, source_entity_id="f1").reason == "mapping"
    db.add_all([Favorite(user_id=admin.id, entity_type="track", entity_id=track.id),
                UserRating(user_id=admin.id, track_id=track.id, rating=5)])  # fmt: skip
    db.flush()
    assert check(db, kind="favorite", source_id=source.id, source_entity_id="f2", user_id=admin.id,
                 track_id=track.id).reason == "favorite"  # fmt: skip
    assert check(db, kind="rating", source_id=source.id, source_entity_id="r1", user_id=admin.id,
                 track_id=track.id).reason == "rating"  # fmt: skip
    event_row = ListeningEvent(user_id=admin.id, track_id=track.id, client_event_id="e1", started_at=utcnow(),
                               played_ms=1)  # fmt: skip
    db.add(event_row)
    db.flush()
    db.add(ListeningEventSource(event_id=event_row.id, source_id=source.id, source_event_id="ev-1"))
    db.flush()
    assert check(db, kind="listen", source_id=source.id, source_entity_id="ev-1").existing_id == event_row.id
    assert duplicates.check_many(
        db, kind="listen", source_id=source.id, source_entity_ids=["ev-1", "ev-2"]
    ).keys() == {"ev-1"}
    playlist = Playlist(owner_id=admin.id, name="P", position="a0")
    db.add(playlist)
    db.flush()
    db.add(PlaylistEntry(playlist_id=playlist.id, position="a0", track_id=track.id))
    db.flush()
    kept = check(db, kind="playlist_entry", source_id=source.id, source_entity_id="p:1", playlist_id=playlist.id,
                 track_id=track.id)  # fmt: skip
    assert not kept.duplicate  # intentional duplicates in a playlist are kept
    assert check(db, kind="playlist_entry", source_id=source.id, source_entity_id="p:1", playlist_id=playlist.id,
                 track_id=track.id, dedupe=True).reason == "playlist_entry"  # fmt: skip


# --- preview and the whole category through the engine --------------------------------------------------------------


def test_estimate_writes_nothing_and_the_engine_runs_the_library_category(
    lib: dict[str, Any], db: Session
) -> None:
    admin = _user(db)
    band = _artist(db)
    _track(db, lib, "In Library", artist=band, code=isrc(91))
    source = _source(db, admin)
    records = [_rec("1", "In Library", isrc=isrc(91)), _rec("2", "In Library (Live)", isrc=isrc(91)),
               _rec("3", "Elsewhere", ["Nobody"])]  # fmt: skip
    counts = identity.estimate(db, source, records)
    assert counts == {
        "exact": 0,
        "verified": 1,
        "candidate": 0,
        "unmatched": 1,
        "conflicting": 1,
        "sampled": 3,
    }
    assert _count(db, MigrationSourceMapping) == 0 and _count(db, ExternalRecording) == 0

    _Library.RECORDS = {"library": records}
    job = _job(db, admin, source)
    db.commit()
    assert engine.run(job.id, worker_id="w1") == "ready"
    db.expire_all()
    job = db.get(MigrationJob, job.id)
    assert job is not None
    line = job.preview["categories"]["library"]
    assert (line["records"], line["matched"], line["conflicts"], line["unmatched"]) == (3, 1, 1, 1)
    assert _count(db, MigrationSourceMapping) == 0  # the preview wrote nothing
    engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint)
    db.commit()
    assert engine.run(job.id, worker_id="w1") == "completed_with_errors"  # a conflict waits for a person
    db.expire_all()
    assert _count(db, MigrationSourceMapping) >= 3
    assert db.scalar(select(MigrationReviewItem.kind)) == "incorrect_version"


# --- metadata policies ----------------------------------------------------------------------------------------------


def _meta_setup(
    db: Session, lib: dict[str, Any], policy: dict[str, Any]
) -> tuple[engine.StageContext, Track, User]:
    admin = _user(db)
    band = _artist(db)
    track = _track(db, lib, "Old Title", artist=band, code=isrc(101), number=3)
    source = _source(db, admin)
    job = _job(db, admin, source, ("metadata",), metadata_policy=policy)
    return _ctx(db, job, "metadata"), track, admin


def _meta_record(title: str = "New Title", **kw: Any) -> TrackRecord:
    values: dict[str, Any] = {"isrc": isrc(101), "year": 1999, "track_number": 4, "genres": ["Synthpop"]} | kw
    return _rec("m1", title, **values)


def test_metadata_preserve_keeps_everything_and_remembers_the_source(
    lib: dict[str, Any], db: Session
) -> None:
    ctx, track, _ = _meta_setup(db, lib, {"mode": "preserve"})
    result = _run(ctx, "metadata", [_meta_record()])
    db.refresh(track)
    assert (track.title, track.release_year, track.track_number) == ("Old Title", None, 3)
    row = db.get(TrackSource, (track.id, metadata.source_name("test_library")))
    assert row is not None and row.verified is False
    assert row.values["candidates"]["title"] == "New Title" and "title" not in row.values
    assert result.skipped == 1 and result.merged == 0


def test_metadata_fill_missing_and_prefer_source(lib: dict[str, Any], db: Session) -> None:
    ctx, track, _ = _meta_setup(
        db, lib, {"mode": "fill_missing", "fields": {"track_number": "prefer_source"}}
    )
    result = _run(ctx, "metadata", [_meta_record()])
    db.refresh(track)
    assert (track.title, track.release_year, track.track_number) == ("Old Title", 1999, 4)
    assert result.merged == 1
    locks = set(db.scalars(select(MetadataLock.field).where(MetadataLock.entity_id == track.id)))
    assert locks == {"track_number"}  # only what the source wins is locked (scans keep it)
    assert track.field_sources["year"] == metadata.source_name("test_library")
    # a later sync may update what this migration set (its lock isn't a person's edit)
    _run(ctx, "metadata", [_meta_record(track_number=5)])
    db.refresh(track)
    assert track.track_number == 5


def test_metadata_locks_win_unless_overridden_and_ask_makes_review_items(
    lib: dict[str, Any], db: Session
) -> None:
    from sonara.services.library.catalog import CatalogCache
    from sonara.services.metadata import editor, history

    ctx, track, admin = _meta_setup(db, lib, {"mode": "prefer_source"})
    change_set = history.new_change_set(db, admin, action="edit", entity_type="track")
    editor.edit_track(db, admin, track, {"title": "My Title"}, change_set=change_set, cache=CatalogCache())
    _run(ctx, "metadata", [_meta_record()])
    db.refresh(track)
    assert (track.title, track.release_year) == ("My Title", 1999)  # the person's edit stays
    assert ctx.plan is not None
    ctx.plan.metadata_policy = {"mode": "prefer_source", "fields": {}, "override_locks": ["title"]}
    _run(ctx, "metadata", [_meta_record()])
    db.refresh(track)
    assert track.title == "New Title"

    # "ask" never overwrites: a differing value becomes a review item. The title is still the person's lock (the
    # override wrote through it once, it didn't hand the field over), so it isn't even offered.
    ctx.plan.metadata_policy = {"mode": "ask", "fields": {}}
    result = _run(ctx, "metadata", [_meta_record(title="Third Title", track_number=7)])
    item = db.scalar(select(MigrationReviewItem).where(MigrationReviewItem.kind == "metadata_conflict"))
    db.refresh(track)
    assert result.review == 1 and item is not None
    assert (track.title, track.track_number) == ("New Title", 4)
    assert item.payload["fields"]["track_number"] == {"current": 4, "source": 7}
    assert "title" not in item.payload["fields"]
    metadata.resolve_conflict(db, admin, track.id, "track_number", 7)
    db.refresh(track)
    assert track.track_number == 7


def test_metadata_rollback_undoes_and_keeps_later_edits(lib: dict[str, Any], db: Session) -> None:
    from sonara.services.library.catalog import CatalogCache
    from sonara.services.metadata import editor, history

    ctx, track, admin = _meta_setup(db, lib, {"mode": "prefer_source"})
    other = _track(db, lib, "Second Old", artist=_artist(db, "Other Band"), code=isrc(102))
    _run(ctx, "metadata", [_meta_record(), _rec("m2", "Second New", ["Other Band"], isrc=isrc(102))])
    db.refresh(track)
    db.refresh(other)
    assert (track.title, other.title) == ("New Title", "Second New")
    change_set = history.new_change_set(db, admin, action="edit", entity_type="track")
    editor.edit_track(
        db, admin, track, {"title": "Edited After"}, change_set=change_set, cache=CatalogCache()
    )
    entries = list(db.scalars(select(MigrationJournalEntry).where(MigrationJournalEntry.job_id == ctx.job.id)
                              .order_by(MigrationJournalEntry.created_at.desc())))  # fmt: skip
    handler = engine.handler_for("metadata")
    assert handler is not None and handler.rollback is not None
    preview = handler.rollback(db, ctx.job, entries, True)
    assert len(preview.kept_modified) == 1
    outcome = handler.rollback(db, ctx.job, entries, False)
    db.refresh(track)
    db.refresh(other)
    assert (track.title, other.title) == (
        "Edited After",
        "Second Old",
    )  # undone where nobody changed it since
    assert len(outcome.kept_modified) == 1
    assert db.get(TrackSource, (other.id, metadata.source_name("test_library"))) is None


def _png(size: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (size, size), (size % 255, 40, 90)).save(out, format="PNG")
    return out.getvalue()


def test_artwork_replaces_only_with_a_larger_image(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.library import artwork as artwork_service
    from sonara.services.metadata import history

    admin = _user(db)
    band = _artist(db)
    album = _album(db, "Covered", band)
    track = _track(db, lib, "On Album", artist=band, album=album, code=isrc(111))
    current = artwork_service.store_image(db, _png(300), source="embedded")
    album.artwork_id = current.id
    db.flush()
    source = _source(db, admin)
    job = _job(db, admin, source, ("artwork",))
    images = {"small": _png(200), "big": _png(600)}
    monkeypatch.setattr(metadata, "_image_bytes", lambda ctx, url: images[url.rsplit("/", 1)[-1]])
    ctx = _ctx(db, job, "artwork")
    result = _run(
        ctx, "artwork", [_rec("a1", "On Album", isrc=isrc(111), extra={"artwork_url": "/covers/small"})]
    )
    db.refresh(album)
    assert album.artwork_id == current.id and result.skipped == 1  # never a smaller cover over a bigger one
    result = _run(_ctx(db, job, "artwork"), "artwork",
                  [_rec("a1", "On Album", isrc=isrc(111), extra={"artwork_url": "/covers/big"})])  # fmt: skip
    db.refresh(album)
    art = db.get(Artwork, album.artwork_id)
    assert result.merged == 1 and art is not None and (art.width, art.source) == (600, "migration")
    assert "artwork" not in history.locked_fields(db, "album", album.id)  # not a person's edit
    assert track.id


def test_artwork_from_other_hosts_never_gets_the_sources_credentials(lib: dict[str, Any], db: Session,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    import httpx

    from sonara.services.migrate.http import MigrationHttp, NetworkPolicy

    admin = _user(db)
    source = _source(db, admin)
    source.base_url = "https://music.example.test"
    job = _job(db, admin, source, ("artwork",))
    ctx = _ctx(db, job, "artwork")
    ctx.adapter_ctx.http = MigrationHttp(
        NetworkPolicy(), base_url=source.base_url, headers={"X-Token": "secret"}
    )
    seen: list[tuple[str, dict[str, str]]] = []

    def request(self: MigrationHttp, method: str, url: str, **kw: Any) -> httpx.Response:
        seen.append((url, dict(self._headers)))
        return httpx.Response(200, content=b"img")

    monkeypatch.setattr(MigrationHttp, "request", request)
    assert metadata._image_bytes(ctx, "/library/1/thumb") == b"img"
    assert metadata._image_bytes(ctx, "https://cdn.other.test/a.jpg") == b"img"
    assert seen == [("/library/1/thumb", {"X-Token": "secret"}), ("https://cdn.other.test/a.jpg", {})]


# --- the wishlist category ------------------------------------------------------------------------------------------


def test_wishlist_entries_are_optional_idempotent_and_never_acquire(lib: dict[str, Any], db: Session,
                                                                    dispatched: list[Any]) -> None:  # fmt: skip
    admin = _user(db)
    band = _artist(db)
    _track(db, lib, "Owned", artist=band, code=isrc(121))
    source = _source(db, admin)
    job = _job(db, admin, source, ("wishlist",))
    records = [_rec("w1", "Owned", isrc=isrc(121)), _rec("w2", "Wanted"), _rec("w3", "Wanted (Live)")]
    ctx = _ctx(db, job, "wishlist")
    first = _run(ctx, "wishlist", records)
    assert (first.imported, first.matched) == (2, 1)
    items = list(db.scalars(select(WishlistItem)))
    assert {(i.title, i.origin, i.automatic, i.status) for i in items} == {
        ("Wanted", "migration", False, "interested"),
        ("Wanted (Live)", "migration", False, "interested"),
    }
    assert all(i.title_key for i in items)
    items[0].status = "dismissed"
    db.flush()
    again = _run(_ctx(db, job, "wishlist"), "wishlist", records)
    assert again.imported == 0 and again.duplicates_prevented == 2 and _count(db, WishlistItem) == 2
    db.refresh(items[0])
    assert items[0].status == "dismissed"  # never reopened
    assert not [name for name, _ in dispatched if name.startswith(("wishlist.find", "acquisition"))]
    entries = list(
        db.scalars(
            select(MigrationJournalEntry).where(MigrationJournalEntry.target_table == "discovery_wishlist")
        )
    )
    handler = engine.handler_for("wishlist")
    assert handler is not None and handler.rollback is not None
    outcome = handler.rollback(db, job, entries, False)
    assert (
        len(outcome.reverted) == 1 and len(outcome.kept_modified) == 1
    )  # the dismissed one was touched since
