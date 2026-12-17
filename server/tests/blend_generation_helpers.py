"""Helpers for the tests of making playlists, discoveries and kept playlists (Phase 42), on top of ``blend_helpers``.

* ``desk(monkeypatch)``: stands in for what other areas decide (votes, what people added, what tastes have in common,
  building profiles, extensions). Change its fields and the next plan sees it.
* ``scene(db, "rock", artists=4, each=5)``: a genre with artists and tracks; ``fan(scene, …)`` a profile of someone who
  likes it.
* ``plan(db, blend, seed=…, settings…)``: work out a playlist without storing it.
* ``generate(db, blend, dispatched)``: ask for one and run the jobs.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    Blend,
    BlendEntry,
    BlendJob,
    ExternalRecording,
    Genre,
    Track,
    TrackArtist,
    TrackGenre,
)
from sonara.services.blend import config, curation, extensions, generate_plan, jobs, taste, voting
from sonara.services.blend import generate as generate_job
from sonara.services.blend.generate_facts import Facts
from sonara.services.blend.taste import analysis
from sonara.services.blend.taste.document import TasteProfile
from tests import blend_helpers as h

__all__ = [
    "Desk",
    "Scene",
    "desk",
    "facts",
    "fan",
    "generate",
    "keys",
    "pinned",
    "plan",
    "scene",
    "titles",
    "votes",
]


@dataclass
class Desk:
    blocked: voting.Blocked = field(default_factory=voting.Blocked)
    states: dict[str, voting.VoteState] = field(default_factory=dict)
    rows: list[curation.CuratedRow] = field(default_factory=list)
    applied: list[uuid.UUID] = field(default_factory=list)  # Blends ``curation.apply`` was called for
    bridges: list[analysis.Bridge] = field(default_factory=list)
    similar: dict[uuid.UUID, dict[uuid.UUID, float]] = field(default_factory=dict)  # artist → artists like it
    versions: dict[uuid.UUID, analysis.VersionChoice] = field(default_factory=dict)  # composition → choice
    waiting: int = 0  # profiles ``taste.ensure`` says aren't ready
    ensured: list[list[uuid.UUID]] = field(default_factory=list)
    answers: dict[str, list[extensions.Answer]] = field(default_factory=dict)  # extension kind → answers
    asked: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


def desk(monkeypatch: pytest.MonkeyPatch) -> Desk:
    out = Desk()

    def similar(db: Session, ids: Iterable[uuid.UUID], *, limit: int = 50) -> dict[uuid.UUID, float]:
        found: dict[uuid.UUID, float] = {}
        for i in ids:
            found |= out.similar.get(i, {})
        return found

    def ensure(db: Session, ids: Iterable[uuid.UUID]) -> int:
        out.ensured.append(list(ids))
        return out.waiting

    def ask(db: Session, blend: Blend, kind: str, payload: Mapping[str, Any]) -> list[extensions.Answer]:
        if db.scalar(text("SELECT pg_current_xact_id_if_assigned()::text")) is not None:  # as the real one
            raise RuntimeError("extensions are asked with everything committed and nothing locked")
        out.asked.append((kind, dict(payload)))
        return out.answers.get(kind, [])

    monkeypatch.setattr(voting, "blocked", lambda db, blend: out.blocked)
    monkeypatch.setattr(
        voting, "state", lambda db, blend, keys: {k: out.states.get(k, voting.VoteState()) for k in keys}
    )
    monkeypatch.setattr(curation, "rows", lambda db, blend: list(out.rows))
    monkeypatch.setattr(curation, "apply", lambda db, blend: out.applied.append(blend.id))
    monkeypatch.setattr(analysis, "bridges", lambda db, tastes, *, limit=50: out.bridges[:limit])
    monkeypatch.setattr(analysis, "similar_artists", similar)
    monkeypatch.setattr(
        analysis, "group_version", lambda db, tastes, work_id, *, allow_two=False: out.versions.get(work_id)
    )
    monkeypatch.setattr(taste, "ensure", ensure)
    monkeypatch.setattr(extensions, "run", ask)
    return out


def votes(state: str = "open", **numbers: int) -> voting.VoteState:
    return voting.VoteState(state=state, **{"eligible": 2, **numbers})  # type: ignore[arg-type]


def pinned(track: Track, *, kind: str = "pinned", position: int | None = None) -> curation.CuratedRow:
    """A track someone pinned, or added by hand (``kind="added"``)."""
    return curation.CuratedRow(
        key=f"t:{track.id}", kind=kind, reason="pinned" if kind == "pinned" else "curated", position=position,
        sources={"members": []}, title=track.title, artist="Artist", duration_ms=track.duration_ms,
    )  # fmt: skip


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
