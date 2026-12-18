"""What imported listening history counts for (spec §54.25, decisions §10): the per-person preference
``user_preferences.preferences["history"]["imported"]`` (a server-managed key, changed only through
``PUT /me/history/imported``) and the conditions every analytics reader of ``listening_events`` applies.

* ``statistics`` — the Statistics page, Wrapped and what's built from them (versions, compositions, smart playlist
  play rules through the statistics service);
* ``rewind`` — Rewind reports, its playlists, the quiz and the insights other features add to Rewind;
* ``recommendations`` — discovery, external discovery, Watch relevance and Flow's listening facts;
* ``timemachine`` — Time Machine (Phase 41: its rollups keep every source and apply this at read time);
* ``excluded_source_ids`` — migration sources whose events count for none of them.

Imported events are the ones with ``origin`` set; native events always count. Some readers use native events only
whatever the preference (:func:`native_only`): public recently-played, milestones and live counters, the cache's
"frequently played". Combined track statistics (``user_track_statistics``) always include imported history: they're
one number per track for smart playlists and sorting (``privacy.rebuild_track_statistics``), with the imported
share kept beside it.
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal, ParamSpec, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import ColumnElement, or_
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import ListeningEvent, User, UserPreferences

KEY = "history"
SUBKEY = "imported"
Scope = Literal["statistics", "rewind", "recommendations", "timemachine"]
SCOPES: tuple[Scope, ...] = ("statistics", "rewind", "recommendations", "timemachine")
MAX_EXCLUDED = 200
_CACHE = "imported_history_prefs"
# Which use a reader serves when it doesn't say (statistics; Rewind's entry points switch to "rewind")
_current: ContextVar[Scope] = ContextVar("imported_history_scope", default="statistics")


@contextmanager
def using(scope: Scope) -> Iterator[None]:
    """Readers in the block (``statistics.scope`` and the Rewind cards built on it) serve ``scope``."""
    token = _current.set(scope)
    try:
        yield
    finally:
        _current.reset(token)


def current_scope() -> Scope:
    return _current.get()


_P = ParamSpec("_P")
_R = TypeVar("_R")


def serving(scope: Scope) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Decorator: the function's readers serve ``scope`` (Rewind's entry points use ``rewind``)."""

    def decorate(fn: Callable[_P, _R]) -> Callable[_P, _R]:
        @functools.wraps(fn)
        def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            with using(scope):
                return fn(*args, **kwargs)

        return wrapper

    return decorate


class ImportedHistoryPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    statistics: bool = True
    rewind: bool = True
    recommendations: bool = True
    timemachine: bool = True
    excluded_source_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_EXCLUDED)

    @field_validator("excluded_source_ids")
    @classmethod
    def _unique(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return list(dict.fromkeys(value))

    def includes(self, scope: Scope) -> bool:
        return bool(getattr(self, scope))

    @property
    def default(self) -> bool:
        return (self.statistics and self.rewind and self.recommendations and self.timemachine
                and not self.excluded_source_ids)  # fmt: skip


DEFAULT = ImportedHistoryPreferences()


def _load(raw: Any) -> ImportedHistoryPreferences:
    """Stored preferences, field by field: what no longer validates falls back to its default."""
    if not isinstance(raw, dict):
        return DEFAULT
    kept: dict[str, Any] = {}
    for name in ImportedHistoryPreferences.model_fields:
        if name not in raw:
            continue
        try:
            ImportedHistoryPreferences.model_validate({name: raw[name]})
        except ValidationError:
            continue
        kept[name] = raw[name]
    return ImportedHistoryPreferences.model_validate(kept)


def _stored(row: UserPreferences | None) -> Any:
    history = (row.preferences or {}).get(KEY) if row is not None else None
    return history.get(SUBKEY) if isinstance(history, dict) else None


def get(db: Session, user: User | uuid.UUID) -> ImportedHistoryPreferences:
    """A person's preference (defaults when nothing is stored). Read once per transaction and person: statistics
    responses apply it to a dozen queries."""
    user_id = user.id if isinstance(user, User) else user
    transaction = db.get_transaction()
    cached: tuple[Any, dict[uuid.UUID, ImportedHistoryPreferences]] | None = db.info.get(_CACHE)
    if cached is not None and cached[0] is transaction and user_id in cached[1]:
        return cached[1][user_id]
    prefs = _load(_stored(db.get(UserPreferences, user_id)))
    if cached is None or cached[0] is not transaction:
        cached = (transaction, {})
        db.info[_CACHE] = cached
    cached[1][user_id] = prefs
    return prefs


def save(db: Session, user: User, changes: dict[str, Any]) -> ImportedHistoryPreferences:
    """Change some of the preference (fields left out keep their value) and store it. Raises ValidationFailed."""
    current = get(db, user).model_dump(mode="json")
    try:
        merged = ImportedHistoryPreferences.model_validate({**current, **changes})
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            name = ".".join(str(p) for p in err["loc"]) or "preferences"
            fields.setdefault(name, []).append(str(err["msg"]))
        raise ValidationFailed(fields) from exc
    row = db.get(UserPreferences, user.id)
    if row is None:
        row = UserPreferences(user_id=user.id)
        db.add(row)
        db.flush()
    stored = dict(row.preferences or {})
    history = dict(stored.get(KEY) or {}) if isinstance(stored.get(KEY), dict) else {}
    history[SUBKEY] = merged.model_dump(mode="json")
    stored[KEY] = history
    row.preferences = stored
    db.flush()
    db.info.pop(_CACHE, None)
    from sonara.services.blend import taste

    taste.mark_stale(db, user.id)  # Phase 42: Blends use imported history as far as recommendations may
    return merged


def overview(db: Session, user: User) -> dict[str, Any]:
    """``GET /me/history/imported``: the preference and the sources the person has imported history from (plays and
    play counts per source, whether it's left out)."""
    from sqlalchemy import func, select

    from sonara.models import ImportedPlayStatistic, MigrationSource, TimeMachineDay

    prefs = get(db, user)
    events: dict[uuid.UUID | None, int] = dict(db.execute(select(ListeningEvent.migration_source_id, func.count())
                             .where(ListeningEvent.user_id == user.id, ListeningEvent.origin.isnot(None))
                             .group_by(ListeningEvent.migration_source_id)).all())  # fmt: skip
    summed = select(TimeMachineDay.source_key, func.sum(TimeMachineDay.events)).where(
        TimeMachineDay.user_id == user.id, TimeMachineDay.sealed, TimeMachineDay.source_key != "native"
    )
    for key, n in db.execute(summed.group_by(TimeMachineDay.source_key)):  # plays that are only left in sums
        source = uuid.UUID(key) if key != "imported" else None
        events[source] = events.get(source, 0) + int(n or 0)
    counts = dict(db.execute(select(ImportedPlayStatistic.source_id, func.count())
                             .where(ImportedPlayStatistic.user_id == user.id)
                             .group_by(ImportedPlayStatistic.source_id)).all())  # fmt: skip
    ids = {i for i in [*events, *counts, *prefs.excluded_source_ids] if i is not None}
    names = {row[0]: (row[1], row[2]) for row in db.execute(
        select(MigrationSource.id, MigrationSource.name, MigrationSource.adapter).where(MigrationSource.id.in_(ids)))
    } if ids else {}  # fmt: skip
    sources = [{"id": str(i), "name": names[i][0] if i in names else None,
                "adapter": names[i][1] if i in names else None, "events": int(events.get(i, 0)),
                "play_counts": int(counts.get(i, 0)), "excluded": i in prefs.excluded_source_ids}
               for i in sorted(ids, key=lambda x: (names.get(x, ("~", ""))[0] or "~").lower())]  # fmt: skip
    return {
        "preferences": prefs.model_dump(mode="json"),
        "sources": sources,
        "events_without_source": int(events.get(None, 0)),  # their source was deleted: still imported history
    }


def native_only(model: Any = ListeningEvent) -> ColumnElement[bool]:
    """Native events only (imported history never counts here)."""
    return model.origin.is_(None)  # type: ignore[no-any-return]


def condition(db: Session, user: User | uuid.UUID, scope: Scope, *, model: Any = ListeningEvent,
              prefs: ImportedHistoryPreferences | None = None) -> ColumnElement[bool] | None:  # fmt: skip
    """The condition a reader adds for ``scope`` (None: every event counts, the default)."""
    prefs = prefs or get(db, user)
    if not prefs.includes(scope):
        return native_only(model)
    if prefs.excluded_source_ids:
        return or_(
            model.origin.is_(None),
            model.migration_source_id.is_(None),
            model.migration_source_id.notin_(prefs.excluded_source_ids),
        )
    return None


def conditions(db: Session, user: User | uuid.UUID, scope: Scope, *,
               model: Any = ListeningEvent) -> list[ColumnElement[bool]]:  # fmt: skip
    """:func:`condition` as a list to splat into ``where(*...)``."""
    cond = condition(db, user, scope, model=model)
    return [] if cond is None else [cond]


def mine(db: Session, user: User | uuid.UUID, scope: Scope | None = None, *,
         model: Any = ListeningEvent) -> list[ColumnElement[bool]]:  # fmt: skip
    """A person's events that count for ``scope`` (default: :func:`current_scope`): ``where(*mine(...))``."""
    user_id = user.id if isinstance(user, User) else user
    return [model.user_id == user_id, *conditions(db, user_id, scope or current_scope(), model=model)]


def sql(
    db: Session, user: User | uuid.UUID, scope: Scope, *, alias: str = "le"
) -> tuple[str, dict[str, Any]]:
    """The same condition for raw SQL readers: ``(" AND <condition>", params)`` (empty when every event counts)."""
    prefs = get(db, user)
    if not prefs.includes(scope):
        return f" AND {alias}.origin IS NULL", {}
    if prefs.excluded_source_ids:
        return (f" AND ({alias}.origin IS NULL OR {alias}.migration_source_id IS NULL"
                f" OR NOT ({alias}.migration_source_id = ANY(:imported_excluded)))",
                {"imported_excluded": list(prefs.excluded_source_ids)})  # fmt: skip
    return "", {}


__all__ = ["DEFAULT", "SCOPES", "ImportedHistoryPreferences", "Scope", "condition", "conditions", "current_scope",
           "get", "mine", "native_only", "overview", "save", "serving", "sql", "using"]  # fmt: skip
