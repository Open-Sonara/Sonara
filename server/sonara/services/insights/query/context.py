"""Who asks, and what they ask with: one :class:`Context` per question."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import date, datetime
from functools import cached_property

from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden
from sonara.core.timeutil import utcnow
from sonara.models import User
from sonara.services.insights import scope
from sonara.services.insights.query.datasets import READ, Permission
from sonara.services.timemachine import history, preferences
from sonara.services.timemachine.history import HistoryScope

__all__ = ["Context"]


class Context:
    """The person, their session and their settings. Datasets get it with every plan.

    ``history`` is their listening (``scope.listening_scope``); ``today``, ``tz`` and ``week_starts`` are theirs too.
    ``has(permission)`` says whether they hold one (an API key has none but its scope's). ``background``: the question
    runs in a job, where more time is allowed. ``before_counting`` runs before every question that isn't answered from the
    cache (the API's rate limit; it may raise)."""

    def __init__(
        self,
        db: Session,
        user: User,
        *,
        via_key: bool = False,
        background: bool = False,
        now: datetime | None = None,
        timeout_s: float = 10,
        before_counting: Callable[[], None] | None = None,
    ) -> None:
        self.db, self.user, self.via_key, self.background = db, user, via_key, background
        self.now = now or utcnow()
        self.timeout_s = timeout_s
        self.before_counting = before_counting
        self._deadline: float | None = None
        self._granted = frozenset(user.permission_codes)

    @property
    def user_id(self) -> uuid.UUID:
        return self.user.id

    # --- permissions ---

    def has(self, permission: Permission | None) -> bool:
        if permission is None:
            return True
        wanted = (permission,) if isinstance(permission, str) else permission
        if self.via_key:
            return READ in wanted and READ in self._granted
        return any(p in self._granted for p in wanted)

    def require(self, permission: Permission | None, what: str) -> None:
        """Forbidden, naming ``what`` (a label) and the missing permission."""
        if self.has(permission):
            return
        wanted = [permission] if isinstance(permission, str) else list(permission or ())
        if self.via_key and any(p in self._granted for p in wanted):
            raise Forbidden(f"API keys can't read “{what}”. Sign in instead.", details={"api_key": True})
        raise Forbidden(f"You don't have permission to see “{what}”.", details={"missing": wanted})

    # --- their time and their listening ---

    @cached_property
    def tz(self) -> str:
        return preferences.zone_name(self.db, self.user)

    @cached_property
    def week_starts(self) -> str:
        return preferences.get(self.db, self.user).week_starts

    @cached_property
    def today(self) -> date:
        return self.now.astimezone(preferences.zone(self.db, self.user)).date()

    @cached_property
    def history(self) -> HistoryScope:
        return scope.listening_scope(self.db, self.user, now=self.now)

    @cached_property
    def known(self) -> tuple[date, date] | None:
        """The first and last day with a known play (None: no history at all)."""
        return history.first_last(self.db, self.history)

    @property
    def first_day(self) -> date | None:
        return self.known[0] if self.known is not None else None

    # --- time limits ---

    def start_clock(self) -> None:
        self._deadline = time.monotonic() + self.timeout_s

    def limit_statements(self) -> None:
        """Give the next statements what is left of the time (the engine calls it before every stage; a dataset that runs
        many statements may, too)."""
        if self._deadline is None:
            return
        left_ms = max(1, int((self._deadline - time.monotonic()) * 1000))
        self.db.execute(text("SELECT set_config('statement_timeout', :ms, true)"), {"ms": str(left_ms)})
