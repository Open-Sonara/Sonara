"""Plays that come back: what Sonara sent to ListenBrainz or Last.fm and reads there again through Migration (a synced
history, an import) is the same play, not a second one.

Migration recognizes a play it already has by its names and a start within a minute. That fails for a sent play when
the service shows it under other names (Last.fm's corrections, ListenBrainz's MusicBrainz mapping) or when its names
now match another version in the library. Sonara knows better: it sent this account something at exactly this second.
:func:`own_plays` answers that from the queue, whose sent plays are kept for 90 days (``sender.KEEP_SENT``); synced
histories read much more often than that. An import after a longer time goes by names and times alone.

The other way round nothing has to be checked: only ``playback.record_event`` and its sweep hand plays to the queue, so
what Migration imports is never sent anywhere.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import ListeningEvent, ListeningEventSource, MigrationSource, ScrobbleAccount, ScrobbleItem
from sonara.services.scrobble import registry

__all__ = ["own_plays"]


def _second(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(microsecond=0)


def own_plays(
    db: Session, *, user_id: uuid.UUID, source_id: uuid.UUID, starts: Sequence[datetime]
) -> dict[int, uuid.UUID]:
    """Which of the incoming plays (by position) Sonara itself sent to this source, with the listening event each one
    is. Only clear cases: one incoming play and one sent play in that second, and the event isn't merged with another
    play of this source already."""
    if not starts:
        return {}
    source = db.get(MigrationSource, source_id)
    if source is None or source.adapter not in registry.SERVICES:
        return {}
    accounts = [ScrobbleAccount.user_id == user_id, ScrobbleAccount.service == source.adapter,
                ScrobbleAccount.base_url.is_(None)]  # fmt: skip
    if source.account_ref:
        accounts.append(func.lower(ScrobbleAccount.external_user) == source.account_ref.lower())
    if db.scalar(select(ScrobbleAccount.id).where(*accounts).limit(1)) is None:
        return {}
    incoming: dict[datetime, list[int]] = defaultdict(list)
    for index, start in enumerate(starts):
        incoming[_second(start)].append(index)
    merged_here = exists().where(ListeningEventSource.event_id == ListeningEvent.id,
                                 ListeningEventSource.source_id == source_id)  # fmt: skip
    second = func.date_trunc("second", ScrobbleItem.started_at)
    rows: list[Any] = list(db.execute(
        select(second, ListeningEvent.id)
        .join(ScrobbleAccount, ScrobbleAccount.id == ScrobbleItem.account_id)
        .join(ListeningEvent, and_(ListeningEvent.user_id == ScrobbleAccount.user_id,
                                   ListeningEvent.client_event_id == ScrobbleItem.event_id))
        .where(*accounts, ScrobbleItem.kind == "play", ScrobbleItem.status.in_(("sent", "sending")),
               ScrobbleItem.started_at >= min(incoming),
               ScrobbleItem.started_at < max(incoming) + timedelta(seconds=1),
               in_values(second, list(incoming)), ~merged_here)
    ))  # fmt: skip
    sent: dict[datetime, set[uuid.UUID]] = defaultdict(set)
    for moment, event_id in rows:
        sent[_second(moment)].add(event_id)
    return {
        incoming[moment][0]: next(iter(events))
        for moment, events in sent.items()
        if len(events) == 1 and len(incoming[moment]) == 1
    }
