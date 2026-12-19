"""Which versions of songs somebody plays (§58.16): covers, nightcore, live recordings, remixes… by recordings (what share each
kind has, and how that changed) and by works (which version of a song is played most, and which covers are played more than
the original), the remixers played most, and played versions whose original isn't in the library.

Works are confirmed links only; a type somebody only suggested counts and is shown as suggested. Nothing here gets music: the
originals are asked for through ``POST /library/missing-originals/actions``, with its permissions and rules.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from statistics import fmean
from typing import Any

from sqlalchemy import select

from sonara.core.sql import in_values
from sonara.models import MissingOriginalRecord, RecordingRelationship, Track
from sonara.services.analytics.breakdown import Weight
from sonara.services.insights.discovery import _pages
from sonara.services.insights.discovery._pages import Page, change, drill
from sonara.services.insights.query import filters, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare, Period
from sonara.services.insights.registry import MIN_PLAYS, Definition, define
from sonara.services.insights.taste.evolution import shares
from sonara.services.insights.taste.reading import Listening, Reader, Step, compared, steps_out
from sonara.services.insights.taste.sentences import say
from sonara.services.timemachine import history

__all__ = ["versions_page"]

TOP = 10
MIN_WORK_PLAYS = 5  # a song played less often has no version "played most"
TREND_STEPS = 4
TREND_POINTS = 1.0
# types of a recording that is (an edition of) the first one, not another performance or an edit
ORIGINAL_TYPES = frozenset({"none", "original", "remastered", "explicit", "clean"})
NOT_SHOWN = frozenset({"unknown"})

define(
    Definition("version_types", "Kinds of versions", "count",
               "What a recording is: a cover, nightcore, live, a remix… One with several kinds counts for each.",
               "Recordings Sonara looked for versions of. Suggested kinds count until somebody rejects them.", group="taste"),
    Definition("work_versions", "Versions of one song", "count",
               "Recordings with a confirmed link to the same work. Mashups and medleys of several works are left out.",
               group="taste"),
    Definition("cover_over_original", "Covers played more than the original", "count",
               "Songs whose original is in the library too, where a cover has more plays in the period.", group="taste"),
)  # fmt: skip


def versions_page(
    ctx: Context, period: Period, compare: Compare | Period | None, weight: Weight = "time"
) -> dict[str, Any]:
    return _pages.answer(
        ctx, "versions", period, lambda page: _build(page, weight), compare=compare, key=weight
    )


def _build(page: Page, weight: Weight) -> dict[str, Any]:
    ctx, span = page.ctx, page.span
    reader = Reader(ctx)
    now, then = compared(page, reader)
    parts = now.parts(("version_types", "works"))
    page.cover("version_types", parts["version_types"].known_plays, now.plays)
    page.cover("works", parts["works"].known_plays, now.plays)
    grain, steps = reader.steps(span)
    over = [(s, reader.between(s.first, s.last)) for s in steps]
    return {
        "weight": weight,
        "types": _types(reader, now, then, weight),
        "covers": _covers(now),
        "editions": _editions(ctx, now),
        "works": _works(ctx, reader, now),
        "covers_over_originals": _over_originals(ctx, reader, now),
        "remixers": _remixers(reader, now),
        "nightcore": _nightcore(now, over),
        "missing_originals": _missing(ctx, now),
        "over_time": _over_time(reader, grain, over),
    }  # fmt: skip


# --- recordings -------------------------------------------------------------------------------------------------------------


def _types(reader: Reader, now: Listening, then: Listening | None, weight: Weight) -> list[dict[str, Any]]:
    """Every kind with its part of the listening whose kind is known (several kinds of one recording each count)."""
    part = now.parts(("version_types",))["version_types"]
    names = reader.catalog.labels("version_types", part.values)
    known = part.known_plays if weight == "plays" else part.known_ms

    def share(found: Listening | None, key: str) -> float | None:
        if found is None:
            return None
        of = found.parts(("version_types",))["version_types"]
        whole = of.known_plays if weight == "plays" else of.known_ms
        if of.known_plays < MIN_PLAYS or not whole:
            return None
        return round(100 * (of.values[key].amount(weight) if key in of.values else 0) / whole, 1)

    return [
        {"id": k, "name": names.get(k) or k, "plays": v.plays, "listened_ms": v.listened_ms, "recordings": v.recordings,
         "suggested_plays": v.suggested_plays, "share": change(share(now, k), share(then, k), enough=False, unit="percent"),
         "drill": drill("listening", ("version_type", "eq", k))}
        for k, v, _ in part.top(None, weight) if known and k not in NOT_SHOWN
    ]  # fmt: skip


def _covers(now: Listening) -> dict[str, Any]:
    part = now.parts(("version_types",))["version_types"]
    covers = part.values.get("cover")
    enough = part.known_plays >= MIN_PLAYS and part.known_ms > 0
    share = round(100 * (covers.listened_ms if covers else 0) / part.known_ms, 1) if enough else None
    return {"plays": covers.plays if covers else 0, "listened_ms": covers.listened_ms if covers else 0, "share_of_time": share,
            "enough_data": enough, "sentence": say("covers", percent=share) if share is not None else None,
            "drill": drill("listening", ("version_type", "eq", "cover"))}  # fmt: skip


def _editions(ctx: Context, now: Listening) -> dict[str, Any]:
    """Plays of recordings marked explicit and of those marked clean (by their files or the services that know them)."""
    table: Any = Track.__table__
    marked: dict[uuid.UUID, bool | None] = dict(ctx.db.execute(select(table.c.id, table.c.explicit).where(in_values(table.c.id, list(now.rows)))).all()) if now.rows else {}  # fmt: skip
    plays = {True: 0, False: 0, None: now.unmatched_plays}
    for track_id, row in now.rows.items():
        plays[marked.get(track_id)] += row.plays
    known = plays[True] + plays[False]
    return {"explicit_plays": plays[True], "clean_plays": plays[False], "unknown_plays": plays[None],
            "explicit_share": round(100 * plays[True] / known, 1) if known >= MIN_PLAYS else None,
            "drill": drill("listening", ("explicit", "eq", True))}  # fmt: skip


def _remixers(reader: Reader, now: Listening) -> list[dict[str, Any]]:
    part = now.parts(("remixers",))["remixers"]
    names = reader.catalog.labels("remixers", part.values)
    return [{"id": k, "name": names.get(k), "artist_id": None if k.startswith("n:") else k, "plays": v.plays,
             "listened_ms": v.listened_ms, "recordings": v.recordings, "drill": drill("listening", ("remixer", "eq", k))}
            for k, v, _ in part.top(TOP)]  # fmt: skip


def _nightcore(now: Listening, over: list[tuple[Step, Listening]]) -> dict[str, Any]:
    """Its share step by step, and whether the later half of them has more of it than the earlier one."""
    part = now.parts(("version_types",))["version_types"]
    plays = part.values["nightcore"].plays if "nightcore" in part.values else 0
    values = []
    for _, listening in over:
        of = listening.parts(("version_types",))["version_types"]
        values.append(shares(of).get("nightcore", 0.0) if of.known_plays >= MIN_PLAYS else None)
    known = [v for v in values if v is not None]
    direction = None
    if len(known) >= TREND_STEPS and any(known):
        half = len(known) // 2
        moved = fmean(known[-half:]) - fmean(known[:half])
        direction = "up" if moved >= TREND_POINTS else "down" if moved <= -TREND_POINTS else "steady"
    sentence = say("nightcore_none") if len(known) >= TREND_STEPS and not any(known) else say(f"nightcore_{direction}") if direction else None  # fmt: skip
    return {
        "plays": plays, "share": round(shares(part).get("nightcore", 0.0), 1) if part.known_plays >= MIN_PLAYS else None,
        "direction": direction, "sentence": sentence, "values": [round(v, 1) if v is not None else None for v in values],
        "enough_data": len(known) >= TREND_STEPS, "drill": drill("listening", ("version_type", "eq", "nightcore")),
    }  # fmt: skip


def _over_time(reader: Reader, grain: str, over: list[tuple[Step, Listening]]) -> dict[str, Any]:
    whole: dict[str, int] = defaultdict(int)
    parts = [listening.parts(("version_types",))["version_types"] for _, listening in over]
    for part in parts:
        for key, value in part.values.items():
            whole[key] += value.plays
    chosen = [k for k in sorted(whole, key=lambda k: (-whole[k], k)) if whole[k] and k not in NOT_SHOWN][:8]
    names = reader.catalog.labels("version_types", chosen)
    enough = [p.known_plays >= MIN_PLAYS for p in parts]
    of = [shares(p) for p in parts]
    return {
        "grain": grain,
        "steps": [{**step, "enough_data": ok} for step, ok in zip(steps_out(over), enough, strict=True)],
        "series": [{"id": k, "name": names.get(k) or k,
                    "values": [round(s.get(k, 0.0), 1) if ok else None for s, ok in zip(of, enough, strict=True)]}
                   for k in chosen],
    }  # fmt: skip


# --- works ------------------------------------------------------------------------------------------------------------------


def _version(
    ctx: Context, now: Listening, names: Mapping[str, Any], track_id: uuid.UUID, types: Iterable[str]
) -> dict[str, Any]:
    row, name = now.rows.get(track_id), names.get(str(track_id))
    return {"track_id": str(track_id), "title": name.label if name else None, "artist": name.detail if name else None,
            "image": name.image if name else None, "types": [t for t in types if t != "none"], "plays": row.plays if row else 0,
            "listened_ms": row.listened_ms if row else 0}  # fmt: skip


def _by_work(now: Listening) -> dict[str, list[uuid.UUID]]:
    """The played recordings of each work, most played first."""
    out: dict[str, list[uuid.UUID]] = defaultdict(list)
    for track_id, row in now.rows.items():
        works = now.facts[track_id].works if track_id in now.facts else ()
        if row.plays and len(works) == 1:
            out[works[0]].append(track_id)
    for found in out.values():
        found.sort(key=lambda t: (-now.rows[t].plays, -now.rows[t].listened_ms, str(t)))
    return out


def _works(ctx: Context, reader: Reader, now: Listening) -> dict[str, Any]:
    """Songs of which several recordings were played, and the one played most."""
    several = {w: found for w, found in _by_work(now).items()
               if len(found) > 1 and sum(now.rows[t].plays for t in found) >= MIN_WORK_PLAYS}  # fmt: skip
    chosen = sorted(several, key=lambda w: (-sum(now.rows[t].plays for t in several[w]), w))[:TOP]
    titles = reader.catalog.labels("works", chosen)
    names = refs.describe(ctx, "track", [str(t) for w in chosen for t in several[w][:5]])
    items = []
    for work in chosen:
        found = several[work]
        first, second = now.rows[found[0]], now.rows[found[1]]
        clear = first.plays > second.plays
        items.append({
            "work_id": work, "title": titles.get(work), "plays": sum(now.rows[t].plays for t in found),
            "listened_ms": sum(now.rows[t].listened_ms for t in found), "recordings": len(found),
            "versions": [_version(ctx, now, names, t, now.facts[t].version_types) for t in found[:5]],
            # (two with as many plays: neither is played most)
            "most_played": str(found[0]) if clear else None,
            "sentence": say("most_played_version", name=titles.get(work) or "this song") if clear else None,
            "drill": drill("listening", ("work", "eq", work)),
        })  # fmt: skip
    return {"total": len(several), "items": items}


def _over_originals(ctx: Context, reader: Reader, now: Listening) -> list[dict[str, Any]]:
    covers = {}
    for work, found in _by_work(now).items():
        best = next((t for t in found if "cover" in now.facts[t].version_types), None)
        if best is not None and now.rows[best].plays >= MIN_WORK_PLAYS:
            covers[work] = best
    if not covers:
        return []
    link = RecordingRelationship
    here: dict[str, list[uuid.UUID]] = defaultdict(list)
    for track_id, work_id in ctx.db.execute(select(link.track_id, link.composition_id).where(
        link.kind == "recording_of", link.status == "confirmed", in_values(link.composition_id, [uuid.UUID(w) for w in covers]))):  # fmt: skip
        here[str(work_id)].append(track_id)
    seen = history.visible_tracks(ctx.db, ctx.history, [t for found in here.values() for t in found])
    facts = reader.catalog.facts(seen)

    def played(track_id: uuid.UUID) -> int:
        return now.rows[track_id].plays if track_id in now.rows else 0

    chosen = []
    for work, cover in covers.items():
        originals = [t for t in here[work] if t in facts and facts[t].version_types and set(facts[t].version_types) <= ORIGINAL_TYPES]  # fmt: skip
        if originals:
            original = max(originals, key=lambda t: (played(t), str(t)))
            if played(cover) > played(original):
                chosen.append((work, cover, original))
    chosen.sort(key=lambda c: (-played(c[1]), c[0]))
    chosen = chosen[:TOP]
    titles = reader.catalog.labels("works", [w for w, _, _ in chosen])
    names = refs.describe(ctx, "track", [str(t) for _, a, b in chosen for t in (a, b)])
    out = []
    for work, cover, original in chosen:
        name = names.get(str(cover))
        out.append({"work_id": work, "title": titles.get(work), "cover": _version(ctx, now, names, cover, facts[cover].version_types),
                    "original": _version(ctx, now, names, original, facts[original].version_types),
                    "sentence": say("cover_over_original", artist=(name.detail if name else None) or "another artist",
                                    cover=played(cover), original=played(original))})  # fmt: skip
    return out


def _missing_drill(tracks: list[str]) -> dict[str, Any] | None:
    """Exactly these (the filter "original isn't in the library" also finds those somebody said no to). Too many to name: that
    filter."""
    if not tracks:
        return None
    if len(tracks) > filters.MAX_LIST:
        return drill("listening", ("original_missing", "eq", True))
    return drill("listening", ("track", "in", tracks))


def _missing(ctx: Context, now: Listening) -> dict[str, Any]:
    """Versions that were played and whose original isn't in the library, with what may be done about it."""
    from sonara.services.external_discovery import missing

    m = MissingOriginalRecord
    played = [t for t, r in now.rows.items() if r.plays]
    found = ctx.db.execute(select(m.track_id, m.status, m.original_title, m.original_artist).where(
        in_values(m.track_id, played), m.status.in_(missing.OPEN))).all() if played else []  # fmt: skip
    ranked = sorted(found, key=lambda r: (-now.rows[r.track_id].plays, str(r.track_id)))
    names = refs.describe(ctx, "track", [str(r.track_id) for r in ranked[:TOP]])
    actions = [a for a in ("wishlist", "find_source", "acquire") if ctx.has(missing.required_permission(a))]
    return {
        "total": len(ranked),
        "items": [{**_version(ctx, now, names, r.track_id, now.facts[r.track_id].version_types if r.track_id in now.facts else ()),
                   "original_title": r.original_title, "original_artist": r.original_artist, "status": r.status}
                  for r in ranked[:TOP]],
        "actions": actions, "drill": _missing_drill([str(r.track_id) for r in ranked]),
    }  # fmt: skip
