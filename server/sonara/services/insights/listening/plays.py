"""Plays one by one: the history with filters (spec 58.4, "what is behind it"), and how a play is told on every page.

The history is read a page at a time, newest first, straight from the plays: nothing is counted or cached, so what was just played
is there, and what was deleted isn't.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from sonara.core.errors import BadRequest, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.timeutil import utc_iso
from sonara.models import Track
from sonara.services.insights.listening import asking
from sonara.services.insights.listening.asking import Asked, Page
from sonara.services.insights.listening.clients import client_labels
from sonara.services.insights.listening.reading import Narrowed, Reading
from sonara.services.insights.query import refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Label
from sonara.services.library.text import search_key
from sonara.services.timemachine import history, keys, spread
from sonara.services.timemachine.history import EventRow
from sonara.services.timemachine.session_detail import outcome

__all__ = ["history_page", "name_of", "named", "told"]

MAX_WORDS = 6
_NAMED = ("album", "artist", "playlist", "collection")  # lists a play can be started from that have a name

Place = tuple[datetime, uuid.UUID]


# --- how a play is told ----------------------------------------------------------------------------------------------------


def told(ctx: Context, read: Reading, events: Sequence[EventRow]) -> list[dict[str, Any]]:
    """These plays and starts (of recordings the person may see), with names. What wasn't recorded is None: an import knows no
    device, and before 1.15 nobody wrote down the quality."""
    tracks = named(ctx, (str(e.track_id) for e in events if e.track_id is not None))
    clients = client_labels(read.devices, {e.client_key for e in events if e.client_key})
    lists: dict[tuple[str, str], Label] = {}
    for kind in _NAMED:
        ids = {str(e.context_id) for e in events if e.context_type == kind and e.context_id is not None}
        lists.update({(kind, i): label for i, label in refs.describe(ctx, kind, ids).items()} if ids else {})
    imports = refs.describe(
        ctx, "import_source", {e.source_key for e in events if e.source_key != keys.NATIVE}
    )
    out = []
    for e in events:
        how, client = outcome(e), clients.get(e.client_key)
        out.append({
            "id": str(e.id), "started_at": utc_iso(e.started_at), "day": e.local_day.isoformat(),
            "time_precision": e.time_precision, **name_of(e.key, e.track_id, tracks, e.title_snapshot, e.artist_snapshot),
            "album": e.album_snapshot, "duration_ms": e.duration_ms,
            "played_ms": e.played_ms if e.duration_known else None, "wall_ms": e.wall_ms, "heard_ms": e.covered_ms,
            "counted": e.counted, "outcome": None if how == "unknown" else how,
            "context": _context(e, lists), "source_kind": e.source_kind or None,
            "client": {"id": e.client_key, "label": client.label, "image": None, "detail": client.detail} if client else None,
            "quality": e.quality or None, "network": e.network or None, "imported_from": _import(e.source_key, imports),
        })  # fmt: skip
    return out


def _context(e: EventRow, lists: Mapping[tuple[str, str], Label]) -> dict[str, Any] | None:
    if not e.context_type:
        return None
    found = lists.get((e.context_type, str(e.context_id)))
    return {"type": e.context_type, "id": str(e.context_id) if found is not None else None,
            "label": found.label if found is not None else None}  # fmt: skip


def _import(source: str, names: Mapping[str, Label]) -> dict[str, Any] | None:
    if source == keys.NATIVE:
        return None
    found = names.get(source)
    return {"id": source, "label": found.label if found is not None else "Removed import"}


def named(ctx: Context, tracks: Any) -> dict[str, Label]:
    return refs.describe(ctx, "track", tracks)


def name_of(key: str, track: uuid.UUID | None, tracks: Mapping[str, Label], title: str | None,
            artist: str | None) -> dict[str, Any]:  # fmt: skip
    """A recording as the library calls it today, else as it was called when it was played."""
    label = tracks.get(str(track)) if track is not None else None
    return {
        "key": key, "track_id": str(track) if label is not None else None,
        "title": label.label if label is not None else title or "Unknown track",
        "artist": (label.detail if label is not None else None) or artist, "image": label.image if label is not None else None,
    }  # fmt: skip


# --- the history --------------------------------------------------------------------------------------------------------------


def history_page(
    ctx: Context, asked: Asked, *, q: str | None = None, cursor: str | None = None, limit: int = 50
) -> dict[str, Any]:
    """What was played in the page's period, newest first. ``q``: words in the title, artist or album; every one has to be
    there. The first page tells how many plays and starts there are altogether."""
    before = _place(cursor)
    words = _words(q)

    def build(page: Page) -> Mapping[str, Any]:
        read, n = page.read, page.plays(library=True)
        found = _newest(read, n, words, before, limit + 1)
        shown = found[:limit]
        events = history.events_named(read.db, read.sc, [ident for _, ident in shown])
        rows = [events[ident] for _, ident in shown if ident in events]
        if n.hidden:
            page.warn("hidden", count=n.hidden)
        since = read.sc.sealed_before  # older plays aren't kept one by one
        if since is not None and n.since is None and (
            n.nothing or n.first >= since or not history.summarized_until(read.db, read.sc, n.first)
        ):  # fmt: skip
            since = None
        if n.since is not None:
            page.warn("summarized")
        totals = None
        if before is None and not words and not (n.nothing and n.since is not None):
            whole = {} if n.nothing else read.counts(n, [], ("plays", "events", "listened_ms")).get((), {})
            totals = {"starts": whole.get("events", 0), "plays": whole.get("plays", 0),
                      "listened_ms": whole.get("listened_ms", 0)}  # fmt: skip
        more = len(found) > limit
        return {
            "items": told(ctx, read, rows), "totals": totals,
            "next_cursor": encode_cursor([utc_iso(shown[-1][0]), str(shown[-1][1])]) if more else None,
            "kept_since": since.isoformat() if since is not None else None, "request": page.request(),
        }  # fmt: skip

    return asking.answer(ctx, "history", asked, build, keep=False)


def _place(cursor: str | None) -> Place | None:
    if not cursor:
        return None
    at, ident = decode_cursor(cursor, 2)
    try:
        return datetime.fromisoformat(str(at)).astimezone(UTC), uuid.UUID(str(ident))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def _words(q: str | None) -> list[str]:
    words = (q or "").split()
    if len(words) > MAX_WORDS:
        raise ValidationFailed({"q": [f"at most {MAX_WORDS} words"]})
    return words


def _newest(read: Reading, n: Narrowed, words: list[str], before: Place | None, limit: int) -> list[Place]:
    if n.nothing:
        return []

    def newest(part: Narrowed) -> list[Place]:
        if part.nothing:
            return []
        return spread.newest(
            read.db, read.sc, part.first, part.last, before=before, limit=limit, **read.asked(part)
        )

    if not words:
        return newest(n)
    # found in two ways, each by an index: plays of the library's tracks that are called so, and plays that matched nothing
    folded = [search_key(w) for w in words]
    tracks: frozenset[uuid.UUID] = frozenset()
    if all(folded):
        stmt = select(Track.id).where(*(Track.search_text.like(f"%{word}%") for word in folded))
        tracks = frozenset(read.db.scalars(stmt)) & (
            read.played(n.first, n.last) if n.chosen is None else n.chosen.tracks
        )
    called = spread.all_of(n.where, *(spread.called(word) for word in words))
    others = replace(n, where=called)
    return sorted([*newest(read.limited(n, tracks)), *newest(others)], reverse=True)[:limit]
