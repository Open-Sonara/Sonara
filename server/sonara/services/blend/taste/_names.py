"""Names for the ids in scores and analyses, as one viewer may see them: artists, albums and tracks come from the library
in their own restrictions, whatever the session has. What they may not see is counted, never named."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import Album, Artist, Blend, Genre, Mood, User
from sonara.services import restrictions
from sonara.services.blend import items
from sonara.services.blend.naming import People

KINDS = ("artists", "albums", "genres", "tracks", "decades", "languages", "moods", "version_types")


def _uuids(values: Iterable[str]) -> list[uuid.UUID]:
    out = []
    for value in values:
        try:
            out.append(uuid.UUID(value))
        except ValueError:
            continue
    return out


class Names:
    """Collect what is wanted (:meth:`want`), look everything up at once (:meth:`load`), write lists (:meth:`out`)."""

    def __init__(self, db: Session, viewer: User, blend: Blend, people: People) -> None:
        self.db, self.viewer, self.blend, self.people = db, viewer, blend, people
        self._wanted: dict[str, dict[str, None]] = defaultdict(dict)
        self._found: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)

    def want(self, kind: str | None, ids: Iterable[str]) -> None:
        if kind is not None:
            self._wanted[kind].update(dict.fromkeys(ids))

    def load(self) -> None:
        from sonara.services.versions.service import types_map
        from sonara.services.videos import captions

        db, wanted, found = self.db, self._wanted, self._found
        with restrictions.scoped(db, self.viewer):
            if wanted["artists"]:
                ids = _uuids(wanted["artists"])
                for artist_id, name in db.execute(
                    select(Artist.id, Artist.name).where(in_values(Artist.id, ids))
                ):
                    found["artists"][str(artist_id)] = {"id": str(artist_id), "name": name}
            if wanted["albums"]:
                # (two queries: the restrictions on albums must not depend on those on artists)
                albums = db.scalars(select(Album).where(in_values(Album.id, _uuids(wanted["albums"])))).all()
                theirs = {a.album_artist_id for a in albums if a.album_artist_id is not None}
                names = dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(theirs))).all())
                for album in albums:
                    found["albums"][str(album.id)] = {"id": str(album.id), "name": album.title,
                                                      "artist": names.get(album.album_artist_id)}  # fmt: skip
        if wanted["genres"]:
            ids = _uuids(wanted["genres"])
            for genre in db.scalars(select(Genre).where(in_values(Genre.id, ids))):
                found["genres"][str(genre.id)] = {"id": str(genre.id), "name": genre.name, "slug": genre.slug}
        if wanted["moods"]:
            for slug, name in db.execute(
                select(Mood.slug, Mood.name).where(Mood.slug.in_(list(wanted["moods"])))
            ):
                found["moods"][slug] = {"id": slug, "name": name}
        if wanted["version_types"]:
            types = types_map(db)
            for slug in wanted["version_types"]:
                if slug in types:
                    found["version_types"][slug] = {"id": slug, "name": types[slug].name}
        for decade in wanted["decades"]:
            found["decades"][decade] = {"id": decade, "name": f"{decade}s"}
        for code in wanted["languages"]:
            found["languages"][code] = {"id": code, "name": captions.label_for(code)}
        if wanted["tracks"]:
            rows = [items.EntryRow(key=key) for key in wanted["tracks"]]
            for item in items.resolve(db, self.viewer, self.blend, rows, people=self.people).items:
                track, reference = item.track, item.reference or {}
                title = track.title if track is not None else reference.get("title")
                if title:
                    found["tracks"][item.row.key] = {
                        "id": item.key, "name": title,
                        "artist": ", ".join(a.name for a in track.artists) if track is not None
                        else reference.get("artist"),
                        "track_id": str(track.id) if track is not None else None, "playable": item.playable,
                    }  # fmt: skip

    def one(self, kind: str, value: str) -> dict[str, Any] | None:
        return self._found[kind].get(value)

    def out(self, kind: str | None, ids: Iterable[str]) -> dict[str, Any] | None:
        """``{kind, items, hidden}`` (None without a kind)."""
        if kind is None:
            return None
        asked = list(ids)
        found = [v for i in asked if (v := self._found[kind].get(i)) is not None]
        return {"kind": kind, "items": found, "hidden": len(asked) - len(found)}
