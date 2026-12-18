"""What players report: plays (``services/playback.py``) and how playing went (``services/metrics.py``)."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from sqlalchemy.exc import DataError, IntegrityError

from sonara.api.deps import DB, Limiter, require
from sonara.core.errors import Conflict, NotFound, SonaraError
from sonara.core.ratelimit import Limit
from sonara.models import User
from sonara.schemas.playback import (
    ListeningEventBatchIn,
    ListeningEventBatchOut,
    ListeningEventIn,
    ListeningEventOut,
    ListeningEventResult,
    PlaybackDiagnosticsIn,
    PlaybackDiagnosticsOut,
)
from sonara.services import play_reports, playback

logger = logging.getLogger("sonara.plays")
router = APIRouter(tags=["playback"])
Listener = Annotated[User, Depends(require("library.stream"))]

BATCHES_PER_MINUTE = 60  # refused ones stay on the device and are sent again
DIAGNOSTICS_PER_MINUTE = 60

ERROR_CODES = ("network", "decode", "not_supported", "not_found", "denied", "unavailable", "stalled", "other")
CLIENTS = ("web", "desktop")


def _client_network(request: Request) -> str | None:
    """``local`` or ``remote`` for the client's address (``sonara.core.network``, when this server has it)."""
    import importlib

    try:
        network = importlib.import_module("sonara.core.network")
    except ModuleNotFoundError:
        return None
    try:
        return str(network.client_network(request))
    except Exception:
        return None


def _record(db: DB, user: User, body: ListeningEventIn, *, network: str | None, player: str | None
            ) -> playback.EventOutcome:  # fmt: skip
    return playback.record_event(
        db,
        user,
        client_event_id=body.client_event_id,
        track_id=body.track_id,
        started_at=body.started_at,
        played_ms=body.played_ms,
        final=body.final,
        context_type=body.context.type if body.context else None,
        context_id=body.context.id if body.context else None,
        network=network,
        client_cached=body.cached,
        report=body.report(),
        player=player,
    )


def _player(request: Request) -> str | None:
    from sonara.services.storage import enforce

    return enforce.session_key(request, None)


@router.post("/playback/events", response_model=ListeningEventOut)
def listening_event(body: ListeningEventIn, db: DB, user: Listener, request: Request) -> ListeningEventOut:
    """Report a play: when it starts, while it goes on and once it's over (``final``)."""
    outcome = _record(db, user, body, network=_client_network(request), player=_player(request))
    return ListeningEventOut(recorded=outcome.recorded, counted=outcome.counted, completed=outcome.completed,
                             skipped=outcome.skipped, reason=outcome.reason)  # fmt: skip


@router.post("/playback/events/batch", response_model=ListeningEventBatchOut)
def listening_events(
    body: ListeningEventBatchIn, db: DB, user: Listener, request: Request, limiter: Limiter
) -> ListeningEventBatchOut:
    """Report plays that waited on the device (offline, the server was away), oldest first. Every event gets its own
    answer: ``recorded``, ``duplicate`` (known already) or ``refused`` with the reason; none of them is worth sending
    again. An error answer for the batch as a whole means none was taken: send it again later."""
    limiter.consume(Limit(f"playback-batch:{user.id}", BATCHES_PER_MINUTE, 60))
    network, player = _client_network(request), _player(request)
    results = []
    for raw in body.events:
        given = raw.get("client_event_id")
        known = given[:64] if isinstance(given, str) else None
        sent_at = body.client_time or raw.get("client_time")  # the clock now, not back then
        try:
            event = ListeningEventIn.model_validate({**raw, "client_time": sent_at})
            with db.begin_nested():
                outcome = _record(db, user, event, network=network, player=player)
        except ValidationError:
            results.append(_refused(known, "invalid"))
            continue
        except SonaraError as exc:
            results.append(_refused(known, _reason(exc)))
            continue
        except (DataError, IntegrityError):  # this one can't be stored; sending the batch again wouldn't help
            logger.warning("a play from a batch was refused", exc_info=True)
            results.append(_refused(known, "invalid"))
            continue
        if not outcome.recorded:
            results.append(_refused(known, outcome.reason))
            continue
        results.append(ListeningEventResult(
            client_event_id=known, status="duplicate" if outcome.duplicate else "recorded", counted=outcome.counted,
            completed=outcome.completed, skipped=outcome.skipped))  # fmt: skip
    return ListeningEventBatchOut(results=results)


def _refused(client_event_id: str | None, reason: str | None) -> ListeningEventResult:
    return ListeningEventResult(client_event_id=client_event_id, status="refused", reason=reason)


def _reason(exc: SonaraError) -> str:
    if isinstance(exc, play_reports.TooOld):
        return "too_old"
    if isinstance(exc, NotFound):
        return "track_not_found"
    return "id_in_use" if isinstance(exc, Conflict) else "invalid"


@router.post("/playback/diagnostics", response_model=PlaybackDiagnosticsOut)
def playback_diagnostics(
    body: PlaybackDiagnosticsIn, db: DB, user: Listener, request: Request, limiter: Limiter
) -> PlaybackDiagnosticsOut:
    """How playing a song went: time until it was heard, stalls and errors, added to the server's daily counts without
    the person or the song. Nothing is kept while the server or the person has it off."""
    from sonara.core.errors import RateLimited
    from sonara.services import metrics
    from sonara.services.insights import config, preferences

    if not config.settings(db).diagnostics or not preferences.get(db, user).diagnostics:
        return PlaybackDiagnosticsOut(recorded=False)
    try:
        limiter.consume(Limit(f"playback-diagnostics:{user.id}", DIAGNOSTICS_PER_MINUTE, 60))
    except RateLimited:
        return PlaybackDiagnosticsOut(recorded=False)  # nothing worth sending again
    client = body.client if body.client in CLIENTS else "other"
    dims: tuple[Any, ...] = (
        client,
        body.delivery if body.delivery in ("stream", "offline") else "other",
        _client_network(request) or "unknown",
    )
    startup, stalls = body.whole("startup_ms"), body.whole("stalls", 1000)
    if startup is not None:
        metrics.count("playback_start", *dims, ms=startup)
    if stalls:
        metrics.count("playback_stall", *dims, n=stalls, ms=body.whole("stalled_ms") or 0)
    for code in body.errors:
        metrics.count("playback_error", client, code if code in ERROR_CODES else "other")
    return PlaybackDiagnosticsOut(recorded=True)
