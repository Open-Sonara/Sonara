"""What a Rewind can be about besides all of somebody's listening: one artist or one genre (Phase 43, spec 58.34).

A scoped Rewind has the same periods, is stored once its period is over like the others (``rewind_reports.scope_key``:
``artist:<id>`` or ``genre:<id>``; ``""`` is the ordinary one) and counts the same plays: an artist's are those credited
to them (``statistics.credited_artists``), a genre's those of recordings with it or a genre below it.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Artist, Genre
from sonara.services.statistics import Reading

__all__ = ["KINDS", "Scope", "find", "parse", "visible"]

Kind = Literal["artist", "genre"]
KINDS: tuple[Kind, ...] = ("artist", "genre")


@dataclass(frozen=True)
class Scope:
    """One artist or genre of the library, as it is called now."""

    kind: Kind
    id: uuid.UUID
    name: str
    artwork_id: uuid.UUID | None = None

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}"

    def out(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": str(self.id), "name": self.name,
                "artwork_id": str(self.artwork_id) if self.artwork_id else None}  # fmt: skip

    def tracks(self, whole: Reading) -> set[uuid.UUID]:
        """The tracks of a period this is about (``whole``: the reading of all of it)."""
        if self.kind == "artist":
            return {track for track, artist in whole.credits if artist == self.id}
        from sonara.services.analytics.genres import GenreTree

        return whole.genre_tracks(GenreTree(whole.db).below(self.id))

    def narrow(self, whole: Reading) -> Reading:
        return whole.narrowed(self.tracks(whole))


def parse(key: str) -> tuple[Kind, uuid.UUID]:
    """The kind and id of ``artist:<id>`` or ``genre:<id>``."""
    kind, _, value = key.partition(":")
    for known in KINDS:
        if kind == known:
            try:
                return known, uuid.UUID(value)
            except ValueError:
                break
    raise ValidationFailed({"scope": ["use artist:<id> or genre:<id>"]})


def visible(db: Session, keys: Iterable[str]) -> set[str]:
    """Those of ``keys`` (``artist:<id>``, ``genre:<id>``) the library still has and the person may see."""
    wanted: dict[Kind, set[uuid.UUID]] = {"artist": set(), "genre": set()}
    for key in keys:
        kind, ident = parse(key)
        wanted[kind].add(ident)
    return {f"artist:{i}" for i in db.scalars(select(Artist.id).where(in_values(Artist.id, wanted["artist"])))} | {
        f"genre:{i}" for i in db.scalars(select(Genre.id).where(in_values(Genre.id, wanted["genre"])))}  # fmt: skip


def find(db: Session, key: str | None) -> Scope | None:
    """What ``key`` names (None: everything). NotFound when it doesn't exist or the person may not see it."""
    if not key:
        return None
    kind, ident = parse(key)
    if kind == "artist":
        artist = db.scalar(select(Artist).where(Artist.id == ident))
        if artist is None:
            raise NotFound("Artist not found.")
        return Scope(kind, artist.id, artist.name, artist.artwork_id)
    genre = db.scalar(select(Genre).where(Genre.id == ident))
    if genre is None:
        raise NotFound("Genre not found.")
    return Scope(kind, genre.id, genre.name)
