"""What the library's checks find (``services/insights/library/checks.py``): each on a few tracks whose names say whether they
should be found."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    ArtistAlias,
    Artwork,
    RecommendationHide,
    RecordingRelationship,
    Track,
    TrackEnrichment,
    TrackLanguage,
    TrackLyrics,
    TrackSource,
)
from sonara.services.insights.library import checks, twins
from tests import insights_helpers as h
from tests import insights_library_helpers as lib

pytestmark = pytest.mark.integration
OLD = datetime(2025, 1, 1, tzinfo=UTC)


def _artwork(db: Session, name: str) -> Artwork:
    row = Artwork(
        sha256=name.encode() * 32,
        storage_path=name,
        source="embedded",
        mime_type="image/png",
        width=1,
        height=1,
        size_bytes=1,
    )
    db.add(row)
    db.flush()
    return row


def test_what_is_missing_and_what_somebody_settled(db: Session) -> None:
    from sonara.services.library.catalog import UNKNOWN_ARTIST

    h.song(db, "Nobody", artist=UNKNOWN_ARTIST)
    settled = h.song(db, "Nobody, on purpose", artist=UNKNOWN_ARTIST)
    lib.lock(db, "track", settled.id, "artists", "album", "year", "genres", "isrc")
    assert lib.found(db, "artist") == {"Nobody"}

    h.song(db, "On an album", artist="Band", album="Record")
    assert lib.found(db, "album") == {"Nobody"}

    h.song(db, "Dated", year=1999)
    by_album = h.song(db, "Dated by its album", artist="Band", album=h.make_album(db, "Old record", "Band"))
    assert by_album.album is not None
    by_album.album.original_year = 1971
    locked_album = h.song(
        db, "Album without a year", artist="Band", album=h.make_album(db, "No year", "Band")
    )
    db.commit()
    lib.lock(db, "album", locked_album.album_id, "release_year")
    assert lib.found(db, "date") == {"Nobody", "On an album"}

    h.song(db, "With a genre", genres=["Test rock"])
    by_artist = h.song(db, "Artist has a genre", artist="Genre band")
    assert "With a genre" not in lib.found(db, "genre")
    assert "Nobody, on purpose" not in lib.found(db, "genre")
    assert {"Nobody", by_artist.title} <= lib.found(db, "genre")

    with_isrc, with_mbid = h.song(db, "ISRC"), h.song(db, "MBID")
    with_isrc.isrc = "USRC17607839"
    with_mbid.musicbrainz_recording_id = with_mbid.id
    db.commit()
    missing = lib.found(db, "identifier")
    assert not missing & {"ISRC", "MBID", "Nobody, on purpose"} and "Nobody" in missing


def test_a_cover_can_come_from_the_file_or_the_album(db: Session) -> None:
    own = h.song(db, "Own picture", file=True)
    lib.set_file(db, own, artwork_id=_artwork(db, "a").id)
    album = h.song(db, "Album's picture", artist="Band", album="Record", file=True)
    assert album.album is not None
    album.album.artwork_id = _artwork(db, "b").id
    settled = h.song(db, "Album without a cover, on purpose", artist="Band", album="Other")
    h.song(db, "No picture", artist="Band", album="Third", file=True)
    h.song(db, "No picture, no file")
    db.commit()
    lib.lock(db, "album", settled.album_id, "artwork")
    assert lib.found(db, "artwork") == {"No picture", "No picture, no file"}


def test_lyrics_that_are_settled(db: Session) -> None:
    for title, status in (
        ("Synced", "synced"),
        ("Plain", "available"),
        ("None", "none"),
        ("Unknown", "unknown"),
    ):
        h.song(db, title).lyrics_status = status
    for title, lyrics in (
        ("Marked instrumental", {"status": "instrumental"}), ("Settled by hand", {"status": "none", "locked": True}),
        ("Looked for, none found", {"status": "none"}),
    ):  # fmt: skip
        track = h.song(db, title)
        track.lyrics_status = "none"
        db.add(TrackLyrics(track_id=track.id, **lyrics))
    sung_without_words = h.song(db, "No words")
    guessed = h.song(db, "Perhaps no words")
    db.add(TrackLanguage(track_id=sung_without_words.id, language="zxx", source="user", status="known"))
    db.add(
        TrackLanguage(track_id=guessed.id, language="zxx", source="title", status="inferred", confidence=0.6)
    )
    db.commit()
    none = {"None", "Unknown", "Looked for, none found", "Perhaps no words"}
    assert lib.found(db, "lyrics") == none
    assert lib.found(db, "synced_lyrics") == {*none, "Plain"}


def test_fingerprint_and_analysis_are_those_of_the_file_as_it_is_now(db: Session) -> None:
    done = h.song(db, "Analyzed", bpm=120.0)
    changed = h.song(db, "Changed since", bpm=120.0)
    h.song(db, "Not analyzed", file=True)
    h.song(db, "Part of a compilation")  # no file of its own: it can't have either, so it isn't counted
    lib.fingerprint(db, done, changed)
    lib.set_file(db, changed, size_bytes=2000)
    assert lib.found(db, "analysis") == {"Changed since", "Not analyzed"}
    assert lib.found(db, "fingerprint") == {"Changed since", "Not analyzed"}


def test_contradictions(db: Session) -> None:
    album, other = h.make_album(db, "Record", "Band"), h.make_album(db, "Other", "Band")

    def numbered(title: str, number: int | None, disc: int | None, on: object = album) -> Track:
        track = h.song(db, title, artist="Band", album=on)  # type: ignore[arg-type]
        track.track_number, track.disc_number = number, disc
        db.commit()
        return track

    numbered("One", 1, None)
    numbered("Also one", 1, 1)  # no disc is disc 1
    numbered("One on disc 2", 1, 2)
    numbered("One elsewhere", 1, 1, other)
    numbered("No number", None, None)
    numbered("No number either", None, None)
    assert lib.found(db, "same_number") == {"One", "Also one"}

    now = utcnow()
    h.song(db, "From the future", year=now.year + 2)
    h.song(db, "Next year", year=now.year + 1)
    h.song(db, "Too old", year=1066)
    for title, columns in (
        ("Original after release", {"original_year": 1990, "release_year": 1980}),
        ("Reissue", {"original_year": 1970, "release_year": 2005, "release_date": date(2005, 5, 1)}),
        ("Two years", {"release_year": 2005, "release_date": date(2006, 1, 1)}),
    ):
        record = h.make_album(db, title, "Band")
        for key, value in columns.items():
            setattr(record, key, value)
        h.song(db, title, artist="Band", album=record)
    assert lib.found(db, "impossible_dates") == {
        "From the future",
        "Too old",
        "Original after release",
        "Two years",
    }


def test_numbers_that_disagree_or_are_used_twice(db: Session) -> None:
    for title, tags, matched in (
        ("Same, written differently", {"isrc": "US-RC1-76-07839"}, {"isrc": "USRC17607839"}),
        ("Other ISRC", {"isrc": "USRC17607839"}, {"isrc": "GBAYE0601498"}),
        ("Only one knows it", {"isrc": "USRC17607839"}, {"title": "x"}),
        ("Other recording", {"mb_recording_id": "a"}, {"mb_recording_id": "b"}),
    ):
        track = h.song(db, title)
        db.add(TrackSource(track_id=track.id, source="embedded", values=tags))
        db.add(TrackSource(track_id=track.id, source="musicbrainz", values=matched))
    db.commit()
    assert lib.found(db, "sources_disagree") == {"Other ISRC", "Other recording"}

    for title, isrc, here in (("A", "X1", True), ("B", "X1", True), ("C", "X2", True), ("D", "X2", False)):
        track = h.song(db, title, available=here)
        track.isrc = isrc
    db.commit()
    assert lib.found(db, "shared_identifier") == {"A", "B"}  # C's twin can't be played any more


def test_relationships_matches_and_duplicates(db: Session) -> None:
    cover, sure, unsure = h.song(db, "A cover?"), h.song(db, "Confirmed"), h.song(db, "Match to confirm")
    of = h.work(db, "Song", sure)
    db.add(
        RecordingRelationship(track_id=cover.id, kind="recording_of", composition_id=of.id, confidence=0.6)
    )
    db.add(TrackEnrichment(track_id=unsure.id, provider="musicbrainz", status="review"))
    db.add(TrackEnrichment(track_id=sure.id, provider="musicbrainz", status="matched"))
    db.commit()
    assert lib.found(db, "relationships") == {"A cover?"}
    assert lib.found(db, "match_review") == {"Match to confirm"}

    tracks = {n: h.song(db, n) for n in ("a1", "a2", "b1", "b2", "c1", "c2", "d1", "d2", "e1", "e2")}
    lib.duplicates(db, 1, (tracks["a1"], tracks["a2"]))
    lib.duplicates(db, 2, (tracks["b1"], tracks["b2"]))
    lib.duplicates(db, 3, (tracks["c1"], tracks["c2"]))
    lib.duplicates(db, 4, (tracks["d1"], tracks["d2"]))  # other versions of one song: not duplicates
    lib.duplicates(db, 1, (tracks["e1"], tracks["e2"]), status="resolved")
    assert lib.found(db, "duplicate_files") == {"a1", "a2", "b1", "b2"}
    assert lib.found(db, "possible_duplicates") == {"c1", "c2"}


def test_artists_and_albums_that_may_be_one(db: Session) -> None:
    def artist(name: str, mbid: bool = False) -> Artist:
        row = Artist(
            name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=uuid4() if mbid else None
        )
        db.add(row)
        db.flush()
        h.song(db, f"by {name}{' (known)' if mbid else ''}", artist=row)
        return row

    artist("Sonic"), artist("Sonic", mbid=True)
    artist("The Waves"), artist("Waves")
    artist("AC/DC"), artist("ACDC")
    prince, symbol = artist("Prince"), artist("The Symbol")
    db.add(ArtistAlias(artist_id=prince.id, name_normalized="the symbol"))
    artist("Alone")
    artist("\u6d77"), artist("\u5c71")  # names in other scripts aren't squeezed to nothing
    db.commit()
    groups = twins.described(db, "artists", twins.artists(db))
    assert {(g.reason, frozenset(e["name"] for e in g.entries)) for g in groups} == {
        ("same_name", frozenset({"Sonic"})), ("spelling", frozenset({"The Waves", "Waves"})),
        ("spelling", frozenset({"AC/DC", "ACDC"})), ("alias", frozenset({"Prince", "The Symbol"})),
    }  # fmt: skip
    assert not any(g.different_ids for g in groups)
    assert lib.found(db, "duplicate_artists") == {
        "by Sonic", "by Sonic (known)", "by The Waves", "by Waves", "by AC/DC", "by ACDC", "by Prince", "by The Symbol",
    }  # fmt: skip

    def album(title: str, by: Artist, mbid: bool = False) -> None:
        row = Album(title=title, title_normalized=title.lower(), album_artist_id=by.id,
                    musicbrainz_release_id=uuid4() if mbid else None)  # fmt: skip
        db.add(row)
        db.flush()
        h.song(db, f"on {title} {row.id}", artist=by, album=row)

    album("Greatest hits", prince), album("Greatest Hits!", prince), album("Greatest hits", symbol)
    album("Editions", prince, mbid=True), album("Editions", prince, mbid=True)
    h.make_album(db, "Empty", prince), h.make_album(db, "Empty!", prince)
    db.commit()
    (one,) = twins.described(db, "albums", twins.albums(db))
    assert {e["name"] for e in one.entries} == {
        "Greatest hits",
        "Greatest Hits!",
    } and one.reason == "spelling"
    assert all(e["detail"] == "Prince" and e["tracks"] == 1 for e in one.entries)
    assert len(lib.found(db, "duplicate_albums")) == 2


def test_files_that_are_gone(db: Session) -> None:
    gone, fine, second, unreadable = (
        h.song(db, n, file=True) for n in ("Gone", "Fine", "Second file gone", "Broken")
    )
    lib.set_file(db, gone, status="missing")
    gone.available = False
    lib.add_file(db, second, status="missing")
    lib.set_file(db, unreadable, status="unreadable")
    binned = h.song(db, "In the bin", file=True)
    lib.set_file(db, binned, status="missing")
    binned.available, binned.deleted_at = False, utcnow()
    fine.available = True
    db.commit()
    assert lib.found(db, "missing_files") == {"Gone", "Second file gone"}
    assert lib.found(db, "unreadable_files") == {"Broken"}


def test_what_one_person_plays(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    now = utcnow()
    names = ("Often", "Twice", "Long ago", "Never", "New", "New and heard", "Big", "Big and liked")
    tracks = {n: h.song(db, n, artist=f"Artist of {n}", album=f"Album of {n}", file=True) for n in names}
    known = tracks["Often"].album  # an album ana knows in part
    never = h.song(db, "Never 2", artist="Artist of Often", album=known)
    for track in (*tracks.values(), never):
        track.added_at = OLD
    for n in ("New", "New and heard"):
        tracks[n].added_at = now - timedelta(days=5)
    for n in ("Big", "Big and liked"):
        lib.set_file(db, tracks[n], size_bytes=checks.LARGE_BYTES)
    lib.set_file(db, tracks["New"], size_bytes=checks.LARGE_BYTES)
    lib.played(db, ana, {
        n: (tracks[n], plays, now - timedelta(days=days)) for n, plays, days in (
            ("Often", 10, 3), ("Twice", 2, 20), ("Long ago", 5, 400), ("New and heard", 1, 1), ("Big", 2, 30),
            ("Big and liked", 3, 30))
    })  # fmt: skip
    lib.played(db, ben, {"Never": (tracks["Never"], 99, now)})  # somebody else's plays say nothing about ana
    db.commit()
    assert lib.found(db, "never_played", ana) == {"Never", "Never 2", "New"}
    assert lib.found(db, "new_never_played", ana) == {"New"}
    assert lib.found(db, "recently_added", ana) == {"New", "New and heard"}
    assert lib.found(db, "rarely_played", ana) == {"Twice", "Big"}
    assert lib.found(db, "frequently_played", ana) == {"Often"}
    assert lib.found(db, "not_played_lately", ana) == {"Long ago"}
    assert lib.found(db, "large_rarely_played", ana) == {"Big"}
    assert lib.found(db, "artists_never_played", ana) == {"Never", "New"}
    assert lib.found(db, "albums_never_played", ana) == {"Never", "New"}
    assert lib.found(db, "explore_albums", ana) == {"Never 2"}
    assert lib.found(db, "never_played", ben) == {*names, "Never 2"} - {"Never"}
    nobody = h.make_user(db, "cleo")
    assert lib.found(db, "never_played", nobody) == {*names, "Never 2"}
    assert lib.found(db, "frequently_played", nobody) == lib.found(db, "forgotten_favorites", nobody) == set()

    lib.downloaded(db, ana, tracks["Never"], now)
    lib.downloaded(db, ana, tracks["Twice"], now)
    lib.downloaded(db, ana, tracks["New"], now, state="skipped")  # it was there already
    lib.downloaded(db, ben, never, now)
    assert lib.found(db, "got_never_played", ana) == {"Never"}


def test_suggestions_leave_out_what_somebody_does_not_want(db: Session) -> None:
    from sonara.services.versions import prefs

    ana = h.make_user(db, "ana")
    h.song(db, "Fine", artist="One")
    hidden = h.song(db, "Hidden", artist="Two")
    by_hidden = h.song(db, "By a hidden artist", artist="Three")
    h.song(db, "A remix", artist="Four", versions=["remix"])
    artist = by_hidden.artist_links[0].artist_id
    db.add(RecommendationHide(user_id=ana.id, entity_type="track", entity_id=hidden.id))
    db.add(RecommendationHide(user_id=ana.id, entity_type="artist", entity_id=artist))
    db.commit()
    prefs.save(db, ana, {"excluded_types": ["remix"]})
    db.commit()
    everything = {"Fine", "Hidden", "By a hidden artist", "A remix"}
    assert lib.found(db, "artists_never_played", ana) == lib.found(db, "new_never_played", ana) == everything
    assert lib.found(db, "explore_artists", ana) == lib.found(db, "explore_new", ana) == {"Fine"}


def test_restricted_people_find_only_what_they_see(db: Session) -> None:
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    clean, loud = h.song(db, "Clean"), h.song(db, "Loud", explicit=True)
    for track in (clean, loud):
        track.isrc = "X1"
    db.commit()
    assert lib.found(db, "genre") == lib.found(db, "shared_identifier") == {"Clean", "Loud"}
    assert lib.found(db, "genre", kid) == {"Clean"}
    assert lib.found(db, "shared_identifier", kid) == set()  # the other one isn't mentioned


def test_quality(db: Session) -> None:
    names = ("Below", "Temporary", "Better one found", "No profile", "Not looked at", "Fake", "Fake, said a manager",
             "Real", "Analyzed before it changed")  # fmt: skip
    t = {n: h.song(db, n, file=True) for n in names}
    for track in t.values():
        lib.set_file(db, track, lossless=True, media_version="1")
    lib.quality(db, t["Below"], "below_minimum")
    lib.quality(db, t["Temporary"], "acceptable", temporary=True)
    lib.quality(db, t["Better one found"], "acceptable", upgrade_available=True)
    lib.quality(db, t["No profile"], "no_profile")
    for n in ("Fake", "Fake, said a manager", "Real", "Analyzed before it changed"):
        lib.quality(db, t[n], "preferred")
    lib.deep_analysis(db, t["Fake"], "likely_lossy_origin")
    lib.deep_analysis(
        db, t["Fake, said a manager"], "no_indicators", authenticity_override="likely_lossy_origin"
    )
    lib.deep_analysis(db, t["Real"], "likely_lossy_origin", authenticity_override="confirmed_by_source")
    lib.deep_analysis(db, t["Analyzed before it changed"], "likely_lossy_origin", content_version="0")
    lossy = h.song(db, "An MP3", file=True)
    lib.deep_analysis(db, lossy, "likely_lossy_origin")
    assert lib.found(db, "below_quality") == {"Below"}
    assert lib.found(db, "temporary_quality") == {"Temporary"}
    assert lib.found(db, "upgrade_available") == {"Better one found"}
    assert lib.found(db, "no_quality_profile") == {"No profile"}
    assert lib.found(db, "quality_not_assessed") == {"Not looked at", "An MP3"}
    assert lib.found(db, "suspected_conversion") == {"Fake", "Fake, said a manager"}
    assert lib.found(db, "quality_not_analyzed") == {
        "Below", "Temporary", "Better one found", "No profile", "Not looked at", "Analyzed before it changed",
    }  # fmt: skip


def test_every_check_can_be_counted_and_explains_itself(db: Session) -> None:
    ana = h.make_user(db, "ana")
    h.small_library(db)
    for check in checks.CHECKS.values():
        assert check.sentence.endswith(".") and check.label[0].isupper() and check.group in checks.GROUPS
        n = db.scalar(select(func.count(Track.id)).where(checks.condition(checks.Reader(db, ana), check)))
        assert n is not None and n <= 12, check.key
    assert sum(c.weight for c in checks.PARTS) == 100
