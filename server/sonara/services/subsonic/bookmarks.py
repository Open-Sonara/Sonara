"""Bookmarks from Subsonic apps (Phase 39): where someone stopped in a song (``subsonic_bookmarks``), one per person
and song. Apps use them for long recordings; Sonara's own players don't show them."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from sonara.models import SubsonicBookmark, Track
from sonara.services.subsonic import mappers
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.envelope import iso

MAX_COMMENT = 500


def listed(ctx: Ctx) -> list[dict[str, Any]]:
    """``bookmarks.bookmark``: the caller's bookmarks on songs they can see that are available, latest change
    first."""
    rows = ctx.db.execute(
        select(SubsonicBookmark, Track)
        .join(Track, Track.id == SubsonicBookmark.track_id)  # an ORM entity: the person's restrictions apply
        .where(SubsonicBookmark.user_id == ctx.user.id, Track.available.is_(True))
        .order_by(SubsonicBookmark.changed_at.desc(), SubsonicBookmark.track_id)
    ).all()
    children = mappers.songs(ctx, [track for _, track in rows])
    return [
        {
            "entry": child,
            "position": bookmark.position_ms,
            "username": ctx.user.username,
            "comment": bookmark.comment,
            "created": iso(bookmark.created_at),
            "changed": iso(bookmark.changed_at),
        }
        for (bookmark, _), child in zip(rows, children, strict=True)
    ]


def save(ctx: Ctx, track: Track, *, position_ms: int, comment: str) -> None:
    """Create or replace the caller's bookmark on ``track``."""
    stmt = insert(SubsonicBookmark).values(
        user_id=ctx.user.id, track_id=track.id, position_ms=position_ms, comment=comment
    )
    ctx.db.execute(
        stmt.on_conflict_do_update(
            index_elements=[SubsonicBookmark.user_id, SubsonicBookmark.track_id],
            set_={
                "position_ms": stmt.excluded.position_ms,
                "comment": stmt.excluded.comment,
                "changed_at": func.now(),
            },
        )
    )


def remove(ctx: Ctx, track: Track) -> None:
    ctx.db.execute(
        delete(SubsonicBookmark).where(
            SubsonicBookmark.user_id == ctx.user.id, SubsonicBookmark.track_id == track.id
        )
    )
