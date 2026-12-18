"""Helpers for the tests of making playlists, discoveries and kept playlists (Phase 42), on top of ``blend_helpers``.

Votes, exclusions, what people added and pinned, profiles and extensions are the real ones: ``vote``, ``exclude``, ``add``
and ``pin`` write them as people do (``blend_voting_helpers``), ``blend_automation_helpers.blender`` answers as a module.

* ``desk(monkeypatch)``: what a test makes up itself, only where it says so: ``waiting`` (profiles ``taste.ensure`` says
  aren't ready, for the tests of waiting). Everything else is the real code.
* ``scene(db, "rock", artists=4, each=5)``: a genre with artists and tracks; ``fan(scene, …)`` a profile of someone who
  likes it.
* ``plan(db, blend, seed=…, settings…)``: work out a playlist without storing it.
* ``generate(db, blend, dispatched)``: ask for one and run the jobs.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    Blend,
    BlendCurated,
    BlendEntry,
    BlendExclusion,
    BlendJob,
    ExternalRecording,
    Genre,
    Track,
    TrackArtist,
    TrackGenre,
    User,
)
from sonara.services.blend import config, curation, exclusions, generate_plan, jobs, taste
from sonara.services.blend import generate as generate_job
from sonara.services.blend.generate_facts import Facts
from sonara.services.blend.taste.document import TasteProfile
from tests import blend_helpers as h
from tests import blend_voting_helpers as v

__all__ = [
    "Desk",
    "Scene",
    "add",
    "desk",
    "exclude",
    "facts",
    "fan",
    "generate",
    "keys",
    "pin",
    "plan",
    "scene",
    "titles",
    "vote",
]


@dataclass
class Desk:
    """``waiting``: how many profiles ``taste.ensure`` says aren't ready, as if their jobs never ended (None: the real
    answer, and the real jobs); ``ensured``: whom it was asked about."""

    waiting: int | None = None
    ensured: list[list[uuid.UUID]] = field(default_factory=list)


def desk(monkeypatch: pytest.MonkeyPatch) -> Desk:
    out = Desk()
    real = taste.ensure

    def ensure(db: Session, ids: Iterable[uuid.UUID]) -> int:
        asked = list(ids)
        out.ensured.append(asked)
        return (
            real(db, asked) if out.waiting is None else out.waiting
        )  # (a number: no profile job is asked for)

    monkeypatch.setattr(taste, "ensure", ensure)
    return out


def vote(
    db: Session, blend: Blend, who: User, what: Track | ExternalRecording | str, value: str, **more: Any
) -> None:
    """``who`` says ``value`` about ``what`` here, as on the Blend's page (committed)."""
    v.say(db, blend, who, what, value, **more)


def exclude(
    db: Session, blend: Blend, kind: str, ref: str, *, who: User | None = None, by: User | None = None
) -> BlendExclusion:
    """Leave something out: for ``who`` only, or for everyone (the Blend's own rule, made by ``by``)."""
    member = h.member(db, blend, who) if who is not None else None
    actor = who or by
    assert actor is not None
    row = exclusions.add(db, blend, member, actor, kind, ref)
    db.commit()
    return row


def add(
    db: Session, blend: Blend, who: User, *music: Track | ExternalRecording, position: int | None = None
) -> list[BlendCurated]:
    """``who`` adds these by hand (the curated section, at ``position`` or at the end)."""
    rows, skipped = curation.add(
        db, blend, h.member(db, blend, who), [v.recording(m) for m in music], position=position
    )
    assert not skipped, skipped
    db.commit()
    return rows


def pin(db: Session, blend: Blend, who: User, *tracks: Track | str) -> None:
    """``who`` pins these (they must be in the current playlist)."""
    for track in tracks:
        curation.pin(db, blend, h.member(db, blend, who), v.key(track))
    db.commit()


@dataclass
class Scene:
    """Some artists of one genre with tracks."""

    genre: Genre
    artists: list[Artist]
    tracks: dict[uuid.UUID, list[Track]]  # artist id → tracks

    @property
    def all(self) -> list[Track]:
        return [t for a in self.artists for t in self.tracks[a.id]]


def scene(
    db: Session, name: str, *, artists: int = 4, each: int = 5, genre: str | None = None, year: int = 2015,
    **track: Any,
) -> Scene:  # fmt: skip
    """``artists`` artists with ``each`` tracks in a genre of its own, written at once (``track``: columns of the
    tracks)."""
    row = h.genre(db, genre or f"{name} music")
    people = [
        Artist(name=f"{name} {n}", sort_name=f"{name} {n}", name_normalized=f"{name} {n}".lower())
        for n in range(artists)
    ]
    db.add_all(people)
    db.flush()
    tracks: dict[uuid.UUID, list[Track]] = {}
    for artist in people:
        songs = [f"{artist.name} song {i}" for i in range(each)]
        tracks[artist.id] = [
            Track(
                **{
                    "title": t,
                    "title_normalized": t.lower(),
                    "duration_ms": 200_000,
                    "release_year": year,
                    **track,
                }
            )
            for t in songs
        ]
        db.add_all(tracks[artist.id])
        db.flush()
        for t in tracks[artist.id]:
            db.add(TrackArtist(track_id=t.id, artist_id=artist.id, role="primary", position=0))
            db.add(TrackGenre(track_id=t.id, genre_id=row.id, source="embedded"))
    db.commit()
    return Scene(row, people, tracks)


def fan(where: Scene, *, knows: int | None = None, start: int = 0, **profile: Any) -> TasteProfile:
    """Someone who likes this scene: all its artists, and the first ``knows`` tracks of each (None: every one)."""
    tracks: dict[Any, float] = {}
    for n, artist in enumerate(where.artists):
        for i, track in enumerate(where.tracks[artist.id][start:][:knows]):
            tracks[track] = max(0.3, 0.9 - 0.04 * n - 0.03 * i)
    given = {
        "tracks": tracks,
        "artists": {a: 1.0 - 0.1 * n for n, a in enumerate(where.artists)},
        "genres": {where.genre: 1.0},
        **profile,
    }
    return h.make_profile(**given)


def plan(
    db: Session, blend: Blend, *, seed: int = 1, now: datetime | None = None, entries: Sequence[BlendEntry] | None = None,
    **changes: Any,
) -> generate_plan.Plan:  # fmt: skip
    """The playlist these settings would give (``changes``: ``mode``, ``weighting``, ``rules``, ``voting`` to change)."""
    settings = config.apply(config.load(blend), changes) if changes else config.load(blend)
    return generate_plan.make(
        db, blend, settings, generate_job.current(db, blend) if entries is None else entries, seed=seed,
        now=now or utcnow(),
    )  # fmt: skip


def keys(rows: Iterable[Any]) -> list[str]:
    return [getattr(r, "recording_key", None) or r.key for r in rows]


def titles(rows: Iterable[Any]) -> list[str]:
    return [r.title for r in rows]


def facts(key: str, **values: Any) -> Facts:
    """A recording for tests without a database (``artists=("a",)``, ``genres={"g"}``, …)."""
    frozen = {
        k: frozenset(v)
        for k, v in values.items()
        if k in ("genres", "moods", "languages", "versions", "same")
    }
    given = {"title": key, "duration_ms": 200_000, "here": True, "track_id": uuid.uuid4(), **values, **frozen}
    return Facts(key=key, **given)


def external(db: Session, title: str, artist: str = "Outside Band", **values: Any) -> ExternalRecording:
    row = h.make_external(db, title, [artist])
    for name, value in values.items():
        setattr(row, name, value)
    db.commit()
    return row


def generate(
    db: Session,
    blend: Blend,
    dispatched: list[tuple[str, dict[str, Any]]],
    trigger: str = "manual",
    **kwargs: Any,
) -> BlendJob:
    """Ask for a playlist, run the jobs and return the generation as it ended."""
    h.set_settings(db, manual_cooldown_minutes=0)
    job = jobs.request_refresh(db, blend, trigger, **kwargs)
    assert job is not None
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    found = db.get(BlendJob, job.id)
    assert found is not None
    return found
