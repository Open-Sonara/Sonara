"""Content restrictions an administrator sets for a user: hide tracks tagged explicit, and/or limit them to
some library folders.

They're enforced centrally: when a restricted user is authenticated, their request's database session gets
loader criteria for tracks, albums and artists, so every ORM query in that request (browsing, search,
playlists, the queue, streaming, statistics, recommendations) only sees permitted music. Albums and artists
are visible when at least one of their tracks is.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, event, select
from sqlalchemy.orm import ORMExecuteState, Session, aliased, with_loader_criteria

from sonara.core.errors import ValidationFailed
from sonara.models import Album, Artist, AudioFile, LibraryRoot, Track, TrackArtist, User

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


def _in_roots(column: Any, roots: list[uuid.UUID]) -> Any:
    return column.in_(select(AudioFile.id).where(AudioFile.library_root_id.in_(roots)).correlate(None))


def _track_criteria(r: Restrictions) -> Callable[[Any], Any]:
    roots = list(r.library_root_ids)
    if r.hide_explicit and roots:
        return lambda cls: and_(cls.explicit.isnot(True), _in_roots(cls.primary_audio_file_id, roots))
    if r.hide_explicit:
        return lambda cls: cls.explicit.isnot(True)
    return lambda cls: _in_roots(cls.primary_audio_file_id, roots)


def _album_criteria(r: Restrictions) -> Callable[[Any], Any]:
    roots = list(r.library_root_ids)
    if r.hide_explicit and roots:
        return lambda cls: (
            select(_T.id)
            .where(_T.album_id == cls.id, _T.explicit.isnot(True), _in_roots(_T.primary_audio_file_id, roots))
            .correlate_except(_T)
            .exists()
        )
    if r.hide_explicit:
        return lambda cls: (
            select(_T.id).where(_T.album_id == cls.id, _T.explicit.isnot(True)).correlate_except(_T).exists()
        )
    return lambda cls: (
        select(_T.id)
        .where(_T.album_id == cls.id, _in_roots(_T.primary_audio_file_id, roots))
        .correlate_except(_T)
        .exists()
    )


def _artist_criteria(r: Restrictions) -> Callable[[Any], Any]:
    roots = list(r.library_root_ids)
    if r.hide_explicit and roots:
        return lambda cls: (
            select(_T.id)
            .join(_TA, _TA.track_id == _T.id)
            .where(
                _TA.artist_id == cls.id, _T.explicit.isnot(True), _in_roots(_T.primary_audio_file_id, roots)
            )
            .correlate_except(_T, _TA)
            .exists()
        )
    if r.hide_explicit:
        return lambda cls: (
            select(_T.id)
            .join(_TA, _TA.track_id == _T.id)
            .where(_TA.artist_id == cls.id, _T.explicit.isnot(True))
            .correlate_except(_T, _TA)
            .exists()
        )
    return lambda cls: (
        select(_T.id)
        .join(_TA, _TA.track_id == _T.id)
        .where(_TA.artist_id == cls.id, _in_roots(_T.primary_audio_file_id, roots))
        .correlate_except(_T, _TA)
        .exists()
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
