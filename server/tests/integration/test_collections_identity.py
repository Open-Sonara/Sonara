"""Sonara Collections (Phase 35, B1 identity) with a database: the catalog (release groups, editions, tracklists, provider
references, grouping and linking owned albums), recording matching, album completeness against the edition's tracklist,
editions compared, discographies, requirements per collection kind, the scan job, the independent completeness
measures, match review, the albums list and smart playlist fields — the §51.53 scenarios of this area."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioFile,
    Collection,
    CollectionJob,
    CollectionRequirement,
    ExternalCatalogReference,
    MediaAssetLocation,
    RecordingMatch,
    RecordingVersionAssignment,
    ReleaseEdition,
    ReleaseEditionStats,
    ReleaseEditionTrack,
    ReleaseGroup,
    StorageLocation,
    StorageProvider,
    Track,
    TrackArtist,
    User,
)
from sonara.providers.catalog.base import ExternalCollection, ExternalTrack, Unavailable
from sonara.services.collections import catalog, completeness, jobs, matching, requirements
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
REL = uuid.UUID("4e304316-386d-3409-af2e-78857eec5cfe")
GROUP = uuid.UUID("b1392450-e666-3926-a536-22c65f834433")


def isrc(n: int, prefix: str = "GBAYE") -> str:
    return f"{prefix}06{n:05d}"


def mbrec(n: int, base: int = 1) -> str:
    return f"{base:08d}-0000-4000-8000-{n:012d}"


@pytest.fixture
def lib(app: Any, client: TestClient, db: Session, music_dir: Any) -> dict[str, Any]:
    admin = complete_setup(client)
    for name, role in (("sam", "user"), ("kid", "restricted")):
        r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                             "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
    r = admin.post(f"{API}/library/roots", json={"name": "Music", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    return {"admin": admin, "root_id": uuid.UUID(r.json()["id"]), "app": app}


@pytest.fixture
def hooks_seen(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services import hooks

    seen: list[tuple[str, dict[str, Any]]] = []

    def capture(db: Session, event_type: str, payload: dict[str, Any], *, user_id: Any = None) -> int:
        seen.append((event_type, payload))
        return 0

    monkeypatch.setattr(hooks, "emit", capture)
    return seen


class FakeCatalog:
    """A catalog provider answering from memory (or failing)."""

    id = "musicbrainz"

    def __init__(self) -> None:
        self.releases: dict[str, ExternalCollection] = {}
        self.groups: dict[str, ExternalCollection] = {}
        self.discography: dict[str, list[ExternalCollection]] = {}
        self.fail = False
        self.calls: list[str] = []

    def supports(self, capability: Any) -> bool:
        return True

    def get_release(self, release_id: str) -> ExternalCollection:
        self.calls.append(f"release:{release_id}")
        if self.fail:
            raise Unavailable("MusicBrainz is busy (HTTP 503); will retry later")
        return self.releases[release_id]

    def get_release_group(self, group_id: str) -> ExternalCollection:
        self.calls.append(f"group:{group_id}")
        if self.fail:
            raise Unavailable("busy")
        return self.groups[group_id]

    def get_artist_discography(self, artist_id: str, *, release_types: Any = None, limit: int = 100,
                               offset: int = 0) -> list[ExternalCollection]:  # fmt: skip
        self.calls.append(f"discography:{artist_id}:{offset}")
        if self.fail:
            raise Unavailable("busy")
        return self.discography.get(artist_id, [])[offset : offset + limit]


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> FakeCatalog:
    fake = FakeCatalog()
    monkeypatch.setattr(
        catalog, "_provider", lambda provider_id: fake if provider_id == "musicbrainz" else None
    )
    return fake


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    c = TestClient(app, base_url="http://testserver")
    c.__enter__()
    return c, login(c, name, f"{name}-password-1")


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


def _track(db: Session, lib: dict[str, Any], title: str, *, artist: Artist, album: Album | None = None, disc: int = 1,
           number: int | None = None, code: str | None = None, recording: str | None = None,
           duration_ms: int | None = 200_000, lossless: bool = False, available: bool = True) -> Track:  # fmt: skip
    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None, disc_number=disc,
                  track_number=number, isrc=code, duration_ms=duration_ms, available=available,
                  musicbrainz_recording_id=uuid.UUID(recording) if recording else None,
                  search_text=f"{title.lower()} {artist.name.lower()}")  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    audio = AudioFile(track_id=track.id, library_root_id=lib["root_id"], relative_path=f"{track.id}.flac",
                      size_bytes=30_000_000 if lossless else 8_000_000, mtime=utcnow(),
                      codec="flac" if lossless else "mp3", container="flac" if lossless else "mp3",
                      bitrate_kbps=900 if lossless else 320, sample_rate_hz=44100, bit_depth=16 if lossless else None,
                      duration_ms=duration_ms, lossless=lossless,
                      status="present" if available else "missing")  # fmt: skip
    db.add(audio)
    db.flush()
    track.primary_audio_file_id = audio.id
    db.flush()
    return track


def _release(rid: str, title: str, artist: str, tracks: list[tuple[int, int, str, str | None, str | None]], *,
             provider: str = "musicbrainz", group: str | None = None, barcode: str | None = None,
             status: str = "official", label: str | None = None, date: str = "2001-05-01") -> ExternalCollection:  # fmt: skip
    return ExternalCollection(
        provider, "album", rid, title, owner=artist, release_date=date, release_type="album", status=status,
        barcode=barcode, release_group_id=group, edition_label=label, total=len(tracks),
        tracks=[ExternalTrack(provider, recording or f"{rid}-{d}-{p}", name, artists=[artist], duration_ms=200_000,
                              isrc=code, disc_number=d, position=p, musicbrainz_recording_id=recording,
                              isrcs=[code] if code else [])
                for d, p, name, code, recording in tracks])  # fmt: skip


def _fifteen(db: Session, lib: dict[str, Any], owned: list[int]) -> tuple[Album, ReleaseEdition]:
    """§51.6's example: an album of fifteen tracks, the person owning ``owned`` (with their ISRCs)."""
    band = _artist(db)
    album = _album(db, "Fifteen", band, musicbrainz_release_id=REL, total_tracks=12)
    for n in owned:
        _track(db, lib, f"Song {n}", artist=band, album=album, number=n, code=isrc(n))
    found = _release(str(REL), "Fifteen", "Band", [(1, n, f"Song {n}", isrc(n), None) for n in range(1, 16)])
    edition = catalog.store_release(db, "musicbrainz", found)
    db.commit()
    return album, edition


# --- §51.6 album completeness ------------------------------------------------------------------------------------


def test_incomplete_album_lists_exactly_the_missing_tracks(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    album, edition = _fifteen(db, lib, [*range(1, 13), 15])
    assert edition.album_id == album.id and edition.catalog_state == "complete"
    body = admin.get(f"{API}/albums/{album.id}/completeness").json()
    # albums.total_tracks (12, from a tag) is never the expectation once the catalog tracklist is known (trap T7)
    assert (body["expected"], body["owned"], body["missing"], body["completion"]) == (15, 13, 2, 86.67)
    assert body["provisional"] is False and body["catalog_state"] == "complete"
    missing = admin.get(f"{API}/albums/{album.id}/missing").json()["items"]
    assert [(m["position"], m["title"], m["isrc"]) for m in missing] == [(13, "Song 13", isrc(13)),
                                                                         (14, "Song 14", isrc(14))]  # fmt: skip
    issues = {i["kind"]: i for i in body["issues"]}
    assert issues["missing_track"]["count"] == 2
    owned = [t for t in body["tracks"] if t["satisfaction"] == "owned"]
    assert len(owned) == 13 and all(
        t["match"]["state"] == "verified" and t["match"]["method"] == "isrc" for t in owned
    )


def test_complete_album_has_no_missing_requirements(
    lib: dict[str, Any], db: Session, hooks_seen: list[Any]
) -> None:
    admin: ApiClient = lib["admin"]
    album, edition = _fifteen(db, lib, list(range(1, 16)))
    body = admin.get(f"{API}/albums/{album.id}/completeness").json()
    assert (body["expected"], body["owned"], body["missing"], body["completion"]) == (15, 15, 0, 100.0)
    assert admin.get(f"{API}/albums/{album.id}/missing").json()["items"] == []
    assert not [i for i in body["issues"] if i["kind"].startswith("missing")]
    # the stored statistics: the first evaluation never emits a transition
    assert completeness.refresh_edition_stats(db) >= 1
    stats = db.scalar(select(ReleaseEditionStats).where(ReleaseEditionStats.album_id == album.id))
    assert stats is not None and (stats.expected, stats.owned, stats.missing, stats.dirty) == (
        15,
        15,
        0,
        False,
    )
    assert not [e for e, _ in hooks_seen if e.startswith("album.")]
    # a track leaves (its file and track are pruned): the album becomes incomplete, once
    gone = db.scalar(select(Track).where(Track.album_id == album.id, Track.track_number == 15))
    assert gone is not None
    db.delete(gone)
    completeness.mark_editions_dirty(db, [edition.id])
    completeness.refresh_edition_stats(db)
    db.commit()
    events = [(e, p) for e, p in hooks_seen if e.startswith("album.")]
    assert [e for e, _ in events] == ["album.incomplete"]
    assert events[0][1]["missing"] == 1 and events[0][1]["album_id"] == str(album.id)


def test_untagged_tracks_match_by_title_on_their_album_and_never_by_title_alone(
    lib: dict[str, Any], db: Session
) -> None:
    band = _artist(db)
    album = _album(db, "Words", band, musicbrainz_release_id=REL)
    _track(db, lib, "First Light", artist=band, album=album, number=1)
    _track(db, lib, "Second Wind", artist=band, album=album, number=2, duration_ms=None)
    stranger = _artist(db, "Somebody Else")
    _track(db, lib, "Third Eye", artist=stranger, number=3)  # same title elsewhere, another artist
    found = _release(str(REL), "Words", "Band", [(1, 1, "First Light", None, mbrec(1)), (1, 2, "Second Wind", None, mbrec(2)),
                                                 (1, 3, "Third Eye", None, mbrec(3))])  # fmt: skip
    edition = catalog.store_release(db, "musicbrainz", found)
    db.commit()
    evaluation = completeness.evaluate_edition(db, edition)
    states = {p.position: (p.satisfaction, p.match.state if p.match else None) for p in evaluation.positions}
    # same title, artist, length and position on the owned edition: high confidence (not verified)
    assert states[1] == ("owned", "high_confidence")
    # the same position corroborates a title without a length
    assert states[2] == ("owned", "high_confidence")
    # another artist's song of the same title never stands in
    assert states[3] == ("missing", None)


def test_a_cover_never_satisfies_the_original(lib: dict[str, Any], db: Session) -> None:
    band = _artist(db)
    album = _album(db, "Originals", band, musicbrainz_release_id=REL)
    cover = _track(db, lib, "Song", artist=band, album=album, number=1)
    db.add(RecordingVersionAssignment(track_id=cover.id, version_slug="cover", status="confirmed", origin="user",
                                      confidence=1.0))  # fmt: skip
    _track(db, lib, "Other (Live)", artist=band, album=album, number=2)
    found = _release(
        str(REL), "Originals", "Band", [(1, 1, "Song", None, mbrec(1)), (1, 2, "Other", None, mbrec(2))]
    )
    edition = catalog.store_release(db, "musicbrainz", found)
    db.commit()
    evaluation = completeness.evaluate_edition(db, edition)
    assert [p.satisfaction for p in evaluation.positions] == ["missing", "missing"]
    issues = {k: v for k, v in evaluation.issues.items() if v}
    assert {i["position"] for i in issues["wrong_version"]} == {
        1,
        2,
    }  # a cover and a live version where originals go
    assert matching.find(db, matching.edition_expected(db, edition)) == {}


def test_unavailable_storage_never_makes_an_owned_recording_missing(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    album, _ = _fifteen(db, lib, list(range(1, 16)))
    for track in db.scalars(select(Track).where(Track.album_id == album.id, Track.track_number <= 3)):
        track.available = False  # files moved, an unmounted disk, a remote outage
    db.commit()
    body = admin.get(f"{API}/albums/{album.id}/completeness").json()
    assert (body["owned"], body["missing"], body["playable"]) == (15, 0, 12)
    issues = {i["kind"]: i["count"] for i in body["issues"]}
    assert issues == {"unavailable": 3}


def test_restricted_people_get_counts_of_what_they_may_see(lib: dict[str, Any], db: Session) -> None:
    album, _ = _fifteen(db, lib, list(range(1, 16)))
    hidden = db.scalar(select(Track).where(Track.album_id == album.id, Track.track_number == 4))
    assert hidden is not None
    hidden.explicit = True
    kid = db.scalar(select(User).where(User.username == "kid"))
    assert kid is not None
    kid.restrictions = {"hide_explicit": True}
    completeness.refresh_edition_stats(db)
    db.commit()
    kid_c, kid_api = _as(lib["app"], "kid")
    try:
        body = kid_api.get(f"{API}/albums/{album.id}/completeness").json()
        assert (body["expected"], body["owned"], body["missing"]) == (15, 14, 1)  # stored stats would say 15
    finally:
        kid_c.__exit__(None, None, None)
    assert lib["admin"].get(f"{API}/albums/{album.id}/completeness").json()["owned"] == 15


def test_provisional_expectation_from_tags_and_unknown_for_multi_disc(
    lib: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = lib["admin"]
    band = _artist(db)
    single_disc = _album(db, "Tagged", band, total_tracks=5)
    for n in (1, 2, 4):
        _track(db, lib, f"T{n}", artist=band, album=single_disc, number=n)
    multi = _album(db, "Double", band, total_tracks=10, total_discs=2)
    _track(db, lib, "D1", artist=band, album=multi, number=1)
    db.commit()
    body = admin.get(f"{API}/albums/{single_disc.id}/completeness").json()
    assert (body["expected"], body["owned"], body["missing"], body["provisional"]) == (5, 3, 2, True)
    assert body["edition"] is None and body["can_fetch"] is False  # nothing written by reading
    assert [m["position"] for m in admin.get(f"{API}/albums/{single_disc.id}/missing").json()["items"]] == [
        3,
        5,
    ]
    body = admin.get(f"{API}/albums/{multi.id}/completeness").json()
    assert body["expected"] is None and body["completion"] is None and body["provisional"] is True  # trap T7
    assert body["owned"] == 1 and [t["title"] for t in body["extra_tracks"]] == ["D1"]
    assert db.scalar(select(func.count()).select_from(ReleaseEdition)) == 0


# --- §51.8 editions ----------------------------------------------------------------------------------------------


def _editions(db: Session, lib: dict[str, Any]) -> tuple[Album, ReleaseEdition, ReleaseEdition]:
    band = _artist(db)
    album = _album(db, "Album", band, musicbrainz_release_id=REL)
    for n in range(1, 11):
        _track(db, lib, f"Song {n}", artist=band, album=album, number=n, recording=mbrec(n))
    group = ExternalCollection("musicbrainz", "release_group", str(GROUP), "Album", owner="Band", release_type="album",
                               release_date="2001-05-01")  # fmt: skip
    catalog.store_release_group(db, "musicbrainz", group, artist_id=band.id)
    standard = catalog.store_release(db, "musicbrainz", _release(
        str(REL), "Album", "Band", [(1, n, f"Song {n}", None, mbrec(n)) for n in range(1, 11)], group=str(GROUP)))  # fmt: skip
    deluxe_id = "c3a7f6a1-9e0b-4bb3-9d3f-2b7f2d5d0d11"
    deluxe = catalog.store_release(db, "musicbrainz", _release(
        deluxe_id, "Album (Deluxe Edition)", "Band",
        [(1, n, f"Song {n}", None, mbrec(n)) for n in range(1, 11)] +
        [(2, n, f"Bonus {n}", None, mbrec(100 + n)) for n in range(1, 4)], group=str(GROUP), date="2011-05-01"))  # fmt: skip
    db.commit()
    return album, standard, deluxe


def test_standard_and_deluxe_editions_are_tracked_independently(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    album, standard, deluxe = _editions(db, lib)
    assert (
        standard.release_group_id == deluxe.release_group_id
        and album.release_group_id == standard.release_group_id
    )
    assert (
        deluxe.edition_label == "Deluxe Edition"
        and "deluxe" in deluxe.edition_kinds
        and deluxe.disc_count == 2
    )
    # the standard album isn't incomplete because the deluxe edition has more tracks (§51.8)
    body = admin.get(f"{API}/albums/{album.id}/completeness").json()
    assert (body["expected"], body["owned"], body["completion"]) == (10, 10, 100.0)
    deluxe_body = admin.get(f"{API}/release-editions/{deluxe.id}").json()
    assert (deluxe_body["stats"]["expected"], deluxe_body["stats"]["owned"]) == (13, 10)
    bonus = [t for t in deluxe_body["tracks"] if t["is_bonus"]]
    assert [(t["disc_number"], t["position"], t["satisfaction"]) for t in bonus] == [(2, 1, "missing"), (2, 2, "missing"),
                                                                                     (2, 3, "missing")]  # fmt: skip
    assert {i["kind"] for i in deluxe_body["issues"]} >= {"missing_bonus", "missing_disc"}
    editions = admin.get(f"{API}/albums/{album.id}/editions").json()
    assert editions["edition_id"] == str(standard.id) and len(editions["editions"]) == 2
    assert [e["this_album"] for e in editions["editions"]] == [True, False]
    summary = editions["comparison"]["summary"]
    assert (
        summary["shared"],
        summary["exclusive"],
        summary["bonus"],
        summary["owned"],
        summary["missing"],
    ) == (10, 3, 3, 10, 3)
    columns = editions["comparison"]["editions"]
    assert [c["extra_discs"] for c in columns] == [0, 1] and [c["exclusive"] for c in columns] == [0, 3]
    compare = admin.get(f"{API}/release-editions/compare", params={"ids": [str(standard.id), str(deluxe.id)]})
    assert compare.status_code == 200 and compare.json()["summary"]["shared"] == 10
    group = admin.get(f"{API}/release-groups/{standard.release_group_id}").json()
    assert group["default_edition_id"] == str(standard.id) and len(group["editions"]) == 2
    assert group["category"] == "studio"


def test_shared_recordings_satisfy_several_releases_without_duplicate_media(
    lib: dict[str, Any], db: Session
) -> None:
    album, standard, deluxe = _editions(db, lib)
    single = catalog.store_release(db, "musicbrainz", _release(
        "dddddddd-0000-4000-8000-000000000001", "Song 1", "Band", [(1, 1, "Song 1", None, mbrec(1))]))  # fmt: skip
    db.commit()
    owner = db.scalar(select(Track).where(Track.album_id == album.id, Track.track_number == 1))
    assert owner is not None
    for edition in (standard, deluxe, single):
        evaluation = completeness.evaluate_edition(db, edition)
        first = next(p for p in evaluation.positions if p.disc_number == 1 and p.position == 1)
        assert first.track_id == owner.id and first.satisfaction == "owned"
    # one track, one audio file: sharing a recording never copies media
    assert db.scalar(select(func.count()).select_from(AudioFile).where(AudioFile.track_id == owner.id)) == 1
    assert db.scalar(select(func.count()).select_from(Track)) == 10


def test_same_edition_from_two_providers_is_one_row(lib: dict[str, Any], db: Session) -> None:
    band = _artist(db)
    catalog.store_release(db, "musicbrainz", _release(str(REL), "Disc", "Band", [(1, 1, "One", isrc(1), mbrec(1))],
                                                      barcode="0724384960650"))  # fmt: skip
    deezer = catalog.store_release(db, "deezer", _release("302127", "Disc", "Band", [(1, 1, "One", isrc(1), None)],
                                                          provider="deezer", barcode="0724384960650"))  # fmt: skip
    db.commit()
    assert db.scalar(select(func.count()).select_from(ReleaseEdition)) == 1
    refs = {(r.provider, r.kind) for r in db.scalars(select(ExternalCatalogReference).where(
        ExternalCatalogReference.edition_id == deezer.id))}  # fmt: skip
    assert refs == {("musicbrainz", "release"), ("deezer", "release")}
    assert deezer.provenance["deezer"]["tracks"] == {"1:1": "302127-1-1"}
    del band


def test_provider_outage_keeps_the_last_verified_catalog(
    lib: dict[str, Any], db: Session, provider: FakeCatalog
) -> None:
    album, edition = _fifteen(db, lib, list(range(1, 14)))
    provider.fail = True
    assert catalog.fetch_release(db, edition, budget=catalog._Budget(10, 10)) is False
    db.commit()
    db.refresh(edition)
    assert edition.catalog_state == "complete"
    assert db.scalar(select(func.count()).select_from(ReleaseEditionTrack).where(
        ReleaseEditionTrack.edition_id == edition.id)) == 15  # fmt: skip
    ref = db.get(ExternalCatalogReference, ("musicbrainz", "release", str(REL)))
    assert ref is not None and ref.failures == 1 and "busy" in (ref.last_error or "") and ref.state == "ok"
    # a partial answer never removes verified positions
    partial = _release(str(REL), "Fifteen", "Band", [(1, n, f"Song {n}", isrc(n), None) for n in range(1, 6)])
    partial.total = 15
    catalog.store_release(db, "musicbrainz", partial)
    db.commit()
    assert db.scalar(select(func.count()).select_from(ReleaseEditionTrack).where(
        ReleaseEditionTrack.edition_id == edition.id)) == 15  # fmt: skip
    assert edition.catalog_state == "complete"
    body = lib["admin"].get(f"{API}/albums/{album.id}/completeness").json()
    assert (body["expected"], body["owned"]) == (15, 13)
    # the budget is respected: nothing is fetched without requests left
    provider.fail = False
    provider.calls.clear()
    assert catalog.fetch_release(db, edition, budget=catalog._Budget(0, 10)) is False and provider.calls == []


def test_refreshing_an_album_fetches_its_tracklist_into_the_provisional_edition(
    lib: dict[str, Any], db: Session, provider: FakeCatalog, dispatched: list[Any]
) -> None:
    admin: ApiClient = lib["admin"]
    band = _artist(db)
    album = _album(db, "Fifteen", band, musicbrainz_release_id=REL, total_tracks=15)
    for n in range(1, 14):
        _track(db, lib, f"Song {n}", artist=band, album=album, number=n, code=isrc(n))
    db.commit()
    provider.releases[str(REL)] = _release(str(REL), "Fifteen", "Band",
                                           [(1, n, f"Song {n}", isrc(n), mbrec(n)) for n in range(1, 16)])  # fmt: skip
    r = admin.post(f"{API}/albums/{album.id}/completeness/refresh")
    assert r.status_code == 202, r.text
    job_id = uuid.UUID(r.json()["job"]["id"])
    assert jobs.run(job_id) == "completed"
    db.expire_all()
    job = db.get(CollectionJob, job_id)
    assert (
        job is not None and job.result["catalog_fetched"] == 1 and job.result["catalog_state"] == "complete"
    )
    assert (
        db.scalar(select(func.count()).select_from(ReleaseEdition)) == 1
    )  # the provisional edition became it
    body = admin.get(f"{API}/albums/{album.id}/completeness").json()
    assert (body["expected"], body["owned"], body["catalog_state"]) == (15, 13, "complete")


# --- §51.7 discography -------------------------------------------------------------------------------------------


def test_large_discographies_paginate_and_filter(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    band = _artist(db)
    for n in range(120):
        kind = "single" if n % 3 == 0 else "album"
        catalog.store_release_group(db, "musicbrainz", ExternalCollection(
            "musicbrainz", "release_group", f"{n:08d}-0000-4000-8000-000000000000", f"Release {n:03d}",
            owner="Band", release_type=kind, secondary_types=["live"] if n == 5 else [],
            release_date=f"{1990 + n % 30}-01-01"), artist_id=band.id)  # fmt: skip
    owned = _album(db, "Own Album", band, release_year=1985)
    _track(db, lib, "Own Song", artist=band, album=owned, number=1)
    db.commit()
    seen: list[str] = []
    cursor = None
    for _ in range(5):
        page = admin.get(
            f"{API}/artists/{band.id}/discography",
            params={"limit": 50, **({"cursor": cursor} if cursor else {})},
        ).json()
        seen += [i["title"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 121 and len(set(seen)) == 121 and seen[0] == "Own Album"  # oldest first
    first = admin.get(f"{API}/artists/{band.id}/discography", params={"limit": 200}).json()
    assert (
        first["catalog_known"] is True
        and first["categories"]["single"] == 40
        and first["categories"]["live"] == 1
    )
    item = next(i for i in first["items"] if i["title"] == "Release 001")
    assert item["external"] is True and item["owned"] is None and item["category"] == "studio"
    own = next(i for i in first["items"] if i["title"] == "Own Album")
    assert own["external"] is False and own["album_id"] == str(owned.id)
    singles = admin.get(
        f"{API}/artists/{band.id}/discography", params={"release_type": "single", "limit": 200}
    ).json()
    assert len(singles["items"]) == 40 and all(i["category"] == "single" for i in singles["items"])
    mine = admin.get(
        f"{API}/artists/{band.id}/discography", params={"ownership": "missing", "limit": 200}
    ).json()
    assert len(mine["items"]) == 120
    year = admin.get(f"{API}/artists/{band.id}/discography", params={"year": 1985}).json()
    assert [i["title"] for i in year["items"]] == ["Own Album"]
    assert (
        admin.get(f"{API}/artists/{band.id}/discography", params={"release_type": "nope"}).status_code == 422
    )
    assert admin.get(f"{API}/artists/{uuid.uuid4()}/discography").status_code == 404


def test_discography_groups_owned_albums_with_catalog_groups(lib: dict[str, Any], db: Session) -> None:
    album, standard, _ = _editions(db, lib)
    completeness.refresh_edition_stats(db)
    db.commit()
    body = lib["admin"].get(f"{API}/artists/{album.album_artist_id}/discography").json()
    assert len(body["items"]) == 1  # the owned album is its group's edition, not a second entry
    item = body["items"][0]
    assert (item["album_id"], item["edition_id"], item["editions"], item["owned_editions"]) == (
        str(album.id), str(standard.id), 2, 1)  # fmt: skip
    assert (item["expected"], item["owned"], item["completion"], item["external"]) == (10, 10, 100.0, False)
    assert lib["admin"].get(f"{API}/artists/{album.album_artist_id}/discography",
                            params={"completion": "complete"}).json()["items"][0]["title"] == "Album"  # fmt: skip


# --- requirements, scans and the independent measures ------------------------------------------------------------


def _artist_collection(
    lib: dict[str, Any], db: Session, provider: FakeCatalog
) -> tuple[str, Artist, Track | None]:
    """An artist with an album (three recordings) and a single (its hit, also on the album, and a remix)."""
    band = _artist(db, "Band", uuid.UUID("a74b1b7f-71a5-4011-9441-d0b5e4122711"))
    album = _album(db, "Album", band, musicbrainz_release_id=REL)
    for n, title in ((1, "Alpha"), (2, "Beta")):
        _track(db, lib, title, artist=band, album=album, number=n, recording=mbrec(n))
    hit = _track(db, lib, "Hit", artist=band, album=album, number=3, recording=mbrec(3))
    db.commit()
    album_group = ExternalCollection("musicbrainz", "release_group", str(GROUP), "Album", owner="Band",
                                     release_type="album", release_date="2001-01-01")  # fmt: skip
    single_group = ExternalCollection("musicbrainz", "release_group", "eeeeeeee-0000-4000-8000-000000000001", "Hit",
                                      owner="Band", release_type="single", release_date="2000-06-01")  # fmt: skip
    provider.discography[str(band.musicbrainz_id)] = [album_group, single_group]
    single_rel = "eeeeeeee-0000-4000-8000-000000000002"
    provider.groups[str(GROUP)] = ExternalCollection("musicbrainz", "release_group", str(GROUP), "Album", owner="Band",
                                                     release_type="album", editions=[_release(str(REL), "Album", "Band", [])])  # fmt: skip
    provider.groups[single_group.id] = ExternalCollection("musicbrainz", "release_group", single_group.id, "Hit",
                                                          owner="Band", release_type="single",
                                                          editions=[_release(single_rel, "Hit", "Band", [], date="2000-06-01")])  # fmt: skip
    provider.releases[str(REL)] = _release(str(REL), "Album", "Band", [(1, 1, "Alpha", None, mbrec(1)),
                                                                        (1, 2, "Beta", None, mbrec(2)),
                                                                        (1, 3, "Hit", None, mbrec(3))])  # fmt: skip
    provider.releases[single_rel] = _release(single_rel, "Hit", "Band", [(1, 1, "Hit", None, mbrec(3)),
                                                                         (1, 2, "Hit (Remix)", None, mbrec(9))],
                                             date="2000-06-01")  # fmt: skip
    r = lib["admin"].post(f"{API}/collections", json={"kind": "artist", "name": "Band, all of it", "definition": {
        "artist_id": str(band.id), "release_types": ["album", "single"]}})  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()["id"], band, hit


def _run_jobs(db: Session, cid: str) -> list[CollectionJob]:
    db.commit()
    ran = []
    for job in db.scalars(select(CollectionJob).where(CollectionJob.collection_id == uuid.UUID(cid),
                                                      CollectionJob.state == "queued")):  # fmt: skip
        assert jobs.run(job.id) == "completed", job.id
        ran.append(job)
    db.expire_all()
    return ran


def test_artist_collection_scan_fetches_the_catalog_and_dedupes_shared_recordings(
    lib: dict[str, Any], db: Session, provider: FakeCatalog, dispatched: list[Any], hooks_seen: list[Any]
) -> None:
    admin: ApiClient = lib["admin"]
    cid, _, _ = _artist_collection(lib, db, provider)
    # creating the collection queued its scan (deduplicated per collection)
    first_job = db.scalar(select(CollectionJob.id).where(CollectionJob.collection_id == uuid.UUID(cid)))
    assert ("collections.job", {"job_id": str(first_job)}) in dispatched
    ran = _run_jobs(db, cid)
    assert len(ran) == 1 and ran[0].result["catalog_fetched"] >= 2
    reqs = admin.get(f"{API}/collections/{cid}/requirements").json()["items"]
    # Alpha, Beta, Hit (on the single and the album: one requirement) and the remix
    assert sorted(r["title"] for r in reqs) == ["Alpha", "Beta", "Hit", "Hit (Remix)"]
    assert {r["title"]: r["satisfaction"] for r in reqs} == {"Alpha": "owned", "Beta": "owned", "Hit": "owned",
                                                             "Hit (Remix)": "missing"}  # fmt: skip
    stats = admin.get(f"{API}/collections/{cid}/statistics").json()
    assert stats["ownership"] == {"eligible": 4, "satisfied": 3, "percent": 75.0}
    assert stats["playable"]["satisfied"] == 3 and stats["replication"]["satisfied"] == 0
    assert stats["videos"]["percent"] is None  # not applicable, never 100 %
    assert stats["storage"]["estimated"] is True and stats["storage"]["owned_bytes"] == 3 * 8_000_000
    got = admin.get(f"{API}/collections/{cid}").json()
    assert got["stats"]["completion"] == 75.0 and got["refreshed_at"] is not None
    discovered = [p for e, p in hooks_seen if e == "collection.requirement_discovered"]
    assert discovered and discovered[0]["count"] == 4 and discovered[0]["source"] == "catalog"
    # scanning again: stable keys, nothing added or removed, no new provider call for what's stored
    provider.calls.clear()
    r = admin.post(f"{API}/collections/{cid}/scan")
    assert r.status_code == 202
    again = _run_jobs(db, cid)
    assert again[0].result["added"] == 0 and again[0].result["removed"] == 0
    assert not [c for c in provider.calls if c.startswith("discography")]
    assert db.scalar(select(func.count()).select_from(CollectionRequirement).where(
        CollectionRequirement.collection_id == uuid.UUID(cid))) == 4  # fmt: skip


def test_new_import_satisfies_requirements_and_completes_the_collection(
    lib: dict[str, Any], db: Session, provider: FakeCatalog, hooks_seen: list[Any]
) -> None:
    cid, band, _ = _artist_collection(lib, db, provider)
    _run_jobs(db, cid)
    remix = _track(db, lib, "Hit (Remix)", artist=band, recording=mbrec(9))
    db.commit()
    hooks_seen.clear()
    assert matching.match_tracks(db, [remix.id]) >= 1
    db.commit()
    collection = db.get(Collection, uuid.UUID(cid))
    assert collection is not None and (collection.eligible_count, collection.satisfied_count) == (4, 4)
    completed = [p for e, p in hooks_seen if e == "collection.completed"]
    assert completed == [{"name": "Band, all of it", "kind": "artist", "eligible": 4, "satisfied": 4,
                          "collection_id": cid}]  # fmt: skip
    thresholds = {
        p["threshold"]
        for e, p in hooks_seen
        if e == "collection.threshold_reached" and p["measure"] == "ownership"
    }
    assert thresholds == {90}  # 75 % → 100 %


def test_excluded_requirements_leave_the_denominator(
    lib: dict[str, Any], db: Session, provider: FakeCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.collections import exclusions

    def evaluate(db: Session, collection: Collection) -> int:  # B2's rules, stubbed: remixes are excluded
        rows = db.scalars(select(CollectionRequirement).where(CollectionRequirement.collection_id == collection.id,
                                                              CollectionRequirement.title.like("%(Remix)%")))  # fmt: skip
        changed = 0
        for row in rows:
            row.state, row.exclusion_reason = "excluded", "remix"
            changed += 1
        return changed

    monkeypatch.setattr(exclusions, "evaluate", evaluate)
    cid, _, _ = _artist_collection(lib, db, provider)
    _run_jobs(db, cid)
    stats = lib["admin"].get(f"{API}/collections/{cid}/statistics").json()
    assert stats["ownership"] == {"eligible": 3, "satisfied": 3, "percent": 100.0} and stats["excluded"] == 1
    excluded = (
        lib["admin"]
        .get(f"{API}/collections/{cid}/requirements", params={"state": "excluded"})
        .json()["items"]
    )
    assert [r["title"] for r in excluded] == ["Hit (Remix)"]


def test_replication_and_quality_are_measured_apart_from_ownership(
    lib: dict[str, Any], db: Session, provider: FakeCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid, _, hit = _artist_collection(lib, db, provider)
    _run_jobs(db, cid)
    assert hit is not None
    cloud = StorageProvider(name="Cloud", kind="s3", flavor="aws")
    db.add(cloud)
    db.flush()
    location = StorageLocation(provider_id=cloud.id, name="Bucket", bucket="music", enabled=True)
    db.add(location)
    db.flush()
    db.add(MediaAssetLocation(asset_type="audio", asset_id=hit.primary_audio_file_id, location_id=location.id,
                              object_key="hit.mp3", role="replica", state="present", verify_ok=True))  # fmt: skip
    db.commit()
    collection = db.get(Collection, uuid.UUID(cid))
    assert collection is not None
    requirements.satisfy(db, collection)
    completeness.recompute(db, collection)
    db.commit()
    stats = lib["admin"].get(f"{API}/collections/{cid}/statistics").json()
    assert (
        stats["replication"]["satisfied"] == 1 and stats["ownership"]["satisfied"] == 3
    )  # replicas never add
    # a lossless preference (the collection's profile): owned files that fail it are upgrades, not missing
    from sonara.models import CollectionProfile

    profile = CollectionProfile(owner_id=collection.owner_id, scope="personal", name="Lossless",
                                settings={"quality": {"lossless": True}})  # fmt: skip
    db.add(profile)
    db.flush()
    collection.profile_id = profile.id
    requirements.satisfy(db, collection)
    completeness.recompute(db, collection)
    db.commit()
    stats = lib["admin"].get(f"{API}/collections/{cid}/statistics").json()
    assert (
        stats["ownership"]["satisfied"] == 3
        and stats["quality"]["satisfied"] == 0
        and stats["quality_fail"] == 3
    )
    assert stats["missing"] == 1  # only the remix: quality failures are never missing recordings (§51.36)
    failing = lib["admin"].get(f"{API}/collections/{cid}/requirements",
                               params={"satisfaction": "owned_quality_fail"}).json()["items"]  # fmt: skip
    assert len(failing) == 3


def test_release_collection_and_hand_added_requirements(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    album, _ = _fifteen(db, lib, [*range(1, 13), 15])
    cid = admin.post(f"{API}/collections", json={"kind": "release", "name": "Fifteen",
                                                 "definition": {"album_id": str(album.id)}}).json()["id"]  # fmt: skip
    _run_jobs(db, cid)
    stats = admin.get(f"{API}/collections/{cid}/statistics").json()
    assert stats["ownership"] == {"eligible": 15, "satisfied": 13, "percent": 86.67}
    missing = admin.get(f"{API}/collections/{cid}/requirements", params={"satisfaction": "missing"}).json()[
        "items"
    ]
    assert [(r["position"], r["kind"]) for r in missing] == [(13, "edition_track"), (14, "edition_track")]
    # catalog requirements can't be removed by hand (exclude them instead)
    assert admin.delete(f"{API}/collections/{cid}/requirements/{missing[0]['id']}").status_code == 409
    # a recording set: add by ISRC, by an owned track, by a tracklist position
    rid = admin.post(f"{API}/collections", json={"kind": "recording_set", "name": "Picks"}).json()["id"]
    owned = db.scalar(select(Track).where(Track.album_id == album.id, Track.track_number == 1))
    position = db.scalar(select(ReleaseEditionTrack).where(ReleaseEditionTrack.position == 14))
    assert owned is not None and position is not None
    r = admin.post(f"{API}/collections/{rid}/requirements", json={"items": [
        {"isrc": isrc(13)}, {"track_id": str(owned.id)}, {"edition_track_id": str(position.id)}, {"isrc": isrc(13)}]})  # fmt: skip
    assert r.status_code == 201, r.text
    assert r.json()["added"] == 3
    reqs = admin.get(f"{API}/collections/{rid}/requirements").json()["items"]
    assert {r["title"]: r["satisfaction"] for r in reqs} == {"Song 13": "missing", "Song 1": "owned",
                                                             "Song 14": "missing"}  # fmt: skip
    assert (
        admin.post(f"{API}/collections/{rid}/requirements", json={"items": [{"isrc": "nope"}]}).status_code
        == 422
    )
    assert (
        admin.post(f"{API}/collections/{rid}/requirements", json={"items": [{"title": "x"}]}).status_code
        == 422
    )
    removed = next(r for r in reqs if r["title"] == "Song 13")
    assert admin.delete(f"{API}/collections/{rid}/requirements/{removed['id']}").status_code == 204
    assert len(admin.get(f"{API}/collections/{rid}/requirements").json()["items"]) == 2
    # a person who can only view can't add
    sam_c, sam = _as(lib["app"], "sam")
    try:
        assert (
            sam.post(f"{API}/collections/{rid}/requirements", json={"items": [{"isrc": isrc(1)}]}).status_code
            == 404
        )
    finally:
        sam_c.__exit__(None, None, None)


def test_nothing_eligible_is_not_applicable(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    cid = admin.post(f"{API}/collections", json={"kind": "custom", "name": "Empty"}).json()["id"]
    _run_jobs(db, cid)
    stats = admin.get(f"{API}/collections/{cid}/statistics").json()
    assert stats["ownership"] == {"eligible": 0, "satisfied": 0, "percent": None}
    assert admin.get(f"{API}/collections/{cid}").json()["stats"]["completion"] is None


def test_dynamic_and_video_collections(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    band = _artist(db)
    lossless = _track(db, lib, "Hi-Fi", artist=band, lossless=True)
    _track(db, lib, "Lo-Fi", artist=band)
    db.commit()
    cid = admin.post(f"{API}/collections", json={"kind": "dynamic", "name": "Lossless", "definition": {
        "rules": {"match": "all", "rules": [{"field": "lossless", "op": "eq", "value": True}]}}}).json()["id"]  # fmt: skip
    _run_jobs(db, cid)
    reqs = admin.get(f"{API}/collections/{cid}/requirements").json()["items"]
    assert [(r["title"], r["satisfaction"]) for r in reqs] == [("Hi-Fi", "owned")]
    vid = admin.post(f"{API}/collections", json={"kind": "video_set", "name": "Videos", "definition": {
        "video_kinds": ["official"], "artist_id": str(band.id)}}).json()["id"]  # fmt: skip
    _run_jobs(db, vid)
    stats = admin.get(f"{API}/collections/{vid}/statistics").json()
    assert stats["ownership"] == {"eligible": 2, "satisfied": 0, "percent": 0.0}
    from sonara.models import MusicVideo, TrackVideoLink

    video = MusicVideo(
        title="Hi-Fi (Official Video)", kind="official", source_kind="youtube", source_ref="abcdefghijk"
    )
    db.add(video)
    db.flush()
    db.add(TrackVideoLink(track_id=lossless.id, video_id=video.id, status="confirmed"))
    db.commit()
    collection = db.get(Collection, uuid.UUID(vid))
    assert collection is not None
    requirements.satisfy(db, collection)
    completeness.recompute(db, collection)
    db.commit()
    stats = admin.get(f"{API}/collections/{vid}/statistics").json()
    assert stats["ownership"]["satisfied"] == 1 and stats["videos"]["satisfied"] == 1


# --- §51.10 match review -----------------------------------------------------------------------------------------


def test_manual_matches_survive_refreshes_and_rejections_stick(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    band = _artist(db)
    album = _album(db, "Words", band, musicbrainz_release_id=REL)
    odd = _track(db, lib, "Untitled", artist=band, album=album, number=7)
    found = _release(
        str(REL), "Words", "Band", [(1, 1, "Opening", None, mbrec(1)), (1, 2, "Closing", None, mbrec(2))]
    )
    edition = catalog.store_release(db, "musicbrainz", found)
    db.commit()
    position = db.scalar(select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id,
                                                           ReleaseEditionTrack.position == 2))  # fmt: skip
    assert position is not None
    r = admin.post(
        f"{API}/recording-matches", json={"identity_key": position.identity_key, "track_id": str(odd.id)}
    )
    assert r.status_code == 201 and r.json()["state"] == "verified"
    # a refresh of the catalog and the edition statistics keeps the person's match
    catalog.store_release(db, "musicbrainz", found)
    completeness.mark_editions_dirty(db, [edition.id])
    completeness.refresh_edition_stats(db)
    db.commit()
    row = db.scalar(select(RecordingMatch).where(RecordingMatch.identity_key == position.identity_key))
    assert (
        row is not None and row.state == "verified" and row.origin == "user" and row.reviewed_at is not None
    )
    body = admin.get(f"{API}/albums/{album.id}/completeness").json()
    assert (body["owned"], body["missing"]) == (1, 1)
    # a proposed match goes to review; rejecting it means it's never proposed again
    first = db.scalar(select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id,
                                                        ReleaseEditionTrack.position == 1))  # fmt: skip
    assert first is not None
    proposal = RecordingMatch(identity_key=first.identity_key, track_id=odd.id, state="possible", confidence=0.85,
                              method="score", origin="auto")  # fmt: skip
    db.add(proposal)
    db.commit()
    page = admin.get(f"{API}/recording-matches", params={"state": "possible"}).json()
    assert [m["id"] for m in page["items"]] == [str(proposal.id)]
    assert (
        page["items"][0]["expected"]["title"] == "Opening"
        and page["items"][0]["track"]["title"] == "Untitled"
    )
    assert admin.post(f"{API}/recording-matches/{proposal.id}/reject").json()["state"] == "rejected"
    assert admin.get(f"{API}/recording-matches", params={"state": "possible"}).json()["items"] == []
    db.expire_all()
    results = matching.find(db, matching.edition_expected(db, edition), candidates=[odd.id])
    assert all(f.track_id != odd.id for f in results.get(first.identity_key, []))
    # people without metadata.edit can't review
    sam_c, sam = _as(lib["app"], "sam")
    try:
        assert sam.get(f"{API}/recording-matches").status_code == 403
        assert sam.post(f"{API}/recording-matches/{proposal.id}/confirm").status_code == 403
        # nor make a library-wide match without a requirement of their own
        r = sam.post(
            f"{API}/recording-matches", json={"identity_key": first.identity_key, "track_id": str(odd.id)}
        )
        assert r.status_code == 403
    finally:
        sam_c.__exit__(None, None, None)


def test_a_person_matches_for_their_own_collection_and_reviewers_decide(
    lib: dict[str, Any], db: Session
) -> None:
    band = _artist(db)
    song = _track(db, lib, "Something Else", artist=band)
    db.commit()
    sam_c, sam = _as(lib["app"], "sam")
    try:
        cid = sam.post(f"{API}/collections", json={"kind": "recording_set", "name": "Mine"}).json()["id"]
        sam.post(
            f"{API}/collections/{cid}/requirements", json={"items": [{"isrc": isrc(77), "title": "Wanted"}]}
        )
        req = sam.get(f"{API}/collections/{cid}/requirements").json()["items"][0]
        assert req["satisfaction"] == "missing"
        r = sam.post(f"{API}/recording-matches", json={"identity_key": req["identity_key"], "track_id": str(song.id),
                                                      "requirement_id": req["id"]})  # fmt: skip
        assert r.status_code == 201 and r.json()["state"] == "review"
        req = sam.get(f"{API}/collections/{cid}/requirements").json()["items"][0]
        assert req["satisfaction"] == "owned" and req["chosen_track_id"] == str(
            song.id
        )  # for this collection
    finally:
        sam_c.__exit__(None, None, None)
    page = lib["admin"].get(f"{API}/recording-matches").json()["items"]
    assert [m["track"]["title"] for m in page] == ["Something Else"]  # waiting for a reviewer


def test_merges_keep_confirmed_matches(lib: dict[str, Any], db: Session) -> None:
    from sonara.services.library import duplicates

    band = _artist(db)
    keep = _track(db, lib, "Song", artist=band, code=isrc(1))
    copy = _track(db, lib, "Song", artist=band)
    db.add(RecordingMatch(identity_key=f"isrc:{isrc(2)}", track_id=copy.id, state="verified", origin="user",
                          reviewed_at=utcnow(), confidence=1.0))  # fmt: skip
    db.commit()
    duplicates.merge_track_into(db, copy.id, keep.id)
    db.commit()
    row = db.scalar(select(RecordingMatch).where(RecordingMatch.identity_key == f"isrc:{isrc(2)}"))
    assert row is not None and row.track_id == keep.id and row.state == "verified"


# --- the albums list and smart playlist fields ---------------------------------------------------------------------


def test_album_completeness_list(lib: dict[str, Any], db: Session, dispatched: list[Any]) -> None:
    admin: ApiClient = lib["admin"]
    album, _ = _fifteen(db, lib, [*range(1, 13), 15])
    band = db.get(Artist, album.album_artist_id)
    assert band is not None
    whole = _album(db, "Whole", band, total_tracks=2)
    for n in (1, 2):
        _track(db, lib, f"W{n}", artist=band, album=whole, number=n)
    db.commit()
    before = admin.get(f"{API}/library/album-completeness", params={"state": "all"}).json()
    assert before["pending"] == 2 and before["items"] == []
    r = admin.post(f"{API}/library/album-completeness/check")
    assert r.status_code == 202
    assert jobs.run(uuid.UUID(r.json()["job"]["id"])) == "completed"
    incomplete = admin.get(f"{API}/library/album-completeness").json()
    assert [(i["title"], i["owned"], i["expected"], i["completion"]) for i in incomplete["items"]] == [
        ("Fifteen", 13, 15, 86.67)]  # fmt: skip
    complete = admin.get(f"{API}/library/album-completeness", params={"state": "complete"}).json()
    assert [(i["title"], i["provisional"]) for i in complete["items"]] == [("Whole", True)]
    assert complete["totals"] == {"complete": 1, "incomplete": 1, "unknown": 0} and complete["pending"] == 0
    paged = admin.get(
        f"{API}/library/album-completeness", params={"state": "all", "limit": 1, "sort": "title"}
    ).json()
    nxt = admin.get(f"{API}/library/album-completeness", params={"state": "all", "limit": 1, "sort": "title",
                                                                "cursor": paged["next_cursor"]}).json()  # fmt: skip
    assert [i["title"] for i in paged["items"] + nxt["items"]] == ["Fifteen", "Whole"]


def test_smart_playlist_fields_over_collections(lib: dict[str, Any], db: Session) -> None:
    from sonara.services.discovery import rules

    admin_user = db.scalar(select(User).where(User.username == "admin"))
    assert admin_user is not None
    album, _ = _fifteen(db, lib, [*range(1, 13), 15])
    band = db.get(Artist, album.album_artist_id)
    assert band is not None
    whole = _album(db, "Whole", band, total_tracks=1, album_type="live")
    single = _track(db, lib, "W1", artist=band, album=whole, number=1)
    completeness.refresh_edition_stats(db)
    stats = {s.album_id: (s.expected, s.owned) for s in db.scalars(select(ReleaseEditionStats))}
    assert stats == {album.id: (15, 13), whole.id: (1, 1)}, stats
    db.commit()
    cid = lib["admin"].post(f"{API}/collections", json={"kind": "recording_set", "name": "One"}).json()["id"]
    r = lib["admin"].post(
        f"{API}/collections/{cid}/requirements", json={"items": [{"track_id": str(single.id)}]}
    )
    assert r.status_code == 201, r.text
    db.commit()
    assert [
        x["satisfaction"] for x in lib["admin"].get(f"{API}/collections/{cid}/requirements").json()["items"]
    ] == ["owned"]

    def matching_titles(tree: dict[str, Any]) -> set[str]:
        checked = rules.validate(tree, db)
        condition = rules.compile_rules(db, checked, admin_user.id)
        return set(db.scalars(select(Track.title).where(condition)))

    assert matching_titles(
        {"match": "all", "rules": [{"field": "album_complete", "op": "eq", "value": True}]}
    ) == {"W1"}
    assert (
        len(
            matching_titles(
                {"match": "all", "rules": [{"field": "album_completion", "op": "gt", "value": 80}]}
            )
        )
        == 14
    )
    assert matching_titles({"match": "all", "rules": [{"field": "album_completion", "op": "lt", "value": 90}]}) == {
        f"Song {n}" for n in [*range(1, 13), 15]}  # fmt: skip
    assert matching_titles(
        {"match": "all", "rules": [{"field": "album_type", "op": "eq", "value": "live"}]}
    ) == {"W1"}
    assert matching_titles(
        {"match": "all", "rules": [{"field": "collection", "op": "eq", "value": cid}]}
    ) == {"W1"}
    assert (
        matching_titles({"match": "all", "rules": [{"field": "cloud_replica", "op": "eq", "value": True}]})
        == set()
    )
    # someone else's private collection never matches
    sam = db.scalar(select(User).where(User.username == "sam"))
    assert sam is not None
    condition = rules.compile_rules(db, rules.validate({"match": "all", "rules": [
        {"field": "collection", "op": "eq", "value": cid}]}, db), sam.id)  # fmt: skip
    assert list(db.scalars(select(Track.title).where(condition))) == []
    from sonara.core.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        rules.validate(
            {"match": "all", "rules": [{"field": "album_type", "op": "eq", "value": "symphony"}]}, db
        )


def test_catalog_refs_and_permissions_for_api_keys(lib: dict[str, Any], db: Session) -> None:
    from sonara.services import api_keys

    for path in ("/release-groups/x", "/release-editions/compare", "/recording-matches"):
        assert any(pattern.match(path) for pattern, _, _ in api_keys.SCOPE_RULES)
    # an artist's group grouping: a Deezer album joins the artist's group of the same base title
    band = _artist(db)
    group = catalog.store_release_group(db, "musicbrainz", ExternalCollection(
        "musicbrainz", "release_group", str(GROUP), "Album", owner="Band", release_type="album"), artist_id=band.id)  # fmt: skip
    deezer_group = catalog.store_release_group(db, "deezer", ExternalCollection(
        "deezer", "album", "555", "Album (Deluxe Edition)", owner="Band", release_type="album"))  # fmt: skip
    live = catalog.store_release_group(db, "deezer", ExternalCollection(
        "deezer", "album", "556", "Album (Live)", owner="Band", release_type="album"))  # fmt: skip
    db.commit()
    assert deezer_group.id == group.id and live.id != group.id
    edition = db.scalar(select(ReleaseEdition).where(ReleaseEdition.title == "Album (Deluxe Edition)"))
    assert (
        edition is not None
        and edition.release_group_id == group.id
        and edition.edition_label == "Deluxe Edition"
    )
    assert db.scalar(select(func.count()).select_from(ReleaseGroup)) == 2
