"""The catalog Insights counts over (``services/analytics``): every dimension of a recording, what is only suggested or
inferred, display names, and breakdowns by plays and by time. Nothing contacts the internet."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioFeatures,
    CompositionArtist,
    Genre,
    Mood,
    RecordingArtistCredit,
    RecordingVersionAssignment,
    Track,
    TrackLanguage,
    User,
)
from sonara.services.analytics.breakdown import breakdowns, histogram, means
from sonara.services.analytics.catalog import FULL_DIMENSIONS, NO_VERSION, Catalog, FullCatalog
from sonara.services.timemachine import analytics, history
from tests.blend_helpers import Play, make_external, make_track, make_user, seed_events, song, work

pytestmark = pytest.mark.integration


def _credit(
    db: Session, track: Track, role: str, name: str, artist: Artist | None = None, position: int = 0
) -> None:
    db.add(RecordingArtistCredit(track_id=track.id, artist_id=artist.id if artist else None, name=name, role=role,
                                 position=position))  # fmt: skip
    db.commit()


def _label(db: Session, track: Track, label: str) -> None:
    db.execute(update(Album).where(Album.id == track.album_id).values(label=label))
    db.commit()


def _names(catalog: FullCatalog, track: Track, dimension: str) -> list[str | None]:
    keys = catalog.facts([track.id])[track.id].values(dimension)
    return [catalog.labels(dimension, keys)[k] for k in keys]


@pytest.fixture
def ana(db: Session) -> User:
    return make_user(db, "ana")


def test_time_machine_reads_the_shared_catalog() -> None:
    assert analytics.Catalog is Catalog
    assert {"Catalog", "Distribution", "Features", "TrackFacts", "jensen_shannon"} <= set(analytics.__all__)


def test_record_labels_share_one_spelling(db: Session) -> None:
    tracks = [song(db, f"Song {n}", album=f"Album {n}") for n in range(4)]
    for track, label in zip(tracks, ("Sub Pop", "SUB POP ", "Sub Pop", "4AD"), strict=True):
        _label(db, track, label)
    bare = song(db, "Single")
    catalog = FullCatalog(db)
    facts = catalog.facts([t.id for t in [*tracks, bare]])
    assert facts[tracks[0].id].labels == facts[tracks[1].id].labels
    assert [_names(catalog, t, "labels") for t in tracks] == [["Sub Pop"]] * 3 + [["4AD"]]
    assert facts[bare.id].labels == ()


def test_credits_come_from_credits_works_and_tags(db: Session) -> None:
    track = song(db, "Sleeping", artist="Nova", featured=["Iris"])
    bob = db.scalar(select(Artist).where(Artist.name == "Iris"))
    _credit(db, track, "producer", "Max Vale")
    _credit(db, track, "producer", "Iris", position=1)  # the library's artist of that name
    _credit(db, track, "remixer", "MAX VALE")
    _credit(db, track, "songwriter", "Ada Reed")
    _credit(db, track, "featured", "Someone Unknown")  # not an artist of the library: nobody to show
    sung = work(db, "Sleeping", track)
    db.add(CompositionArtist(composition_id=sung.id, name="Ada Reed", role="songwriter"))
    db.add(CompositionArtist(composition_id=sung.id, name="J. Holt", role="composer", position=1))
    db.add(CompositionArtist(composition_id=sung.id, name="Not A Writer", role="arranger"))
    track.composer = "J. Holt; Lena Marsh"
    db.commit()

    catalog = FullCatalog(db)
    facts = catalog.facts([track.id])[track.id]
    assert bob is not None and facts.featured_artists == (str(bob.id),)
    assert facts.producers == ("n:max vale", str(bob.id))
    assert facts.remixers == ("n:max vale",)
    assert _names(catalog, track, "producers") == ["Max Vale", "Iris"]
    assert _names(catalog, track, "songwriters") == ["Ada Reed"]  # credited twice, counted once
    assert _names(catalog, track, "composers") == ["J. Holt", "Lena Marsh"]
    assert facts.works == (str(sung.id),) and _names(catalog, track, "works") == ["Sleeping"]


def test_languages_and_types_say_what_is_only_suggested(db: Session) -> None:
    known, inferred, unsure = (song(db, t) for t in ("Known", "Inferred", "Unsure"))
    db.add(TrackLanguage(track_id=known.id, language="sv", source="tag", status="known"))
    db.add(
        TrackLanguage(
            track_id=inferred.id, language="en", source="lyrics", status="inferred", confidence=0.97
        )
    )
    live, maybe, plain = (song(db, t) for t in ("Live", "Maybe", "Plain"))
    unchecked = song(db, "Unchecked")
    now = utcnow()
    for t in (live, maybe, plain):
        t.versions_checked_at = now
    for t, status in ((live, "confirmed"), (maybe, "suggested")):
        db.add(RecordingVersionAssignment(track_id=t.id, version_slug="live", status=status, origin="title",
                                          confidence=0.9))  # fmt: skip
    db.commit()
    facts = FullCatalog(db).facts([t.id for t in (known, inferred, unsure, live, maybe, plain, unchecked)])
    assert facts[known.id].languages == ("sv",) and facts[known.id].suggested("languages") == ()
    assert facts[inferred.id].languages == ("en",) and facts[inferred.id].suggested("languages") == ("en",)
    assert facts[unsure.id].languages == ()
    assert facts[live.id].version_types == ("live",) and facts[live.id].suggested("version_types") == ()
    assert facts[maybe.id].version_types == ("live",)
    assert facts[maybe.id].suggested("version_types") == ("live",)
    assert facts[plain.id].version_types == (NO_VERSION,)
    assert facts[unchecked.id].version_types == ()  # nobody looked yet: unknown, not "none"


def test_moods_activities_genres_and_sound(db: Session) -> None:
    feeling = db.scalar(select(Mood.slug).where(Mood.kind == "mood").order_by(Mood.slug).limit(1))
    doing = db.scalar(select(Mood.slug).where(Mood.kind == "activity").order_by(Mood.slug).limit(1))
    assert feeling and doing
    top = db.scalar(select(Genre).where(Genre.parent_id.is_(None)).order_by(Genre.name).limit(1))
    assert top is not None
    track = song(db, "Glow", genres=["Neon drift"], year=1987, moods=[feeling, doing], bpm=128.0, energy=0.82,
                 danceability=0.4, camelot="8A")  # fmt: skip
    db.execute(update(Genre).where(Genre.name == "Neon drift").values(parent_id=top.id))
    db.execute(update(AudioFeatures).values(loudness_lufs=-9.5, loudness_range_lu=6.2))
    db.commit()
    catalog = FullCatalog(db)
    facts = catalog.facts([track.id])[track.id]
    assert _names(catalog, track, "genres") == [top.name]
    assert _names(catalog, track, "subgenres") == ["Neon drift"]
    assert len(facts.moods) == len(facts.activities) == 1 and facts.moods != facts.activities
    assert (facts.year, facts.years, facts.decades, facts.keys) == (1987, ("1987",), ("1980s",), ("8A",))
    assert facts.sound == pytest.approx(
        {"bpm": 128.0, "energy": 0.82, "danceability": 0.4, "loudness": -9.5, "loudness_range": 6.2}
    )
    for dimension in FULL_DIMENSIONS:
        assert isinstance(facts.values(dimension), tuple)
    with pytest.raises(ValueError, match="unknown dimension"):
        facts.values("title")


def test_breakdowns_weigh_by_plays_or_time_and_say_how_much_is_known(db: Session, ana: User) -> None:
    duet = song(db, "Duet", artist="Nova", featured=["Iris"], languages=["en"], bpm=121.0)
    long = song(db, "Long one", artist="Nova", languages=["sv"], bpm=154.0, duration_ms=600_000)
    plain = make_track(db, "Plain", artist="Iris")
    elsewhere = make_external(db, "Elsewhere", "Someone")
    start = utcnow() - timedelta(days=2)
    seed_events(db, ana, [
        *(Play(at=start + timedelta(minutes=5 * n), track=duet, played_ms=200_000) for n in range(3)),
        Play(at=start + timedelta(hours=2), track=long, played_ms=600_000),
        Play(at=start + timedelta(hours=3), track=plain, played_ms=200_000),
        Play(at=start + timedelta(hours=4), track=plain, played_ms=5_000, counted=False, skipped=True),
        Play(at=start + timedelta(hours=5), external=elsewhere, title="Elsewhere", played_ms=100_000),
    ])  # fmt: skip
    sc = history.scope(db, ana)
    first, last = sc.today - timedelta(days=4), sc.today
    split = history.visible_rows(db, sc, history.recordings(db, sc, first, last, played_only=False))
    catalog = FullCatalog(db)
    facts = catalog.facts(split.tracks)
    parts = breakdowns(split.tracks, facts, ("artists", "languages", "labels"))

    artists = parts["artists"]
    names = catalog.labels("artists", artists.values)
    assert [(names[k], v.plays, round(share, 4)) for k, v, share in artists.top(names=names)] == [
        ("Nova", 4, 0.5), ("Iris", 4, 0.5)]  # fmt: skip
    assert artists.total("plays") == 8  # a duet counts for both: shares are of the sum
    assert (artists.plays, artists.coverage()) == (5, 1.0)
    iris = next(v for k, v in artists.values.items() if names[k] == "Iris")
    assert (iris.skipped, iris.events, iris.recordings) == (1, 5, 2)

    languages = parts["languages"]
    assert [k for k, _, _ in languages.top(weight="plays")] == ["en", "sv"]
    assert languages.amounts("time") == {"en": 600_000, "sv": 600_000}
    assert [k for k, _, _ in languages.top(weight="time")] == ["en", "sv"]  # equal: more plays first
    assert languages.coverage("plays") == 0.8
    assert languages.coverage("time") == round(1_200_000 / 1_405_000, 4)
    assert parts["labels"].coverage() == 0.0 and parts["labels"].top() == []
    assert languages.basis == "measured" and split.unmatched_plays == 1

    tempo, steps = histogram(split.tracks, facts, "bpm")
    assert tempo.basis == "estimated" and [s.key for s in steps] == ["120", "130", "140", "150"]
    assert tempo.amounts() == {"120": 3, "150": 1} and tempo.coverage() == 0.8
    average = means(split.tracks, facts)["bpm"]
    assert average.value == pytest.approx((3 * 121 + 154) / 4) and average.coverage == 0.8
    assert means(split.tracks, facts)["energy"].value is None
