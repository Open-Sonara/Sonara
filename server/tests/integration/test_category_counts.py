"""The counts behind ``GET /languages`` and ``GET /metadata/review`` (``services/metadata/categories.py``), worked out by
hand and compared with the per-track functions they sum up: which language a track has, and which moods wait for review."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from sonara.models import MetadataLock, Mood, Track, TrackLanguage, TrackMood
from sonara.services import restrictions
from sonara.services.metadata import categories
from tests import insights_helpers as h

pytestmark = pytest.mark.integration


def _languages(db: Session, track: Track, *rows: tuple[str, str, str, float]) -> None:
    for language, source, status, confidence in rows:
        db.execute(insert(TrackLanguage).values(track_id=track.id, language=language, source=source, status=status,
                                                confidence=confidence))  # fmt: skip
    db.commit()


def _moods(db: Session, track: Track, *rows: tuple[Any, str, float]) -> None:
    for mood, source, confidence in rows:
        db.execute(
            insert(TrackMood).values(track_id=track.id, mood_id=mood, source=source, confidence=confidence)
        )
    db.commit()


def test_each_track_counts_once_per_language_it_really_has(db: Session) -> None:
    tracks = [h.song(db, f"Song {n}") for n in range(8)]
    _languages(
        db, tracks[0], ("en", "embedded", "known", 0.9), ("de", "title", "inferred", 0.9)
    )  # known wins
    _languages(
        db, tracks[1], ("fr", "user", "known", 1.0), ("en", "embedded", "known", 0.9)
    )  # a person's choice wins
    _languages(
        db, tracks[2], ("ja", "title", "inferred", 0.8), ("ko", "musicbrainz", "inferred", 0.7)
    )  # only the best
    _languages(
        db, tracks[3], ("ja", "title", "inferred", 0.5)
    )  # too weak to count, but not "nothing known" either
    _languages(db, tracks[4], ("en", "embedded", "known", 0.9), ("en", "musicbrainz", "known", 0.7),
               ("de", "embedded", "known", 0.9))  # fmt: skip
    _languages(db, tracks[5], ("en", "embedded", "known", 0.9))
    tracks[5].available = False
    db.commit()
    expected = [("en", 2), ("de", 1), ("fr", 1), ("ja", 1), ("und", 2)]  # nothing about 6 and 7
    assert categories.language_counts(db) == expected
    effective = categories.effective_languages(db, [t.id for t in tracks if t.available])
    assert sum(n for code, n in expected if code != "und") == sum(len(v) for v in effective.values())


def test_moods_wait_for_review_like_the_suggestions_say(db: Session) -> None:
    mood, other = db.scalars(
        select(Mood.id).where(Mood.kind == "mood").order_by(Mood.position).limit(2)
    ).all()
    activity = db.scalars(select(Mood.id).where(Mood.kind == "activity").limit(1)).one()
    waits, weak, sure, decided, two, locked, half_locked, gone = (h.song(db, f"M {n}") for n in range(8))
    _moods(db, waits, (mood, "analysis", 0.35))
    _moods(db, weak, (mood, "analysis", 0.34))
    _moods(db, sure, (mood, "analysis", 0.4), (mood, "embedded", 0.9))  # counts already
    _moods(db, decided, (mood, "analysis", 0.4), (mood, "dismissed", 0.0))
    _moods(db, two, (mood, "analysis", 0.4), (other, "rules", 0.45), (other, "dismissed", 0.0))
    _moods(db, locked, (mood, "analysis", 0.4))
    _moods(db, half_locked, (mood, "analysis", 0.4), (activity, "rules", 0.4))
    _moods(db, gone, (mood, "analysis", 0.4))
    gone.available = False
    db.add_all(
        MetadataLock(entity_type="track", entity_id=t.id, field="moods") for t in (locked, half_locked)
    )
    db.commit()
    counts = categories.review_counts(db)
    assert counts["moods"] == 3  # waits, two (the first one), half_locked (its activity)
    here = [t.id for t in (waits, weak, sure, decided, two, locked, half_locked)]
    assert set(categories.suggestions(db, here)) == {waits.id, two.id, half_locked.id}
    assert counts["unknown_language"] == 7


def test_restricted_people_get_the_counts_of_what_they_see(db: Session) -> None:
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    clean, explicit, silent = (
        h.song(db, "Clean"),
        h.song(db, "Loud", explicit=True),
        h.song(db, "L2", explicit=True),
    )
    _languages(db, clean, ("en", "embedded", "known", 0.9))
    _languages(db, explicit, ("en", "embedded", "known", 0.9))
    mood = db.scalars(select(Mood.id).where(Mood.kind == "mood").limit(1)).one()
    _moods(db, silent, (mood, "analysis", 0.4))
    assert categories.language_counts(db) == [("en", 2), ("und", 1)]
    assert categories.review_counts(db)["moods"] == 1
    with restrictions.scoped(db, kid):
        assert categories.language_counts(db) == [("en", 1)]
        assert categories.review_counts(db)["moods"] == categories.review_counts(db)["unknown_language"] == 0
