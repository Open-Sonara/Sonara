"""Per-source track metadata and precedence resolution.

Every source's view of a track is stored in ``track_sources`` (embedded tags, the filename, and later
MusicBrainz or Last.fm). The effective value of each field is resolved by the configured precedence:

1. fields a person locked (never overwritten),
2. ``authoritative`` - identifier-verified provider data (e.g. MusicBrainz matched by recording id/ISRC),
3. ``embedded`` - the file's own tags,
4. ``enrichment`` - provider data matched by search,
5. ``inferred`` - guesses such as a title taken from the filename.

Items 2-5 can be reordered in the ``metadata`` settings group.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.models import TrackSource
from sonara.services.library.tags import AudioMetadata
from sonara.services.metadata.genres import source_keys

CATEGORIES = ("authoritative", "embedded", "enrichment", "inferred")
DEFAULT_PRECEDENCE: tuple[str, ...] = CATEGORIES

# Fields resolved per track. Groups resolve together from one source so an album's identity is never
# assembled from two different releases.
ARTIST_GROUP = ("artists", "mb_artist_ids")
ALBUM_GROUP = ("album", "album_artists", "compilation", "mb_release_id", "mb_release_group_id")
SINGLE_FIELDS = (
    "title",
    "featured_artists",
    "track_number",
    "track_total",
    "disc_number",
    "disc_total",
    "year",
    "date",
    "original_year",
    "isrc",
    "composer",
    "label",
    "explicit",
    "mb_recording_id",
    "album_type",
    "language",
)


def category(source: str, verified: bool) -> str:
    if source == "embedded":
        return "embedded"
    if source == "filename":
        return "inferred"
    return "authoritative" if verified else "enrichment"


def _present(value: Any) -> bool:
    return value is not None and value != "" and value != []


def embedded_values(meta: AudioMetadata) -> dict[str, Any]:
    values: dict[str, Any] = {
        "title": meta.title,
        "artists": list(meta.artists),
        "album": meta.album,
        "album_artists": list(meta.album_artists),
        "compilation": meta.compilation or None,
        "track_number": meta.track_number,
        "track_total": meta.track_total,
        "disc_number": meta.disc_number,
        "disc_total": meta.disc_total,
        "year": meta.year,
        "date": meta.date,
        "original_year": meta.original_year,
        "isrc": meta.isrc,
        "composer": meta.composer,
        "label": meta.label,
        "explicit": meta.explicit,
        "mb_recording_id": meta.mb_recording_id,
        "mb_release_id": meta.mb_release_id,
        "mb_release_group_id": meta.mb_release_group_id,
        "mb_artist_ids": list(meta.mb_artist_ids),
        "genres": list(meta.genres),
        "moods": list(meta.moods),
        "languages": list(meta.languages),
    }
    return {k: v for k, v in values.items() if _present(v)}


@dataclass(slots=True)
class SourceValues:
    source: str
    verified: bool
    values: dict[str, Any]

    @property
    def category(self) -> str:
        return category(self.source, self.verified)


@dataclass(slots=True)
class Resolved:
    values: dict[str, Any] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)  # field -> source name
    categories: dict[str, str] = field(default_factory=dict)  # field -> category

    def from_authority(self, name: str) -> bool:
        return self.categories.get(name) == "authoritative"


def save_source(
    db: Session, track_id: uuid.UUID, source: str, values: dict[str, Any], *, verified: bool = False
) -> None:
    keys = source_keys(values.get("genres") or [])
    db.execute(
        insert(TrackSource)
        .values(track_id=track_id, source=source, verified=verified, values=values, genre_keys=keys)
        .on_conflict_do_update(
            index_elements=[TrackSource.track_id, TrackSource.source],
            set_={"verified": verified, "values": values, "genre_keys": keys},
        )
    )


def load_sources(db: Session, track_id: uuid.UUID) -> list[SourceValues]:
    return [
        SourceValues(row.source, row.verified, dict(row.values or {}))
        for row in db.execute(
            select(TrackSource.source, TrackSource.verified, TrackSource.values).where(
                TrackSource.track_id == track_id
            )
        )
    ]


def normalize_precedence(order: Sequence[str] | None) -> tuple[str, ...]:
    if not order:
        return DEFAULT_PRECEDENCE
    cleaned = [c for c in dict.fromkeys(order) if c in CATEGORIES]
    return tuple(cleaned + [c for c in CATEGORIES if c not in cleaned])


def resolve(sources: list[SourceValues], precedence: tuple[str, ...] = DEFAULT_PRECEDENCE) -> Resolved:
    rank = {c: i for i, c in enumerate(normalize_precedence(precedence))}
    ordered = sorted(sources, key=lambda s: (rank.get(s.category, len(rank)), s.source))
    out = Resolved()

    def take(names: tuple[str, ...], lead: str) -> None:
        for src in ordered:
            if _present(src.values.get(lead)):
                for name in names:
                    if _present(src.values.get(name)):
                        out.values[name] = src.values[name]
                        out.sources[name] = src.source
                        out.categories[name] = src.category
                return

    take(ARTIST_GROUP, "artists")
    take(ALBUM_GROUP, "album")
    for name in SINGLE_FIELDS:
        take((name,), name)
    return out
