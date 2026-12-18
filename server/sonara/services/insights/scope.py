"""Whose listening is read, and how: the one way Insights opens a person's history.

:func:`listening_scope` is ``timemachine.history.statistics_scope``: imported history as far as the person
lets "Statistics and Insights" use it, and none of Time Machine's own exclusions (those hide memories; they don't
change how much was played). So Insights and the Statistics page always agree.

:func:`as_person` puts a person's library restrictions and that imported-history choice around a block: whatever runs
outside their own request (jobs, shared results) reads inside it, one person at a time.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services import imported_history, restrictions
from sonara.services.timemachine import history
from sonara.services.timemachine.history import HistoryScope

__all__ = ["as_person", "listening_scope", "restriction_signature"]


def listening_scope(
    db: Session, user: User, *, ensure: bool = True, now: datetime | None = None
) -> HistoryScope:
    """The person's history for Insights. ``ensure`` queues the first rollup build for somebody who has none yet (it
    writes: call it before a read-only block)."""
    return history.statistics_scope(db, user, ensure=ensure, now=now)


@contextmanager
def as_person(db: Session, user: User) -> Iterator[None]:
    """Read as this person would: their library restrictions, and imported history as far as Statistics and Insights
    may use it. The session's own restrictions come back afterwards."""
    with imported_history.using("statistics"), restrictions.scoped(db, user):
        yield


def restriction_signature(user: User) -> str:
    """The person's library restrictions as a short text, for cache keys and stored results: an answer made under
    other restrictions is never shown."""
    r = restrictions.of(user)
    return f"{int(r.hide_explicit)}:{','.join(sorted(str(root) for root in r.library_root_ids))}"
