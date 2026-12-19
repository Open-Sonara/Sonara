"""Listening sessions (spec 58.8): the list, one in detail, and two to four beside each other.

A session is what ``timemachine/sessions.py`` says it is. The list reads the sessions that are stored and only looks into those of
its page; one session is read play by play (``timemachine/session_detail.py``). What the person may not see is left out of its
music and counted; how long it was and how many plays it had stays what it was.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from sonara.core.errors import BadRequest, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.timeutil import utc_iso
from sonara.services.analytics.breakdown import Breakdown
from sonara.services.analytics.catalog import FullCatalog
from sonara.services.insights import registry
from sonara.services.insights.listening import asking, sittings
from sonara.services.insights.listening.asking import Asked, Page
from sonara.services.insights.listening.clients import client_labels
from sonara.services.insights.listening.facets import FACETS
from sonara.services.insights.listening.measures import percent
from sonara.services.insights.listening.plays import name_of, named, told
from sonara.services.insights.listening.reading import Reading
from sonara.services.insights.query import engine, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Coverage, Label, Plan
from sonara.services.insights.scope import as_person
from sonara.services.timemachine import keys, session_detail, sessions
from sonara.services.timemachine.session_detail import SessionDetail
from sonara.services.timemachine.sessions import SessionRow

__all__ = ["MAX_COMPARED", "ORDERS", "compare", "session", "session_list"]

Order = Literal["newest", "longest", "most_music", "most_plays"]
ORDERS: dict[str, str] = {
    "newest": "Newest first",
    "longest": "Longest",
    "most_music": "Most music",
    "most_plays": "Most plays",
}
_BY: dict[str, sessions.Leading] = {
    "longest": "length_ms",
    "most_music": "listened_ms",
    "most_plays": "plays",
}
NAMES = 3  # artists and genres a row of the list names
MAX_COMPARED = 4
STEP_DAYS = 31  # how far back the list looks at once; twice as far every time nothing is there
SHOWN = 12  # artists, genres… of one session


# --- the list ----------------------------------------------------------------------------------------------------------------


def session_list(
    ctx: Context, asked: Asked, *, order: str = "newest", cursor: str | None = None, limit: int = 30
) -> dict[str, Any]:
    """The sessions that began in the page's period. The first page also says how many there are and how long they are.
    ``missing_days``: days whose sessions aren't counted yet, after the person chose another gap between sessions."""
    if order not in ORDERS:
        raise ValidationFailed({"order": [f"there are {', '.join(ORDERS)}"]})
    after = _place(cursor, order)

    def build(page: Page) -> Mapping[str, Any]:
        read = page.read
        if order == "newest":
            found, missing = _newest(page, after[0] if after else None, limit + 1)
            shown = found[:limit]
            more = [order, utc_iso(shown[-1].started_at), str(shown[-1].id)] if len(found) > limit else None
        else:
            start = int(after[0]) if after else 0
            found, missing = _leading(page, _BY[order], start + limit + 1)
            shown = found[start : start + limit]
            more = [order, str(start + limit), ""] if len(found) > start + limit else None
        totals = None
        if after is None:
            answer = page.ask(
                page.question(
                    ["sessions", "average_length_ms", "longest_ms", "length_ms", "plays", "listened_ms"]
                )
            )
            totals = {key: value["value"] for key, value in answer["totals"].items()}
        return {
            "order": order, "orders": [{"id": key, "label": label} for key, label in ORDERS.items()],
            "items": _rows(ctx, read, shown), "totals": totals, "next_cursor": encode_cursor(more) if more else None, "missing_days": missing,
        }  # fmt: skip

    return asking.answer(ctx, "sessions", asked, build, also=(order, cursor, limit))


def _place(cursor: str | None, order: str) -> tuple[Any, ...] | None:
    if not cursor:
        return None
    said, at, ident = (str(v) for v in decode_cursor(cursor, 3))
    try:
        if said != order:
            raise ValueError("a cursor of another order")
        if order != "newest":
            return (max(0, int(at)),)
        return ((datetime.fromisoformat(at).astimezone(UTC), uuid.UUID(ident)),)
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def _newest(
    page: Page, before: tuple[datetime, uuid.UUID] | None, wanted: int
) -> tuple[list[SessionRow], int]:
    """The latest sessions, read backwards a month or more at a time."""
    read, first, last = page.read, page.span.first, page.span.last
    if read.first_day is None:
        return [], 0
    first = max(first, read.first_day)
    if before is not None:
        last = min(last, before[0].date() + timedelta(days=1))
    out: list[SessionRow] = []
    missing, step = 0, STEP_DAYS
    while last >= first and len(out) < wanted:
        start = max(first, last - timedelta(days=step - 1))
        rows, left = sittings.rows(read, _plan(page, start, last))
        out += sorted((r for r in rows if before is None or (r.started_at, r.id) < before),
                      key=lambda r: (r.started_at, r.id), reverse=True)  # fmt: skip
        missing += left
        last, step = start - timedelta(days=1), step * 2
    return out[:wanted], missing


def _leading(page: Page, by: sessions.Leading, wanted: int) -> tuple[list[SessionRow], int]:
    read, span = page.read, page.span
    if page.filters is None:
        found = sessions.rows(read.db, read.sc, span.first, span.last, leading=(by, wanted))
        rows, missing = [r for r in found.rows if r.plays], sum((b - a).days + 1 for a, b in found.missing)
    else:
        rows, missing = sittings.rows(read, _plan(page, span.first, span.last))
    return sorted(rows, key=lambda r: (-getattr(r, by), -r.started_at.timestamp(), str(r.id)))[
        :wanted
    ], missing


def _plan(page: Page, first: date, last: date) -> Plan:
    return Plan((), (), replace(page.span, first=first, last=last), page.filters)


def _rows(ctx: Context, read: Reading, found: Sequence[SessionRow]) -> list[dict[str, Any]]:
    played = sessions.tracks_of(read.db, read.sc, found)
    seen = read.visible({track for tracks in played.values() for track in tracks})
    artists, genres = read.values(FACETS["artist"], seen), read.values(FACETS["genre"], seen)
    leading: dict[str, dict[uuid.UUID, Counter[str]]] = {"artist": {}, "genre": {}}
    for ident, tracks in played.items():
        for name, said in (("artist", artists), ("genre", genres)):
            counted: Counter[str] = Counter()
            for track, plays in tracks.items():
                for value in said[track] if track in seen else ():
                    counted[value] += plays
            leading[name][ident] = counted
    names = {
        kind: refs.describe(ctx, kind, {i for counted in of.values() for i, _ in _most(counted)}) for kind, of in leading.items()
    }  # fmt: skip
    clients = client_labels(read.devices, {r.client_key for r in found if r.client_key})
    imports = refs.describe(
        ctx, "import_source", {r.source_key for r in found if r.source_key != keys.NATIVE}
    )
    return [
        {**_summary(r, clients, imports),
         **{f"{kind}s": [{**_key(i, names[kind][i]), "plays": plays} for i, plays in _most(of[r.id]) if i in names[kind]]
            for kind, of in leading.items()},
         "different_artists": len(leading["artist"][r.id]) if not r.summarized else None,
         "different_genres": len(leading["genre"][r.id]) if not r.summarized else None}
        for r in found
    ]  # fmt: skip


def _most(counted: Counter[str]) -> list[tuple[str, int]]:
    return sorted(counted.items(), key=lambda c: (-c[1], c[0]))[:NAMES]


def _key(ident: str, label: Label) -> dict[str, Any]:
    return {"id": ident, "label": label.label, "image": label.image, "detail": label.detail}


def _summary(r: SessionRow, clients: Mapping[str, Label], imports: Mapping[str, Label]) -> dict[str, Any]:
    client, source = clients.get(r.client_key), imports.get(r.source_key)
    return {
        "id": str(r.id), "day": r.day.isoformat(), "started_at": utc_iso(r.started_at), "ended_at": utc_iso(r.ended_at),
        "length_ms": r.length_ms, "listened_ms": r.listened_ms, "starts": r.events, "plays": r.plays, "completed": r.completed,
        "skips": r.skipped, "completion_rate": percent(r.completed, r.known_plays), "tracks": r.tracks,
        "client": _key(r.client_key, client) if client is not None else None,
        "imported_from": None if r.source_key == keys.NATIVE
        else {"id": r.source_key, "label": source.label if source is not None else "Removed import"},
        "approximate": r.approximate, "truncated": r.truncated, "gap_min": r.gap_min, "summarized": r.summarized,
    }  # fmt: skip


# --- one ------------------------------------------------------------------------------------------------------------------------


def session(ctx: Context, ident: uuid.UUID) -> dict[str, Any]:
    """One session, play by play. NotFound when none of the person's begins with this play."""
    with as_person(ctx.db, ctx.user):
        _ = ctx.known
        with engine.read_only(ctx):
            read = asking.reading(ctx)
            detail = session_detail.read(read.db, read.sc, ident)
            return {**_detail(ctx, read, FullCatalog(read.db), detail), "plays": told(ctx, read, detail.events),
                    "track_ids": [str(e.track_id) for e in detail.events if e.counted and e.track_id is not None],
                    **_stamp(ctx)}  # fmt: skip


def _stamp(ctx: Context) -> dict[str, Any]:
    return {"computed_at": utc_iso(ctx.now), "calculation_version": registry.CALCULATION_VERSION}


DIMENSIONS = {
    "artists": "artist",
    "genres": "genre",
    "subgenres": "genre",
    "version_types": None,
    "decades": None,
}


def _detail(ctx: Context, read: Reading, catalog: FullCatalog, detail: SessionDetail) -> dict[str, Any]:
    parts = detail.breakdowns(catalog, DIMENSIONS)
    energy, outcomes, repeated = detail.energy(catalog), detail.outcomes(), detail.repeated()
    tracks = named(ctx, (str(r.track_id) for r in repeated if r.track_id is not None))
    analyzed = sum(p.energy is not None for p in energy.points)
    return {
        "session": _rows(ctx, read, [detail.whole])[0],
        "breakdowns": {name: _shares(ctx, catalog, part) for name, part in parts.items()},
        "energy": {
            "points": [{"started_at": utc_iso(p.started_at), "track_id": str(p.track_id) if p.track_id else None,
                        "energy": p.energy} for p in energy.points],
            "mean": energy.mean, "change": energy.change, "trend": energy.trend,
            "coverage": Coverage("energy", analyzed, len(energy.points)).out(),
        },
        "repeated": [{**name_of(r.key, r.track_id, tracks, r.title, r.artist), "plays": r.plays,
                      "listened_ms": r.listened_ms} for r in repeated],
        "outcomes": {"pattern": [None if o == "unknown" else o for o in outcomes.pattern],
                     **{o: outcomes.counts[o] for o in ("completed", "partial", "skipped", "continued", "unknown")}},
        "hidden": detail.hidden,
    }  # fmt: skip


def _shares(ctx: Context, catalog: FullCatalog, part: Breakdown) -> dict[str, Any]:
    """The values of one dimension with their part of the session. A play with two genres counts for both, so the parts are of
    the sum over the values (``part_of``)."""
    entity, total = DIMENSIONS[part.dimension], part.total()
    names: Mapping[str, Label]
    if entity is not None:
        names = refs.describe(ctx, entity, part.values)
    else:
        names = {i: Label(name) for i, name in catalog.labels(part.dimension, part.values).items() if name}
    ranked = part.top(names={i: label.label for i, label in names.items()})
    return {
        "values": [{**_key(i, names[i]), "plays": v.plays, "listened_ms": v.listened_ms, "share": percent(v.plays, total)}
                   for i, v, _ in ranked if i in names][:SHOWN],
        "different": len(ranked), "part_of": total,
        "coverage": Coverage(part.dimension, part.known_plays, part.plays).out(),
    }  # fmt: skip


# --- beside each other ----------------------------------------------------------------------------------------------------------


def compare(ctx: Context, idents: Sequence[uuid.UUID]) -> dict[str, Any]:
    """Two to four sessions beside each other, and the music they have in common."""
    wanted = list(dict.fromkeys(idents))
    if not 2 <= len(wanted) <= MAX_COMPARED:
        raise ValidationFailed({"ids": [f"give 2 to {MAX_COMPARED} different sessions"]})
    with as_person(ctx.db, ctx.user):
        _ = ctx.known
        with engine.read_only(ctx):
            read, catalog = asking.reading(ctx), FullCatalog(ctx.db)
            details = [session_detail.read(read.db, read.sc, ident) for ident in wanted]
            played = [{r.track_id for r in d.rows() if r.plays and r.track_id is not None} for d in details]
            facts = catalog.facts({t for found in played for t in found})
            common: dict[str, Any] = {"tracks": set.intersection(*played)}
            for name in ("artists", "genres"):
                common[name] = set.intersection(
                    *({v for t in found if t in facts for v in facts[t].values(name)} for found in played)
                )
            return {
                "items": [_detail(ctx, read, catalog, d) for d in details],
                "common": {name: _named(ctx, kind, common[name])
                           for name, kind in (("tracks", "track"), ("artists", "artist"), ("genres", "genre"))},
                **_stamp(ctx),
            }  # fmt: skip


def _named(ctx: Context, kind: str, ids: Iterable[Any]) -> dict[str, Any]:
    found = refs.describe(ctx, kind, (str(i) for i in ids))
    items = sorted(found.items(), key=lambda f: (f[1].label.casefold(), f[0]))
    return {"total": len(items), "items": [_key(i, label) for i, label in items[:SHOWN]]}
