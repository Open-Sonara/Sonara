"""Helpers for the tests of recorded plays: a server clock the test moves, songs without files, and short ways to send a
report and read what became of it. The fixtures ``clock``, ``api`` and ``me`` are in ``conftest.py``."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ListeningEvent, Track, UserTrackStatistics
from tests.helpers import ApiClient

API = "/api/v1"
EVENTS = f"{API}/playback/events"
MINUTE = 60_000
SONG = 4 * MINUTE  # the length of a song


class Clock:
    """The server's clock for playback reports, set by the test."""

    def __init__(self) -> None:
        self.now = utcnow()

    def __call__(self) -> datetime:
        return self.now

    def forward(self, ms: float) -> datetime:
        self.now += timedelta(milliseconds=ms)
        return self.now


def song_of(db: Session, title: str = "Song", duration_ms: int | None = SONG) -> str:
    track = Track(title=title, title_normalized=title.lower(), duration_ms=duration_ms, available=True)
    db.add(track)
    db.commit()
    return str(track.id)


def send(api: ApiClient, track: str, cid: str, started: datetime, played_ms: int, *, final: bool = False,
         **fields: Any) -> dict[str, Any]:  # fmt: skip
    body = {"client_event_id": cid, "track_id": track, "started_at": started.isoformat(), "played_ms": played_ms,
            "final": final, **{k: v.isoformat() if isinstance(v, datetime) else v for k, v in fields.items()}}  # fmt: skip
    r = api.post(EVENTS, json=body)
    assert r.status_code == 200, r.text
    answer: dict[str, Any] = r.json()
    return answer


def event_of(db: Session, cid: str) -> ListeningEvent:
    db.expire_all()
    event = db.scalar(select(ListeningEvent).where(ListeningEvent.client_event_id == cid))
    assert event is not None, cid
    return event


def stats_of(db: Session, track: str) -> tuple[int, int, int, int]:
    """(plays, completed, partial, skips)"""
    db.expire_all()
    row = db.scalar(select(UserTrackStatistics).where(UserTrackStatistics.track_id == uuid.UUID(track)))
    return (row.play_count, row.complete_count, row.partial_count, row.skip_count) if row else (0, 0, 0, 0)


def outcome(answer: dict[str, Any]) -> tuple[bool, bool, bool]:
    return answer["counted"], answer["completed"], answer["skipped"]


def thresholds(db: Session, **values: int) -> None:
    """Change the server's thresholds for plays."""
    from sonara.services.insights import config
    from sonara.services.settings import InsightsSettings, get_group, put_group

    current = get_group(db, "insights", InsightsSettings).model_dump()
    put_group(db, "insights", InsightsSettings(**{**current, **values}))
    db.commit()
    config.invalidate()
