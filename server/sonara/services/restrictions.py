"""Content restrictions an administrator sets for a user: hide tracks tagged explicit, and/or limit them to
some library folders.

They're enforced centrally: when a restricted user is authenticated, their request's database session gets
loader criteria for tracks, albums and artists, so every ORM query in that request (browsing, search,
playlists, the queue, streaming, statistics, recommendations) only sees permitted music. Albums are visible
when at least one of their tracks is; artists when they're credited on such a track or are the album artist of such
an album. A virtual track (a part of a compilation, with no file of its own) is in a library folder when its source
track's file is.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, event, or_, select, union_all
from sqlalchemy.orm import ORMExecuteState, Session, aliased, with_loader_criteria

from sonara.core.errors import ValidationFailed
from sonara.models import Album, Artist, AudioFile, LibraryRoot, Track, TrackArtist, User, VirtualTrack

_KEY = "sonara_restrictions"


@dataclass(frozen=True, slots=True)
class Restrictions:
    hide_explicit: bool = False
    library_root_ids: tuple[uuid.UUID, ...] = ()

    @property
    def active(self) -> bool:
        return self.hide_explicit or bool(self.library_root_ids)

    def out(self) -> dict[str, Any]:
        return {
            "hide_explicit": self.hide_explicit,
            "library_root_ids": [str(i) for i in self.library_root_ids],
        }


def of(user: User) -> Restrictions:
    raw = user.restrictions or {}
    roots = []
    for value in raw.get("library_root_ids") or []:
        try:
            roots.append(uuid.UUID(str(value)))
        except ValueError:
            continue
    return Restrictions(bool(raw.get("hide_explicit")), tuple(roots))


def validate(db: Session, value: dict[str, Any]) -> dict[str, Any]:
    hide = bool(value.get("hide_explicit", False))
    roots: list[str] = []
    for item in value.get("library_root_ids") or []:
        try:
            root_id = uuid.UUID(str(item))
        except ValueError as exc:
            raise ValidationFailed({"restrictions.library_root_ids": ["not a library folder id"]}) from exc
        if db.get(LibraryRoot, root_id) is None:
            raise ValidationFailed({"restrictions.library_root_ids": ["library folder not found"]})
        roots.append(str(root_id))
    return {"hide_explicit": hide, "library_root_ids": sorted(set(roots))}


def apply(db: Session, user: User) -> None:
    """Restrict every following query in this session to what ``user`` may see."""
    r = of(user)
    if r.active:
        db.info[_KEY] = r
    else:
        db.info.pop(_KEY, None)


def current(db: Session) -> Restrictions | None:
    value = db.info.get(_KEY)
    return value if isinstance(value, Restrictions) else None


@contextmanager
def scoped(db: Session, user: User) -> Iterator[None]:
    """``user``'s restrictions for the queries inside the block (work done for one person outside their request, such
    as a digest built by the worker), then the session's own again."""
    previous = db.info.get(_KEY)
    apply(db, user)
    try:
        yield
    finally:
        if previous is None:
            db.info.pop(_KEY, None)
        else:
            db.info[_KEY] = previous


# The lambdas must have a fixed shape (SQLAlchemy caches them by code location); the values they close
# over become bound parameters. So there's one lambda per combination of rules.


# Subqueries use their own aliases and explicit correlation, so they work whatever the outer query joins.
_T = aliased(Track, name="visible_track")
_TA = aliased(TrackArtist, name="visible_credit")


# Core (not ORM) on purpose: the loader criteria never apply to these, so the check can't recurse into itself.
_VIRTUAL = VirtualTrack.__table__
_SOURCE = Track.__table__.alias("visible_source")
_ALBUMS = Album.__table__.alias("visible_album")


def _in_roots(track: Any, roots: list[uuid.UUID]) -> Any:
    """``track``'s file is in one of ``roots``; for a virtual track (a part of a compilation, with no file of its
    own), its source track's file is."""
    files = select(AudioFile.id).where(AudioFile.library_root_id.in_(roots))
    return or_(
        track.primary_audio_file_id.in_(files.correlate(None)),
        track.id.in_(
            select(_VIRTUAL.c.track_id)
            .join(_SOURCE, _SOURCE.c.id == _VIRTUAL.c.source_track_id)
            .where(_SOURCE.c.primary_audio_file_id.in_(files))
            .correlate(None)
        ),
    )


def track_clause(r: Restrictions, track: Any) -> Any:
    """The restriction on tracks written out, for Core statements the loader criteria don't reach. ``track`` is a
    table, an alias of one or the ORM class (its ``id``, ``explicit`` and ``primary_audio_file_id`` are used)."""
    cols = getattr(track, "c", track)
    parts: list[Any] = []
    if r.hide_explicit:
        parts.append(cols.explicit.isnot(True))
    if r.library_root_ids:
        parts.append(_in_roots(cols, list(r.library_root_ids)))
    return and_(*parts)


def _track_criteria(r: Restrictions) -> Callable[[Any], Any]:
    roots = list(r.library_root_ids)
    if r.hide_explicit and roots:
        return lambda cls: and_(cls.explicit.isnot(True), _in_roots(cls, roots))
    if r.hide_explicit:
        return lambda cls: cls.explicit.isnot(True)
    return lambda cls: _in_roots(cls, roots)


def _album_criteria(r: Restrictions) -> Callable[[Any], Any]:
    roots = list(r.library_root_ids)
    if r.hide_explicit and roots:
        return lambda cls: (
            select(_T.id)
            .where(_T.album_id == cls.id, _T.explicit.isnot(True), _in_roots(_T, roots))
            .correlate_except(_T)
            .exists()
        )
    if r.hide_explicit:
        return lambda cls: (
            select(_T.id).where(_T.album_id == cls.id, _T.explicit.isnot(True)).correlate_except(_T).exists()
        )
    return lambda cls: (
        select(_T.id).where(_T.album_id == cls.id, _in_roots(_T, roots)).correlate_except(_T).exists()
    )


def _artist_criteria(r: Restrictions) -> Callable[[Any], Any]:
    # Credited on a permitted track, or the album artist of an album with one (an album credited to "Various
    # Artists" shows its album artist although no track credits it). One IN over a UNION ALL, which the planner
    # turns into a single semi-join (two ORed EXISTS would be checked row by row).
    roots = list(r.library_root_ids)
    if r.hide_explicit and roots:
        return lambda cls: cls.id.in_(
            union_all(
                select(_TA.artist_id)
                .join(_T, _T.id == _TA.track_id)
                .where(_T.explicit.isnot(True), _in_roots(_T, roots))
                .correlate(None),
                select(_ALBUMS.c.album_artist_id)
                .join(_T, _T.album_id == _ALBUMS.c.id)
                .where(_T.explicit.isnot(True), _in_roots(_T, roots))
                .correlate(None),
            )
        )
    if r.hide_explicit:
        return lambda cls: cls.id.in_(
            union_all(
                select(_TA.artist_id)
                .join(_T, _T.id == _TA.track_id)
                .where(_T.explicit.isnot(True))
                .correlate(None),
                select(_ALBUMS.c.album_artist_id)
                .join(_T, _T.album_id == _ALBUMS.c.id)
                .where(_T.explicit.isnot(True))
                .correlate(None),
            )
        )
    return lambda cls: cls.id.in_(
        union_all(
            select(_TA.artist_id).join(_T, _T.id == _TA.track_id).where(_in_roots(_T, roots)).correlate(None),
            select(_ALBUMS.c.album_artist_id)
            .join(_T, _T.album_id == _ALBUMS.c.id)
            .where(_in_roots(_T, roots))
            .correlate(None),
        )
    )


@event.listens_for(Session, "do_orm_execute")
def _restrict(state: ORMExecuteState) -> None:
    r = state.session.info.get(_KEY)
    if (
        not isinstance(r, Restrictions)
        or not state.is_select
        or state.is_column_load
        or state.is_relationship_load
    ):
        return
    state.statement = state.statement.options(
        with_loader_criteria(Track, _track_criteria(r), include_aliases=True),
        with_loader_criteria(Album, _album_criteria(r), include_aliases=True),
        with_loader_criteria(Artist, _artist_criteria(r), include_aliases=True),
    )
