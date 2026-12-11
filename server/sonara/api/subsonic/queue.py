"""The play queue and bookmarks (B3): ``savePlayQueue``, ``getPlayQueue``, ``savePlayQueueByIndex``,
``getPlayQueueByIndex`` (OpenSubsonic ``indexBasedQueue``), ``getBookmarks``, ``createBookmark``, ``deleteBookmark``.

The play queue is Sonara's own remembered queue (``playback_queues``), the one Sonara's players restore: saving it
from an app replaces what the website and the desktop app continue from, and the other way round (cross-device
resume). Shuffle and repeat stay as Sonara's players set them; ``changedBy`` is the app that saved it last, or
"Sonara". Everything here needs ``library.stream``, like ``/playback/queue``.

An app saves the queue it has, often from its own cache: ids that are unknown, hidden or unavailable are left out
instead of failing the save (the current song moves to the next one kept), and a queue longer than Sonara's
(``playback.MAX_QUEUE``) is kept as that many songs around the current one.
"""

from __future__ import annotations

import uuid
from typing import Any

from sonara.api.subsonic.registry import Payload, method
from sonara.models import Track
from sonara.services import playback
from sonara.services.subsonic import bookmarks, mappers, visibility
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.envelope import iso
from sonara.services.subsonic.errors import invalid, missing
from sonara.services.subsonic.visibility import get_visible_track

PERMISSION = "library.stream"
MAX_POSITION_MS = 2**31 - 1  # playback_queues.position_ms is an integer column
SONARA_PLAYERS = "Sonara"


# --- play queue ---------------------------------------------------------------------------------------------------


def _kept(ctx: Ctx, values: list[str], current: int) -> tuple[list[Track], int]:
    """The songs to queue from ``values`` (repeats allowed) and the index of the current one among them, given the
    current one's position in ``values``: what the person can't play is left out (the current song becomes the next
    one kept, else the last), and at most ``playback.MAX_QUEUE`` songs around the current one are kept."""
    tracks: list[Track] = []
    index = None
    for position, track in enumerate(visibility.visible_tracks_by_position(ctx, values)):
        if track is None:
            continue
        if index is None and position >= current:
            index = len(tracks)
        tracks.append(track)
    if not tracks:
        return [], 0
    index = len(tracks) - 1 if index is None else index
    if len(tracks) > playback.MAX_QUEUE:
        start = max(0, min(index - playback.MAX_QUEUE // 2, len(tracks) - playback.MAX_QUEUE))
        tracks, index = tracks[start : start + playback.MAX_QUEUE], index - start
    return tracks, index


def _save(ctx: Ctx, tracks: list[Track], current_index: int) -> None:
    """Replace the queue with ``tracks``; none clears it. A save that keeps the same songs only moves the current
    song and the position (Sonara's players don't see it as a new queue)."""
    position = ctx.params.int("position", 0, min=0, max=MAX_POSITION_MS) or 0
    state = playback.get_queue(ctx.db, ctx.user)
    queue = state.queue
    track_ids = [t.id for t in tracks]
    if track_ids and [t.id for t in state.tracks] == track_ids:
        fields: dict[str, object] = {"position_ms": position}
        if current_index != queue.current_index:
            fields["current_index"] = current_index
        playback.update_queue_state(
            ctx.db, ctx.user, fields=fields, expected_version=None, changed_by=ctx.client
        )
        return
    playback.replace_queue(ctx.db, ctx.user, track_ids=track_ids, current_index=current_index,
                           position_ms=position if track_ids else 0, shuffle=queue.shuffle,
                           repeat_mode=queue.repeat_mode, context_type=None, context_id=None,
                           expected_version=None, changed_by=ctx.client)  # fmt: skip


def _load(ctx: Ctx) -> tuple[int, dict[str, Any]] | None:
    """``(current index, the fields both play queue shapes share)``, or None for an empty queue."""
    state = playback.get_queue(ctx.db, ctx.user)
    if not state.tracks:
        return None
    queue = state.queue
    index = max(0, min(queue.current_index, len(state.tracks) - 1))
    return index, {
        "position": queue.position_ms,
        "username": ctx.user.username,
        "changed": iso(queue.updated_at),
        "changedBy": queue.changed_by or SONARA_PLAYERS,
        "entry": mappers.songs(ctx, state.tracks),
    }


@method("savePlayQueue")
def save_play_queue(ctx: Ctx) -> Payload:
    """``id`` (repeatable), ``current`` (required with ids, one of them: its first occurrence), ``position`` (ms)."""
    ctx.require(PERMISSION)
    values = ctx.params.list("id")
    position = 0
    if values:
        current = ctx.params.required("current")
        try:
            wanted = str(uuid.UUID(current.strip()))
        except ValueError:
            wanted = None
        given: list[str | None] = []
        for value in values:
            try:
                given.append(str(uuid.UUID(value.strip())))
            except ValueError:
                given.append(None)
        if wanted is None or wanted not in given:
            raise invalid("current", "must be one of the ids")
        position = given.index(wanted)
    tracks, index = _kept(ctx, values, position)
    _save(ctx, tracks, index)
    return {}


@method("getPlayQueue")
def get_play_queue(ctx: Ctx) -> Payload:
    """``playQueue`` (``current``, ``position``, ``username``, ``changed``, ``changedBy``, ``entry``); nothing when the
    queue is empty."""
    ctx.require(PERMISSION)
    loaded = _load(ctx)
    if loaded is None:
        return {}
    index, fields = loaded
    return {"playQueue": {"current": fields["entry"][index]["id"], **fields}}


@method("savePlayQueueByIndex")
def save_play_queue_by_index(ctx: Ctx) -> Payload:
    """``id`` (repeatable; repeats allowed), ``currentIndex`` (0-based; required with ids; out of range → 10),
    ``position`` (ms). No ids clears the queue."""
    ctx.require(PERMISSION)
    values = ctx.params.list("id")
    index = ctx.params.int("currentIndex")
    if values and index is None:
        raise missing("currentIndex")
    if index is not None and not 0 <= index < len(values):
        raise invalid("currentIndex", "is out of range")
    tracks, kept_index = _kept(ctx, values, index or 0)
    _save(ctx, tracks, kept_index)
    return {}


@method("getPlayQueueByIndex")
def get_play_queue_by_index(ctx: Ctx) -> Payload:
    """``playQueueByIndex`` (``currentIndex``, ``position``, ``username``, ``changed``, ``changedBy``, ``entry``);
    nothing when the queue is empty."""
    ctx.require(PERMISSION)
    loaded = _load(ctx)
    if loaded is None:
        return {}
    index, fields = loaded
    return {"playQueueByIndex": {"currentIndex": index, **fields}}


# --- bookmarks ----------------------------------------------------------------------------------------------------


@method("getBookmarks")
def get_bookmarks(ctx: Ctx) -> Payload:
    ctx.require(PERMISSION)
    return {"bookmarks": {"bookmark": bookmarks.listed(ctx)}}


@method("createBookmark")
def create_bookmark(ctx: Ctx) -> Payload:
    """``id`` (a song), ``position`` (ms), ``comment`` (at most 500 characters). Replaces the song's bookmark."""
    ctx.require(PERMISSION)
    value = ctx.params.required("id")
    position = ctx.params.required_int("position", min=0)
    comment = ctx.params.str("comment") or ""
    if len(comment) > bookmarks.MAX_COMMENT:
        raise invalid("comment", f"must be at most {bookmarks.MAX_COMMENT} characters")
    bookmarks.save(ctx, get_visible_track(ctx, value), position_ms=position, comment=comment)
    return {}


@method("deleteBookmark")
def delete_bookmark(ctx: Ctx) -> Payload:
    ctx.require(PERMISSION)
    bookmarks.remove(ctx, get_visible_track(ctx, ctx.params.required("id")))
    return {}
