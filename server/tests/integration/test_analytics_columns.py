"""One dimension of the catalog at a time (``analytics.columns``) says the same of every recording as the whole catalog does."""

from __future__ import annotations

import random

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    CompositionArtist,
    Mood,
    RecordingArtistCredit,
    RecordingRelationship,
    RecordingVersionAssignment,
    Track,
    TrackLanguage,
)
from sonara.services.analytics import buckets
from sonara.services.analytics.catalog import FULL_DIMENSIONS, FULL_FEATURES, FullCatalog
from sonara.services.analytics.columns import COLUMNS, Columns
from tests.blend_helpers import genre, song, work

pytestmark = pytest.mark.integration


def library(db: Session, rng: random.Random) -> list[Track]:
    """Recordings about which all sorts of things are known, half known or not known."""
    rock = genre(db, "Column rock")
    genres = [rock, genre(db, "Column punk", rock), genre(db, "Column pop")]
    moods = [
        db.scalar(select(Mood.slug).where(Mood.kind == k).order_by(Mood.slug).limit(1))
        for k in ("mood", "activity")
    ]
    tracks = []
    for n in range(24):
        sound = rng.random() < 0.7
        tracks.append(song(
            db, f"Column {n}", artist=f"Artist {n % 5}", album=f"Album {n % 7}" if rng.random() < 0.8 else None,
            featured=[f"Artist {(n + 2) % 5}"] if rng.random() < 0.3 else (), genres=rng.sample(genres, rng.randrange(3)),
            year=rng.choice((None, 1987, 2004, 2019)), moods=[m for m in moods if m and rng.random() < 0.5],
            bpm=rng.uniform(60, 190) if sound else None, energy=rng.random() if sound else None,
            danceability=rng.choice((None, rng.random())) if sound else None,
            camelot=rng.choice((None, "8A", "3B")) if sound else None,
        ))  # fmt: skip
    for album in db.scalars(select(Album)):
        album.label = rng.choice((None, "Sub Pop", "SUB POP ", "4AD", "  "))
        album.album_type = rng.choice(("album", "single", "ep"))
        album.original_year = rng.choice((None, None, 1971))
    names = ["Max Vale", "MAX VALE", "Artist 1", "Ada Reed"]
    for track in tracks:
        for role in rng.sample(
            ("producer", "remixer", "songwriter", "composer", "featured"), rng.randrange(4)
        ):
            db.add(RecordingArtistCredit(track_id=track.id, name=rng.choice(names), role=role, position=0))
        if rng.random() < 0.3:
            track.composer = "J. Holt; Ada Reed"
        if rng.random() < 0.4:
            status, trust = rng.choice((("known", None), ("inferred", 0.97), ("inferred", 0.2)))
            db.add(TrackLanguage(track_id=track.id, language=rng.choice(("en", "SV")), source="lyrics", status=status,
                                 confidence=trust))  # fmt: skip
        if rng.random() < 0.6:
            track.versions_checked_at = utcnow()
        for slug in rng.sample(("live", "cover", "remix"), rng.randrange(3)):
            db.add(RecordingVersionAssignment(
                track_id=track.id, version_slug=slug, status=rng.choice(("confirmed", "suggested", "rejected")),
                origin="title", confidence=0.9))  # fmt: skip
    # an edit counts for who performed the original
    db.add(RecordingRelationship(track_id=tracks[5].id, related_track_id=tracks[0].id, kind="derived_from",
                                 status="confirmed", origin="user", confidence=1.0))  # fmt: skip
    db.commit()
    sung = work(db, "Column song", tracks[1], tracks[2])
    writer = db.scalar(select(Artist).where(Artist.name == "Artist 3"))
    db.add(
        CompositionArtist(
            composition_id=sung.id,
            name="Artist 3",
            artist_id=writer.id if writer else None,
            role="songwriter",
        )
    )
    db.add(CompositionArtist(composition_id=sung.id, name="J. Holt", role="composer", position=1))
    db.commit()
    return tracks


@pytest.mark.parametrize("seed", range(4))
def test_one_dimension_at_a_time_says_what_the_catalog_says(db: Session, seed: int) -> None:
    tracks = [t.id for t in library(db, random.Random(seed))]
    facts = FullCatalog(db).facts(tracks)
    for order in (
        COLUMNS,
        tuple(reversed(COLUMNS)),
    ):  # what is read together doesn't depend on what is asked first
        columns = Columns(db)
        known = 0
        for dimension in order:
            found = columns.of(dimension, tracks)
            assert list(found) == tracks
            for track in tracks:
                if dimension in FULL_DIMENSIONS:
                    want = facts[track].values(dimension)
                else:
                    step = buckets.bucket_of(dimension, facts[track].sound.get(dimension))
                    want = (step.key,) if step else ()
                known += len(want)
                assert sorted(found[track]) == sorted(want), (dimension, track)
        assert known > 100
        for dimension in ("version_types", "languages"):
            unsure = columns.suggested(dimension, tracks)
            alone = {t for t in tracks if facts[t].values(dimension)
                     and set(facts[t].suggested(dimension)) == set(facts[t].values(dimension))}  # fmt: skip
            assert unsure == alone, dimension
    assert set(COLUMNS) == {*FULL_DIMENSIONS, *FULL_FEATURES}


def test_names_and_unknown_dimensions(db: Session) -> None:
    track = song(db, "Named", artist="Nova", album="First")
    columns = Columns(db)
    (artist,) = columns.of("artists", [track.id])[track.id]
    assert columns.labels("artists", [artist]) == {artist: "Nova"}
    assert columns.suggested("artists", [track.id]) == set()
    with pytest.raises(ValueError, match="unknown dimension"):
        columns.of("smell", [track.id])
