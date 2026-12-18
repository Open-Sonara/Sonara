"""Scrobbling's Celery tasks (Phase 43). Thin: ids only, the queue is in the database (``services/scrobble``).

- ``scrobble.send`` (queue ``default``): send what waits for one account. Started when a play is queued; several at once
  for one account don't matter, the first one holds its lock and takes everything.
- ``scrobble.now_playing`` (queue ``interactive``: late is worthless): tell one service what plays.
- ``scrobble.tick``: the system schedule (every 5 minutes): accounts whose wait is over, plays a worker left behind,
  what is too old, and cleaning up.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks.scrobble")


@celery_app.task(name="scrobble.send", queue="default")
def scrobble_send(account_id: str) -> dict[str, int]:
    from sonara.services.scrobble import sender

    return sender.run(uuid.UUID(account_id))


@celery_app.task(name="scrobble.now_playing", queue="interactive")
def scrobble_now_playing(account_id: str, track_id: str, started_at: str) -> bool:
    from sonara.services.scrobble import sender

    return sender.now_playing(uuid.UUID(account_id), uuid.UUID(track_id), datetime.fromisoformat(started_at))


@celery_app.task(name="scrobble.tick", queue="default")
def scrobble_tick(entity_id: str | None = None) -> dict[str, Any]:
    from sonara.services.scrobble import sender

    try:
        done = sender.tick()
    except Exception as exc:
        with session_scope() as db:
            scheduling.record_result(db, "scrobble.tick", None, error=type(exc).__name__)
        raise
    with session_scope() as db:
        scheduling.record_result(db, "scrobble.tick", None, error=None)
    return done
