"""Shared pieces of Sonara Time Machine's routers (``api/v1/timemachine*.py``; Phase 41): the permission and switch
dependencies, the router factory, history scopes and periods from query parameters, job answers and the response
encoder. Foundation-owned; builders import, never edit.

Every Time Machine route needs ``library.stream`` and acts on the caller's own data (another person's ids answer
404: services check ownership). :data:`TMUser` also refuses with 409 ``timemachine_disabled`` while Time Machine is
off for the server (settings ``timemachine.enabled``) or for the person (preference ``timemachine.enabled``);
:data:`TMSettingsUser` (the preferences routes, ``DELETE /timemachine/data`` and the owner's own shares: list, open,
revoke) answers either way. API keys reach ``/timemachine`` read-only with the ``statistics:read`` scope
(``services/api_keys.py``); images, shares, Shared with me, playlist versions and the historical library's recovery
points are refused to keys. Demo guests may read and keep personal content (uploads and shares use the demo features
``uploads`` and ``public_sharing``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, NoReturn, cast

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder

from sonara.api.deps import DB, require
from sonara.core.errors import BadRequest, TimeMachineDisabled
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor
from sonara.core.timeutil import utc_iso
from sonara.models import TimeMachineJob, User
from sonara.schemas.timemachine import TimeMachineJobAccepted, TimeMachineJobOut
from sonara.services.timemachine import config, history, jobs, periods, preferences
from sonara.services.timemachine.history import HistoryScope
from sonara.services.timemachine.periods import Period

SERVER_OFF = "Time Machine is turned off on this server."
PERSON_OFF = "You turned Time Machine off. Turn it on again in its settings."


def check_enabled(db: Any, user: User) -> None:
    """Raise TimeMachineDisabled (409 ``timemachine_disabled``) while Time Machine is off for the server or the
    person."""
    if not config.enabled(db):
        raise TimeMachineDisabled(SERVER_OFF, details={"reason": "server"})
    if not preferences.enabled_for(db, user):
        raise TimeMachineDisabled(PERSON_OFF, details={"reason": "person"})


def refuse_off(db: Any, user: User) -> NoReturn:
    """A job couldn't be queued because Time Machine was turned off meanwhile: 409 ``timemachine_disabled``."""
    check_enabled(db, user)
    raise TimeMachineDisabled(SERVER_OFF, details={"reason": "server"})


def _active_user(db: DB, user: Annotated[User, Depends(require("library.stream"))]) -> User:
    check_enabled(db, user)
    return user


TMUser = Annotated[User, Depends(_active_user)]
TMSettingsUser = Annotated[User, Depends(require("library.stream"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Cursor = Annotated[str | None, Query(max_length=500)]
PeriodSpec = Annotated[str, Query(min_length=1, max_length=400, description="A period spec or a comma list")]
DEFAULT = DEFAULT_LIMIT


def timemachine_router() -> APIRouter:
    """An ``APIRouter`` under ``/timemachine`` (tag ``timemachine``)."""
    return APIRouter(prefix="/timemachine", tags=["timemachine"])


def scope(db: Any, user: User) -> HistoryScope:
    """The caller's history scope (``history.scope``; the first use queues the first rollup build)."""
    return history.scope(db, user)


def period(db: Any, sc: HistoryScope, spec: str) -> Period:
    """One period from a query parameter (``periods.resolve``: 422 for invalid specs, 404 for another person's era
    or chapter)."""
    return periods.resolve(db, sc, spec)


def period_list(db: Any, sc: HistoryScope, specs: str) -> list[Period]:
    """A comma list of periods (at most ``periods.MAX_PERIODS``)."""
    return periods.resolve_many(db, sc, specs)


def _utc(value: datetime) -> str:
    """A time in UTC with a ``Z`` (as :data:`~sonara.schemas.common.UTCDateTime` writes it); a naive time is UTC.
    Services that write times into their answers themselves use the same helper (``core.timeutil.utc_iso``)."""
    return utc_iso(value)


def out(value: Any) -> Any:
    """A service result (dicts, dataclasses, lists of them) as JSON-ready data; times are written in UTC."""
    return jsonable_encoder(value, custom_encoder={datetime: _utc})


def obj(value: Any) -> dict[str, Any]:
    """:func:`out` for a result that encodes to a JSON object (a route's answer)."""
    return cast(dict[str, Any], out(value))


def job_out(job: TimeMachineJob) -> TimeMachineJobOut:
    return TimeMachineJobOut.model_validate(job, from_attributes=True)


def accepted(job: TimeMachineJob) -> TimeMachineJobAccepted:
    """The 202 answer of a route that started (or found) a job."""
    return TimeMachineJobAccepted(job=job_out(job))


def visible_job(db: Any, user: User, job_id: uuid.UUID) -> TimeMachineJob:
    """The caller's own job (404 for anyone else's and for system jobs)."""
    return jobs.visible(db, user, job_id)


def time_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    """A list cursor (``created_at``, ``id`` of the last row of the previous page; newest first)."""
    if not cursor:
        return None
    created, row_id = decode_cursor(cursor, 2)
    try:
        return datetime.fromisoformat(str(created)), uuid.UUID(str(row_id))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def next_time_cursor(rows: list[Any], limit: int) -> str | None:
    """The next page's cursor for rows with ``created_at`` and ``id`` (None on the last page)."""
    if len(rows) < limit or not rows:
        return None
    last = rows[-1]
    return encode_cursor([utc_iso(last.created_at), str(last.id)])


__all__ = ["DEFAULT", "PERSON_OFF", "SERVER_OFF", "Cursor", "Limit", "PeriodSpec", "TMSettingsUser", "TMUser",
           "accepted", "check_enabled", "job_out", "next_time_cursor", "obj", "out", "period", "period_list", "scope",
           "time_cursor", "timemachine_router", "visible_job"]  # fmt: skip
