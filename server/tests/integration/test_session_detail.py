"""What was in one listening session (``timemachine/session_detail``): artists, genres, repeats, how plays ended and the
energy through it, for what the person may see. Nothing contacts the internet."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.models import Track
from sonara.services.analytics.catalog import FullCatalog
from sonara.services.timemachine import history, session_detail
from tests.blend_helpers import Play, make_external, make_user, seed_events, song

pytestmark = pytest.mark.integration

START = datetime(2025, 5, 2, 18, tzinfo=UTC)
LENGTH = 200_000


def _evening(*parts: tuple[Track, int, str], **last: object) -> list[Play]:
    """Plays one after another: (track, listened ms, "play" | "skip")."""
    out, at = [], START
    for track, ms, how in parts:
        out.append(Play(at=at, track=track, played_ms=ms, counted=how != "skip", skipped=how == "skip",
                        completed=how != "skip" and ms >= 0.9 * LENGTH))  # fmt: skip
        at += timedelta(milliseconds=ms + 5_000)
    for name, value in last.items():
        setattr(out[-1], name, value)
    return out


def test_what_was_in_a_session(db: Session) -> None:
    ana = make_user(db, "ana", tz="UTC")
    calm = song(db, "Calm", artist="Nova", genres=["Ambient test"], energy=0.2)
    loud = song(db, "Loud", artist="Iris", genres=["Rock test"], energy=0.9)
    plain = song(db, "Plain", artist="Iris")
    ids = seed_events(db, ana, [
        *_evening((calm, LENGTH, "play"), (calm, LENGTH, "play"), (plain, 8_000, "skip"), (loud, 100_000, "play"),
                  (loud, LENGTH, "play"), (loud, LENGTH, "play")),
        Play(at=START + timedelta(minutes=20), external=make_external(db, "Elsewhere", "Someone"), title="Elsewhere",
             played_ms=LENGTH),
    ])  # fmt: skip
    sc = history.scope(db, ana)
    detail = session_detail.read(db, sc, ids[0])
    assert len(detail.events) == 7 and not detail.truncated and detail.hidden == 0
    assert detail.unmatched_plays == 1

    catalog = FullCatalog(db)
    parts = detail.breakdowns(catalog, ("artists", "genres"))
    names = catalog.labels("artists", parts["artists"].values)
    assert [(names[k], v.plays, v.skipped) for k, v, _ in parts["artists"].top(names=names)] == [
        ("Iris", 3, 1), ("Nova", 2, 0)]  # fmt: skip
    assert parts["genres"].coverage() == 1.0  # every play of a library recording has a genre here

    assert [(r.track_id, r.plays) for r in detail.repeated()] == [(loud.id, 3), (calm.id, 2)]
    ended = detail.outcomes()
    assert ended.pattern == [
        "completed",
        "completed",
        "skipped",
        "partial",
        "completed",
        "completed",
        "completed",
    ]
    assert ended.counts == {"completed": 5, "partial": 1, "skipped": 1, "continued": 0, "unknown": 0}

    energy = detail.energy(catalog)
    assert [p.energy for p in energy.points] == [0.2, 0.2, 0.9, 0.9, 0.9, None]  # the skip isn't one
    assert energy.coverage == round(5 / 6, 4) and energy.mean == pytest.approx(0.62)
    assert energy.trend == "rising" and energy.change == pytest.approx(0.7)


def test_energy_says_nothing_it_does_not_know(db: Session) -> None:
    ana = make_user(db, "ana", tz="UTC")
    known, plain = song(db, "Known", energy=0.5), song(db, "Plain")
    few = seed_events(
        db, ana, _evening((known, LENGTH, "play"), (known, LENGTH, "play"), (plain, LENGTH, "play"))
    )
    sc = history.scope(db, ana)
    catalog = FullCatalog(db)
    energy = session_detail.read(db, sc, few[0]).energy(catalog)
    assert (energy.mean, energy.trend, energy.change) == (0.5, None, None)
    bare = make_user(db, "ben", tz="UTC")
    none = seed_events(db, bare, _evening((plain, LENGTH, "play")))
    found = session_detail.read(db, history.scope(db, bare), none[0]).energy(catalog)
    assert (found.mean, found.coverage, found.trend) == (None, 0.0, None)


def test_hidden_recordings_are_left_out_and_counted(db: Session) -> None:
    ana = make_user(db, "ana", tz="UTC", hide_explicit=True)
    fine, hidden = song(db, "Fine", artist="Nova"), song(db, "Hidden", artist="Iris", explicit=True)
    ids = seed_events(
        db, ana, _evening((hidden, LENGTH, "play"), (hidden, LENGTH, "play"), (fine, LENGTH, "play"))
    )
    detail = session_detail.read(db, history.scope(db, ana), ids[0])
    assert detail.hidden == 2 and [e.track_id for e in detail.events] == [fine.id]
    assert detail.repeated() == []
    catalog = FullCatalog(db)
    found = detail.breakdowns(catalog, ("artists",))["artists"]
    assert [catalog.labels("artists", [k])[k] for k in found.values] == ["Nova"]


def test_somebody_elses_session_is_not_found(db: Session) -> None:
    ana, ben = make_user(db, "ana", tz="UTC"), make_user(db, "ben", tz="UTC")
    ids = seed_events(db, ana, _evening((song(db, "One"), LENGTH, "play")))
    with pytest.raises(NotFound):
        session_detail.read(db, history.scope(db, ben), ids[0])
