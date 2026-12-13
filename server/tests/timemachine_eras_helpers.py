"""Listening-era test helpers (Phase 41, BE): a small library in two styles and synthetic histories. Nothing here
contacts the internet.

* ``make_genre(db, name)``, ``tag(db, tracks, genre)``: genres and track genres (source ``tags``).
* ``months((y, m), (y, m))``: the months between, inclusive; ``monthly(tracks, months, per_month)``: plays on
  consecutive days from the 1st at 20:00 UTC, cycling through ``tracks``.
* ``library(db)``: six rock tracks by Stone Road (album "Highway", 1975) and six synthwave tracks by Neon Grid
  (album "Night Drive", 2015); clears the library index cache.
* ``seed_two_eras(db, user, lib)``: 2022-2023 rock (12 plays a month), 2024 synthwave (14), 2025 synthwave (16).
* ``add_plays(db, user, plays)``: plays after the rollups were built, their months marked for the next build.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Genre, Track, TrackGenre, User
from sonara.services.discovery import library_index
from sonara.services.timemachine import aggregates
from tests.timemachine_helpers import Play, make_album, make_artist, make_track, seed_events

__all__ = ["add_plays", "library", "make_genre", "monthly", "months", "seed_two_eras", "tag"]


def make_genre(db: Session, name: str) -> Genre:
    found = db.scalar(select(Genre).where(Genre.slug == name.lower()))
    if found is not None:
        return found
    genre = Genre(name=name, slug=name.lower())
    db.add(genre)
    db.flush()
    return genre


def tag(db: Session, tracks: list[Track], genre: Genre) -> None:
    for t in tracks:
        db.add(TrackGenre(track_id=t.id, genre_id=genre.id, source="tags", confidence=1.0))
    db.commit()


def months(first: tuple[int, int], last: tuple[int, int]) -> list[tuple[int, int]]:
    out = []
    y, m = first
    while (y, m) <= last:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def monthly(tracks: list[Track], spans: list[tuple[int, int]], per_month: int) -> list[Play]:
    """``per_month`` plays a month on consecutive days, cycling through ``tracks``."""
    return [Play(datetime(y, m, 1 + i, 20, tzinfo=UTC), tracks[i % len(tracks)]) for y, m in spans
            for i in range(per_month)]  # fmt: skip


def library(db: Session) -> dict[str, Any]:
    """Six rock tracks from a 1975 album by Stone Road, six synthwave tracks from a 2015 album by Neon Grid."""
    rock, synth = make_genre(db, "Rock"), make_genre(db, "Synthwave")
    stone, neon = make_artist(db, "Stone Road"), make_artist(db, "Neon Grid")
    highway, grid = make_album(db, "Highway", stone), make_album(db, "Night Drive", neon)
    highway.original_year, highway.release_year = 1975, 1975
    grid.release_year = 2015
    db.commit()
    rock_tracks = [make_track(db, f"Rock {i}", artist=stone, album=highway) for i in range(6)]
    synth_tracks = [make_track(db, f"Synth {i}", artist=neon, album=grid) for i in range(6)]
    tag(db, rock_tracks, rock)
    tag(db, synth_tracks, synth)
    library_index.clear_cache()
    return {"rock": rock_tracks, "synth": synth_tracks, "stone": stone, "neon": neon, "highway": highway,
            "grid": grid, "rock_genre": rock, "synth_genre": synth}  # fmt: skip


def seed_two_eras(db: Session, user: User, lib: dict[str, Any]) -> None:
    """2022-2023 rock (12 plays a month), 2024 synthwave (14), 2025 synthwave (16, the last on 16 December)."""
    seed_events(db, user, monthly(lib["rock"], months((2022, 1), (2023, 12)), 12)
                + monthly(lib["synth"], months((2024, 1), (2024, 12)), 14)
                + monthly(lib["synth"], months((2025, 1), (2025, 12)), 16))  # fmt: skip


def add_plays(db: Session, user: User, plays: list[Play]) -> None:
    """New plays after the rollups were built: their months are marked for the next build, as recording does."""
    seed_events(db, user, plays)
    aggregates.invalidate_at(db, user.id, [p.at for p in plays], queue_job=False)
    db.commit()
