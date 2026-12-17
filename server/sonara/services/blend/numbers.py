"""What statistics, recaps, influence and challenges share (builder BX): numbers about people as one viewer may see them, and
the artists, genres and tracks behind recordings, in that viewer's library restrictions.

A person's numbers are shown beside their name only when they are named to the viewer (``naming``); everyone else's are added
up. In a small group where leaving out one name gives it away (``People.guarded``) only the viewer's own are apart.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import Artist, Blend, BlendMember, Genre, Track, User
from sonara.services import restrictions
from sonara.services.blend import naming
from sonara.services.blend.naming import People
from sonara.services.timemachine import keys
from sonara.services.timemachine.analytics import Catalog, TrackFacts

__all__ = [
    "artist_cards",
    "by_person",
    "facts",
    "genre_names",
    "several",
    "sharing",
    "track_cards",
    "track_ids",
    "visible_tracks",
]


def by_person(
    people: People, values: Mapping[uuid.UUID, Mapping[str, int | float | None]]
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """``(people, others)``: one entry per person who can be mentioned (the viewer first, then by the first number),
    ``{"person": attribution, **numbers}``, and the sum of the rest with how many they are (None: there is no rest). People
    who aren't in the Blend anymore are left out."""
    present = [i for i in values if i in people.present]
    told = [p.member_id for p in people.named(present) if p.you or not people.guarded]
    rest = [i for i in present if i not in told]
    rows = [{"person": naming.attribution(people, i), **values[i]} for i in told]

    def order(row: dict[str, Any]) -> tuple[bool, float, str]:
        first = next((v for k, v in row.items() if k != "person"), 0)
        return (not row["person"]["you"], -float(first or 0), row["person"]["name"])

    rows.sort(key=order)
    if not rest:
        return rows, None
    summed: dict[str, Any] = {"participants": len(rest)}
    for i in rest:
        for name, value in values[i].items():
            summed[name] = summed.get(name, 0) + (value or 0)
    return rows, summed


def sharing(people: People, member_ids: Iterable[uuid.UUID], *switches: str) -> list[uuid.UUID]:
    """Those of these members who are still there, take part and allow all of these switches now."""
    return [
        i
        for i in dict.fromkeys(member_ids)
        if (p := people.present.get(i)) is not None and p.role != "viewer" and p.sharing.issuperset(switches)
    ]


def track_ids(recording_keys: Iterable[str]) -> set[uuid.UUID]:
    """The library tracks of these recording keys (``t:`` ones)."""
    return {track for key in recording_keys if (track := keys.track_id(key)) is not None}


def facts(db: Session, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, TrackFacts]:
    """Artists a play is credited to, genres, year… of library tracks (Time Machine's catalog)."""
    return Catalog(db).facts(ids)


def visible_tracks(db: Session, viewer: User, ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
    """Those of these tracks that are in the library and that ``viewer`` may see."""
    if not ids:
        return set()
    with restrictions.scoped(db, viewer):
        return set(db.scalars(select(Track.id).where(in_values(Track.id, list(ids)))))


def track_cards(db: Session, viewer: User, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """Rewind's track cards (``rewind.report.track_cards``) of the tracks ``viewer`` may see."""
    from sonara.services.rewind import report

    with restrictions.scoped(db, viewer):
        return report.track_cards(db, list(dict.fromkeys(ids)))


def artist_cards(db: Session, viewer: User, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """``{id, name, artwork_id}`` (Rewind's shape) of the artists ``viewer`` may see."""
    if not ids:
        return {}
    with restrictions.scoped(db, viewer):
        rows = db.scalars(select(Artist).where(in_values(Artist.id, list(ids)))).all()
        return {
            a.id: {
                "id": str(a.id),
                "name": a.name,
                "artwork_id": str(a.artwork_id) if a.artwork_id else None,
            }
            for a in rows
        }


def genre_names(db: Session, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    return {
        g[0]: g[1] for g in db.execute(select(Genre.id, Genre.name).where(in_values(Genre.id, list(ids))))
    }


def several() -> ColumnElement[bool]:
    """SQL: at least two people take part in the Blend of the query (viewers don't). What tells about people together
    makes no sense for one."""
    return (
        select(func.count())
        .select_from(BlendMember)
        .where(BlendMember.blend_id == Blend.id, BlendMember.status == "active", BlendMember.role != "viewer")
        .correlate(Blend)
        .scalar_subquery()
    ) >= 2
