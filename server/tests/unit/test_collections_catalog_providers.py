"""Sonara Collections (Phase 35, B1): the catalog adapters of MusicBrainz and Deezer against recorded answers (no
network): discographies (paging, type filters), release groups with their editions, tracklists with discs, positions,
release-track and recording ids and every ISRC, barcodes; failures typed as provider errors; catalog requests run in
the background slot and skip the Redis cache."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from sonara.providers.catalog import http
from sonara.providers.catalog.base import Capability, NotFoundError, Unavailable
from sonara.providers.catalog.deezer import Deezer
from sonara.providers.catalog.others import MusicBrainz
from sonara.providers.metadata import musicbrainz as mb

ARTIST = "a74b1b7f-71a5-4011-9441-d0b5e4122711"
GROUP = "b1392450-e666-3926-a536-22c65f834433"
RELEASE = "4e304316-386d-3409-af2e-78857eec5cfe"
DELUXE = "c3a7f6a1-9e0b-4bb3-9d3f-2b7f2d5d0d11"

MB_GROUPS = {"release-group-count": 3, "release-group-offset": 0, "release-groups": [
    {"id": GROUP, "title": "OK Computer", "primary-type": "Album", "secondary-types": [],
     "first-release-date": "1997-05-21", "disambiguation": "",
     "artist-credit": [{"name": "Radiohead", "joinphrase": "", "artist": {"id": ARTIST, "name": "Radiohead"}}]},
    {"id": "11111111-1111-4111-8111-111111111111", "title": "I Might Be Wrong", "primary-type": "Album",
     "secondary-types": ["Live"], "first-release-date": "2001-11-12"},
    {"id": "22222222-2222-4222-8222-222222222222", "title": "Mix", "primary-type": "Album",
     "secondary-types": ["DJ-mix", "Mixtape/Street"], "first-release-date": "2030"},
]}  # fmt: skip
MB_RELEASES = {"release-count": 2, "releases": [
    {"id": RELEASE, "title": "OK Computer", "status": "Official", "date": "1997-05-21", "country": "GB",
     "barcode": "724385522925", "disambiguation": "", "media": [{"position": 1, "format": "CD", "track-count": 12}],
     "release-group": {"id": GROUP, "title": "OK Computer", "primary-type": "Album", "secondary-types": []},
     "artist-credit": [{"name": "Radiohead", "artist": {"id": ARTIST}}]},
    {"id": DELUXE, "title": "OK Computer", "status": "Official", "date": "2009-03-24", "country": "XW",
     "barcode": "5099969359722", "disambiguation": "collector's edition",
     "media": [{"position": 1, "track-count": 12}, {"position": 2, "track-count": 14}],
     "release-group": {"id": GROUP}},
]}  # fmt: skip
MB_RELEASE = {
    "id": RELEASE, "title": "OK Computer", "status": "Official", "date": "1997-05-21", "country": "GB",
    "barcode": "724385522925", "cover-art-archive": {"front": True},
    "release-group": {"id": GROUP, "primary-type": "Album", "secondary-types": []},
    "artist-credit": [{"name": "Radiohead", "joinphrase": "", "artist": {"id": ARTIST, "name": "Radiohead"}}],
    "media": [
        {"position": 1, "track-count": 2, "tracks": [
            {"id": "aaaaaaaa-0000-4000-8000-000000000001", "position": 1, "number": "1", "title": "Airbag",
             "length": 284000, "recording": {"id": "10000000-0000-4000-8000-000000000001", "title": "Airbag",
                                             "isrcs": ["GBAYE9700100", "gbaye9700199"]}},
            {"id": "aaaaaaaa-0000-4000-8000-000000000002", "position": 2, "number": "2", "title": "Paranoid Android",
             "length": 383000, "recording": {"id": "10000000-0000-4000-8000-000000000002", "title": "Paranoid Android"}},
        ]},
        {"position": 2, "track-count": 1, "tracks": [
            {"id": "aaaaaaaa-0000-4000-8000-000000000003", "position": 1, "number": "B1", "title": "Polyethylene",
             "recording": {"id": "10000000-0000-4000-8000-000000000003", "title": "Polyethylene", "length": 263000,
                           "artist-credit": [{"name": "Radiohead"}]}},
        ]},
    ],
}  # fmt: skip


class FakeMusicBrainz:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "busy"})
        path = request.url.path
        if path.endswith("/release-group"):
            return httpx.Response(200, json=MB_GROUPS)
        if path.endswith("/release"):
            return httpx.Response(200, json=MB_RELEASES)
        if path.endswith(f"/release/{RELEASE}"):
            return httpx.Response(200, json=MB_RELEASE)
        if path.endswith(f"/release-group/{GROUP}"):
            return httpx.Response(200, json=MB_GROUPS["release-groups"][0])  # type: ignore[index]
        return httpx.Response(404, json={"error": "Not Found"})


@pytest.fixture
def fake_mb(monkeypatch: pytest.MonkeyPatch) -> FakeMusicBrainz:
    fake = FakeMusicBrainz()
    monkeypatch.setattr(mb, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(mb, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(mb.time, "sleep", lambda _s: None)
    return fake


def test_musicbrainz_declares_catalog_capabilities() -> None:
    provider = MusicBrainz()
    for capability in (Capability.ARTIST_DISCOGRAPHY, Capability.RELEASE_GROUPS, Capability.RELEASE_TRACKLISTS,
                       Capability.UPCOMING_RELEASES):  # fmt: skip
        assert provider.supports(capability)
    assert Deezer().supports(Capability.ARTIST_DISCOGRAPHY) and Deezer().supports(
        Capability.RELEASE_TRACKLISTS
    )
    assert not Deezer().supports(Capability.RELEASE_GROUPS)  # Deezer lists editions as albums


def test_musicbrainz_discography_browses_release_groups(fake_mb: FakeMusicBrainz) -> None:
    groups = MusicBrainz().get_artist_discography(
        ARTIST, release_types=["album", "dj_mix", "nonsense"], offset=100
    )
    query = parse_qs(urlparse(str(fake_mb.requests[0].url)).query)
    assert query["artist"] == [ARTIST] and query["offset"] == ["100"] and query["limit"] == ["100"]
    assert query["type"] == ["album|dj-mix"]  # MusicBrainz's words; unknown types dropped
    first, live, mix = groups
    assert (first.kind, first.id, first.name, first.owner) == (
        "release_group",
        GROUP,
        "OK Computer",
        "Radiohead",
    )
    assert (first.release_type, first.release_date, first.secondary_types) == ("album", "1997-05-21", [])
    assert live.secondary_types == ["live"]
    assert mix.secondary_types == ["dj_mix", "mixtape"]
    assert first.url == f"https://musicbrainz.org/release-group/{GROUP}"


def test_musicbrainz_release_group_lists_editions(fake_mb: FakeMusicBrainz) -> None:
    group = MusicBrainz().get_release_group(GROUP)
    assert group.kind == "release_group" and group.name == "OK Computer" and group.release_type == "album"
    standard, deluxe = group.editions
    assert (standard.id, standard.status, standard.country, standard.barcode, standard.disc_count) == (
        RELEASE, "official", "GB", "724385522925", 1)  # fmt: skip
    assert (deluxe.edition_label, deluxe.disc_count, deluxe.total, deluxe.release_group_id) == (
        "collector's edition", 2, 26, GROUP)  # fmt: skip
    assert standard.tracks == []  # editions come without tracklists


def test_musicbrainz_release_keeps_discs_positions_and_ids(fake_mb: FakeMusicBrainz) -> None:
    release = MusicBrainz().get_release(RELEASE)
    query = parse_qs(urlparse(str(fake_mb.requests[0].url)).query)
    assert "recordings" in query["inc"][0] and "isrcs" in query["inc"][0] and "media" in query["inc"][0]
    assert (release.kind, release.release_group_id, release.barcode, release.disc_count, release.total) == (
        "album", GROUP, "724385522925", 2, 3)  # fmt: skip
    assert release.artwork_url == f"https://coverartarchive.org/release/{RELEASE}/front-250"
    airbag, android, poly = release.tracks
    assert (airbag.disc_number, airbag.position, airbag.number_text) == (1, 1, "1")
    assert airbag.musicbrainz_recording_id == "10000000-0000-4000-8000-000000000001"
    assert (
        airbag.musicbrainz_track_id == "aaaaaaaa-0000-4000-8000-000000000001"
    )  # the release-track id (trap T1)
    assert airbag.isrcs == ["GBAYE9700100", "GBAYE9700199"] and airbag.isrc == "GBAYE9700100"
    assert (android.isrc, android.duration_ms) == (None, 383000)
    assert (poly.disc_number, poly.position, poly.number_text, poly.duration_ms) == (2, 1, "B1", 263000)
    assert airbag.artists == ["Radiohead"]


def test_musicbrainz_catalog_requests_skip_the_cache_and_use_the_background_slot(
    fake_mb: FakeMusicBrainz, monkeypatch: pytest.MonkeyPatch
) -> None:
    slots: list[int] = []
    monkeypatch.setattr(mb, "_background_slot", lambda: slots.append(1))
    MusicBrainz().get_release(RELEASE)
    MusicBrainz().get_release(RELEASE)
    assert len(fake_mb.requests) == 2  # stored in the database by the caller, never cached in Redis
    assert slots == [1, 1]


def test_musicbrainz_failures_are_typed(fake_mb: FakeMusicBrainz) -> None:
    with pytest.raises(NotFoundError):
        MusicBrainz().get_release("99999999-9999-4999-8999-999999999999")
    fake_mb.status = 503
    with pytest.raises(Unavailable):
        MusicBrainz().get_release(RELEASE)
    with pytest.raises(Unavailable):
        MusicBrainz().get_artist_discography(ARTIST)


def test_musicbrainz_upcoming_releases_are_future_dated_groups(fake_mb: FakeMusicBrainz) -> None:
    upcoming = MusicBrainz().get_upcoming_releases(ARTIST)
    assert [g.name for g in upcoming] == ["Mix"]  # dated 2030


# --- Deezer -----------------------------------------------------------------------------------------------------

DZ_ALBUMS = [{"id": 100 + i, "title": f"Album {i}", "record_type": ("album", "single", "ep", "compile")[i % 4],
              "release_date": f"20{10 + i:02d}-01-01", "link": f"https://www.deezer.com/album/{100 + i}",
              "cover_big": "https://e-cdns-images.dzcdn.net/x.jpg", "nb_tracks": 10} for i in range(150)]  # fmt: skip
DZ_ALBUM = {"id": 302127, "title": "Discovery", "upc": "724384960650", "record_type": "album", "nb_tracks": 3,
            "release_date": "2001-03-07", "artist": {"name": "Daft Punk"}, "link": "https://www.deezer.com/album/302127",
            "cover_big": "https://e-cdns-images.dzcdn.net/big.jpg"}  # fmt: skip
DZ_TRACKS = [
    {"id": 3135553, "title": "One More Time", "isrc": "GBDUW0000053", "duration": 320, "disk_number": 1,
     "track_position": 1, "artist": {"name": "Daft Punk"}},
    {"id": 3135554, "title": "Aerodynamic", "isrc": "GBDUW0000054", "duration": 207, "disk_number": 1,
     "track_position": 2, "artist": {"name": "Daft Punk"}},
    {"id": 3135555, "title": "Digital Love", "isrc": "GBDUW0000055", "duration": 301, "disk_number": 2,
     "track_position": 1, "artist": {"name": "Daft Punk"}},
]  # fmt: skip


class FakeDeezer:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        query = parse_qs(request.url.query.decode())
        if path == "/artist/27/albums":
            index, limit = int(query.get("index", ["0"])[0]), int(query.get("limit", ["25"])[0])
            items = DZ_ALBUMS[index : index + limit]
            body: dict[str, Any] = {"data": items, "total": len(DZ_ALBUMS)}
            if index + limit < len(DZ_ALBUMS):
                body["next"] = f"https://api.deezer.com/artist/27/albums?index={index + limit}&limit={limit}"
            return httpx.Response(200, json=body)
        if path == "/album/302127":
            return httpx.Response(200, json=DZ_ALBUM)
        if path == "/album/302127/tracks":
            index = int(query.get("index", ["0"])[0])
            body = {"data": DZ_TRACKS[index : index + 2], "total": 3}
            if index == 0:
                body["next"] = "https://api.deezer.com/album/302127/tracks?index=2&limit=2"
            return httpx.Response(200, json=body)
        return httpx.Response(
            200, json={"error": {"type": "DataException", "message": "no data", "code": 800}}
        )


@pytest.fixture
def fake_dz(monkeypatch: pytest.MonkeyPatch) -> FakeDeezer:
    fake = FakeDeezer()
    monkeypatch.setattr(http, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    monkeypatch.setattr(http, "_throttle", lambda provider, interval_ms: None)
    return fake


def test_deezer_discography_pages_through_every_album(fake_dz: FakeDeezer) -> None:
    first = Deezer().get_artist_discography("27", limit=100)
    second = Deezer().get_artist_discography("27", limit=100, offset=100)
    assert len(first) == 100 and len(second) == 50  # the whole list, not the newest 25
    assert {a.id for a in first}.isdisjoint({a.id for a in second})
    album, single, ep, compile_ = first[:4]
    assert (album.kind, album.release_type, album.secondary_types, album.status) == (
        "album",
        "album",
        [],
        "official",
    )
    assert (single.release_type, ep.release_type) == ("single", "ep")
    assert (compile_.release_type, compile_.secondary_types) == ("album", ["compilation"])
    assert album.release_date == "2010-01-01" and album.release_group_id is None


def test_deezer_discography_filters_types_by_walking_the_list(fake_dz: FakeDeezer) -> None:
    singles = Deezer().get_artist_discography("27", release_types=["single"], limit=30)
    assert len(singles) == 30 and all(s.release_type == "single" for s in singles)
    more = Deezer().get_artist_discography("27", release_types=["single"], limit=30, offset=30)
    assert len(more) == 8 and {s.id for s in singles}.isdisjoint({s.id for s in more})  # 38 singles in 150
    compilations = Deezer().get_artist_discography("27", release_types=["compilation"], limit=200)
    assert len(compilations) == 37 and all("compilation" in c.secondary_types for c in compilations)


def test_deezer_release_has_discs_positions_isrcs_and_barcode(fake_dz: FakeDeezer) -> None:
    release = Deezer().get_release("302127")
    assert (release.name, release.barcode, release.owner, release.total, release.disc_count) == (
        "Discovery", "724384960650", "Daft Punk", 3, 2)  # fmt: skip
    assert [(t.disc_number, t.position, t.title, t.isrc) for t in release.tracks] == [
        (1, 1, "One More Time", "GBDUW0000053"), (1, 2, "Aerodynamic", "GBDUW0000054"),
        (2, 1, "Digital Love", "GBDUW0000055")]  # fmt: skip
    assert release.tracks[0].isrcs == ["GBDUW0000053"] and release.tracks[0].duration_ms == 320_000
    assert release.release_date == "2001-03-07" and release.tracks[0].release_year == 2001


def test_deezer_unknown_album_is_not_found(fake_dz: FakeDeezer) -> None:
    with pytest.raises(NotFoundError):
        Deezer().get_release("1")
