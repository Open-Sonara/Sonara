"""What happened in Insights, said in one place (decisions §9).

Code that finishes something calls ``signals.send(db, "report_finished", user, run_id=…)``; what follows from it
(realtime and hook events, notifications) registers a handler with :func:`on`::

    @signals.on("milestone", order=300)
    def _remember(db: Session, user_id: uuid.UUID | None, data: signals.Milestone) -> None: ...

``user`` is the person it is about or for (None: it is about the server). What several people hear about (a report with
recipients) is sent once per person.

Handlers run at once, in the sender's transaction and in the order of ``order`` (state first: 0 to 499, events 500,
notifications 600), each in a savepoint of its own: one that fails is logged and undone, the others and the sender go
on. So a handler must be quick; anything long is a job it creates. Every signal has a payload class below; ``send``
refuses fields it doesn't declare. Payloads hold ids, counts, codes and days, never a name or a title.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.insights import registry

__all__ = ["PAYLOADS", "Handler", "Signal", "handlers", "off", "on", "send"]

logger = logging.getLogger(__name__)
strict = False  # tests set it: a failing handler then fails the test instead of only being logged


@dataclass(frozen=True, kw_only=True)
class Signal:
    """The base of every payload."""


@dataclass(frozen=True, kw_only=True)
class Updated(Signal):
    """A person's numbers changed: new plays were counted, or something was left out or taken back in."""

    data_version: int = 0


@dataclass(frozen=True, kw_only=True)
class Aggregated(Signal):
    """A large count of somebody's history is done (the first one, or after an import): ``months`` of it."""

    months: int = 0


@dataclass(frozen=True, kw_only=True)
class Milestone(Signal):
    """An achievement was reached. ``announce`` false: it lies back too far to tell anybody (an old import)."""

    achievement_id: uuid.UUID
    key: str
    value: int | None = None
    day: date | None = None
    announce: bool = True


@dataclass(frozen=True, kw_only=True)
class Streak(Signal):
    """So many days in a row with a play (claim it in the ledger first: once per streak)."""

    days: int
    day: date


@dataclass(frozen=True, kw_only=True)
class FavoriteArtist(Signal):
    """Another artist is the most played one of the last 90 days."""

    artist_id: uuid.UUID
    previous_artist_id: uuid.UUID | None = None
    plays: int = 0


@dataclass(frozen=True, kw_only=True)
class GenreDiscovered(Signal):
    genre_id: uuid.UUID
    track_id: uuid.UUID | None = None
    day: date | None = None


@dataclass(frozen=True, kw_only=True)
class DashboardUpdated(Signal):
    """A dashboard was made, changed or (``deleted``) deleted, so other devices load it again."""

    dashboard_id: uuid.UUID
    version: int = 1
    deleted: bool = False


@dataclass(frozen=True, kw_only=True)
class ReportStarted(Signal):
    run_id: uuid.UUID
    report_id: uuid.UUID | None = None


@dataclass(frozen=True, kw_only=True)
class ReportFinished(Signal):
    """``recipient``: this person gets somebody else's report. ``notify`` false: they are looking at it, or don't want
    to be told."""

    run_id: uuid.UUID
    report_id: uuid.UUID | None = None
    scope: str = "personal"
    warnings: int = 0
    recipient: bool = False
    notify: bool = True


@dataclass(frozen=True, kw_only=True)
class ReportFailed(Signal):
    run_id: uuid.UUID
    report_id: uuid.UUID | None = None
    scope: str = "personal"
    code: str = "failed"
    notify: bool = True


@dataclass(frozen=True, kw_only=True)
class ExportFinished(Signal):
    export_id: uuid.UUID
    kind: str
    format: str
    notify: bool = True


@dataclass(frozen=True, kw_only=True)
class ExportFailed(Signal):
    export_id: uuid.UUID
    kind: str
    format: str
    code: str = "failed"
    notify: bool = True


@dataclass(frozen=True, kw_only=True)
class Threshold(Signal):
    """A limit of the server was reached (storage, transfer, requests, budget, cache): ``events.forward`` sends it when
    the feature that watches the limit says so. Only who may see ``source`` hears about it."""

    source: str
    percent: float | None = None
    scope: str | None = None
    scope_id: uuid.UUID | None = None


@dataclass(frozen=True, kw_only=True)
class CompletenessDropped(Signal):
    """The library's completeness score fell by the points an administrator set."""

    check: str
    before: float
    after: float
    missing: int = 0


PAYLOADS: dict[str, type[Signal]] = {
    "updated": Updated,
    "aggregated": Aggregated,
    "milestone": Milestone,
    "streak": Streak,
    "favorite_artist": FavoriteArtist,
    "genre_discovered": GenreDiscovered,
    "dashboard_updated": DashboardUpdated,
    "report_started": ReportStarted,
    "report_finished": ReportFinished,
    "report_failed": ReportFailed,
    "export_finished": ExportFinished,
    "export_failed": ExportFailed,
    "threshold": Threshold,
    "completeness_dropped": CompletenessDropped,
}
assert tuple(PAYLOADS) == registry.SIGNALS

Handler = Callable[[Session, uuid.UUID | None, Any], None]


@dataclass(frozen=True, order=True)
class _Registered:
    order: int
    number: int
    fn: Handler = field(compare=False)
    label: str = field(compare=False)


_handlers: dict[str, list[_Registered]] = {name: [] for name in PAYLOADS}
_count = 0


def on(*names: str, order: int = 100) -> Callable[[Handler], Handler]:
    """Decorator: run the function for these signals. ``order``: lower runs earlier. Registering the same function
    again for a signal replaces it (a module imported twice in tests)."""
    unknown = [n for n in names if n not in PAYLOADS]
    if unknown or not names:
        raise ValueError(f"unknown Insights signal {unknown}")

    def register(fn: Handler) -> Handler:
        global _count
        label = f"{fn.__module__}.{fn.__qualname__}"
        for name in names:
            _count += 1
            kept = [h for h in _handlers[name] if h.label != label]
            _handlers[name] = sorted([*kept, _Registered(order, _count, fn, label)])
        return fn

    return register


def off(fn: Handler) -> None:
    """Forget a handler (tests)."""
    for name, rows in _handlers.items():
        _handlers[name] = [h for h in rows if h.fn is not fn]


def handlers(name: str) -> list[str]:
    """The registered handlers' names, in the order they run."""
    return [h.label for h in _handlers[name]]


def send(db: Session, name: str, user: User | uuid.UUID | None = None, **data: Any) -> Signal:
    """Say that ``name`` happened for ``user``: every handler runs now, in this transaction. Raises ValueError for an
    unknown signal or field; a failing handler is logged and undone. Returns the payload."""
    from sonara.services.insights import jobs

    payload_type = PAYLOADS.get(name)
    if payload_type is None:
        raise ValueError(f"unknown Insights signal {name!r}")
    unknown = set(data) - {f.name for f in fields(payload_type)}
    if unknown:
        raise ValueError(f"the signal {name!r} has no {', '.join(sorted(unknown))}")
    payload = payload_type(**data)
    user_id = user.id if isinstance(user, User) else user
    jobs.load_modules()
    db.flush()
    for handler in list(_handlers[name]):
        try:
            with db.begin_nested():
                handler.fn(db, user_id, payload)
        except Exception:
            logger.exception(
                "an Insights signal handler failed", extra={"signal": name, "handler": handler.label}
            )
            if strict:
                raise
    return payload
