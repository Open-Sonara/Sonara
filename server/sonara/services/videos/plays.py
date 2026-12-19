"""How often a person watched a video, and when last (Phase 43): ``video_plays``.

The video player reports a play once it has really shown a video for :func:`counts_after_ms` (the rule plays of songs
follow, ``insights.play_min_seconds`` and ``play_min_percent``), also when the video stands in for the song; the song's
own play stays in the listening history. Nothing is counted while the person's listening history is off or in a
private session: a running count can't leave those out afterwards.

Nothing was recorded before Phase 43, so :func:`totals` and :func:`of` say nothing about earlier watching.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import MusicVideo, PublicProfile, TrackVideoLink, User, VideoFile, VideoPlay


@dataclass(frozen=True, slots=True)
class Plays:
    plays: int
    last_at: datetime


def counts_after_ms(db: Session, duration_ms: int | None) -> int:
    """How long a video must have been watched to count as a play."""
    from sonara.services.insights import config

    settings = config.settings(db)
    seconds = settings.play_min_seconds * 1000
    return min(seconds, duration_ms * settings.play_min_percent // 100) if duration_ms else seconds


def record(db: Session, user: User, video: MusicVideo, *, now: datetime | None = None) -> bool:
    """Count one play of a video. False when it isn't counted: the history is off, a private session runs, or the last
    play was counted less than one play's length ago (a report sent twice)."""
    from sonara.services import now_playing

    now = now or utcnow()
    profile = db.get(PublicProfile, user.id)
    if not user.history_enabled or (profile is not None and now_playing.private_session(profile, now)):
        return False
    duration = video.duration_ms or db.scalar(
        select(VideoFile.duration_ms)
        .where(VideoFile.video_id == video.id, VideoFile.status == "present")
        .limit(1)
    )
    counted = insert(VideoPlay).values(video_id=video.id, user_id=user.id, plays=1, last_at=now)
    row = db.scalar(
        counted.on_conflict_do_update(
            index_elements=["video_id", "user_id"],
            set_={"plays": VideoPlay.plays + 1, "last_at": now},
            where=VideoPlay.last_at <= now - timedelta(milliseconds=counts_after_ms(db, duration)),
        ).returning(VideoPlay.plays)
    )
    return row is not None


def of(
    db: Session, user_id: uuid.UUID, *, since: datetime | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    """The videos a person watched, last watched first. Theirs only: never show it to anyone else."""
    stmt = (
        select(VideoPlay, MusicVideo)
        .join(MusicVideo, MusicVideo.id == VideoPlay.video_id)
        .where(VideoPlay.user_id == user_id)
        .order_by(VideoPlay.last_at.desc(), VideoPlay.video_id)
        .limit(limit)
    )
    if since is not None:
        stmt = stmt.where(VideoPlay.last_at >= since)
    return [{"video_id": video.id, "title": video.title, "artist": video.artist, "kind": video.kind,
             "plays": row.plays, "last_at": row.last_at} for row, video in db.execute(stmt)]  # fmt: skip


def totals(db: Session, video_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, Plays]:
    """Everyone's plays per video, without saying whose (for the library's own pages). A video missing here was never
    counted."""
    if not video_ids:
        return {}
    rows = db.execute(
        select(VideoPlay.video_id, func.sum(VideoPlay.plays), func.max(VideoPlay.last_at))
        .where(in_values(VideoPlay.video_id, set(video_ids)))
        .group_by(VideoPlay.video_id)
    )
    return {video_id: Plays(int(plays), last_at) for video_id, plays, last_at in rows}


def forget(db: Session, user_id: uuid.UUID, *, since: datetime | None = None, until: datetime | None = None,
           before: datetime | None = None, tracks: Collection[uuid.UUID] | None = None, dry_run: bool = False) -> int:  # fmt: skip
    """The listening history was deleted: its video plays go too. Deleting some time takes the videos last watched in it
    whole, since there is no time per play; ``tracks``: only videos of these. ``before``: a deletion done again after a
    restore, which leaves what was watched after it. ``dry_run`` only counts."""
    where = [VideoPlay.user_id == user_id]
    if since is not None:
        where.append(VideoPlay.last_at >= since)
    if until is not None:
        where.append(VideoPlay.last_at < until)
    if before is not None:
        where.append(VideoPlay.last_at <= before)
    if tracks is not None:
        theirs = select(TrackVideoLink.video_id).where(
            TrackVideoLink.status == "confirmed", in_values(TrackVideoLink.track_id, list(tracks))
        )
        where.append(VideoPlay.video_id.in_(theirs))
    if dry_run:
        return db.scalar(select(func.count()).select_from(VideoPlay).where(*where)) or 0
    return int(getattr(db.execute(delete(VideoPlay).where(*where)), "rowcount", 0) or 0)


def export(db: Session, user_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = db.execute(
        select(VideoPlay, MusicVideo)
        .join(MusicVideo, MusicVideo.id == VideoPlay.video_id)
        .where(VideoPlay.user_id == user_id)
        .order_by(VideoPlay.last_at.desc())
    )
    return [{"title": video.title, "artist": video.artist, "source": video.source_kind, "plays": row.plays,
             "last_watched_at": utc_iso(row.last_at)} for row, video in rows]  # fmt: skip


__all__ = ["Plays", "counts_after_ms", "export", "forget", "of", "record", "totals"]
