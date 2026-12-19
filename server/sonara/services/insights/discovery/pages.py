"""The pages Discovery (§58.14) and Recommendations (§58.15)."""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from sqlalchemy import select

from sonara.core.sql import in_values
from sonara.models import PreferenceChange, Track
from sonara.services.analytics.catalog import FullCatalog
from sonara.services.insights import registry
from sonara.services.insights.discovery import _pages, algorithms, firsts, outcomes, recommendations
from sonara.services.insights.discovery._pages import Page, change, drill
from sonara.services.insights.discovery.dataset import SOURCES, recorded_since
from sonara.services.insights.discovery.firsts import AGAIN, First, Firsts
from sonara.services.insights.discovery.outcomes import Outcome
from sonara.services.insights.discovery.recommendations import MIN_SHOWN, Sum, rate
from sonara.services.insights.query import periods, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.periods import Span
from sonara.services.insights.query.schema import Compare, Period

__all__ = ["discovery_page", "recommendations_page"]

NEWEST = 12


# --- discovery ------------------------------------------------------------------------------------------------------------


def discovery_page(ctx: Context, period: Period, compare: Compare | Period | None) -> dict[str, Any]:
    return _pages.answer(ctx, "discovery", period, _discovery, compare=compare)


def _discovery(page: Page) -> dict[str, Any]:
    ctx, span = page.ctx, page.span
    catalog = FullCatalog(ctx.db)
    now = firsts.read(ctx.db, ctx.history, span.first, span.last, catalog=catalog)
    then = None
    if page.earlier is not None:
        ctx.limit_statements()
        then = firsts.read(ctx.db, ctx.history, page.earlier.first, page.earlier.last, catalog=catalog)
        if ctx.first_day is None or page.earlier.first < ctx.first_day:
            page.warn("comparison_before_history")
            if ctx.first_day is None or page.earlier.last < ctx.first_day:
                then = None
    page.enough = now.plays >= registry.MIN_PLAYS
    page.enough_before = then is not None and then.plays >= registry.MIN_PLAYS
    if not page.enough:
        page.warn("too_little_data")
    if then is not None and not (page.enough and page.enough_before):
        page.warn("comparison_too_little_data")
    if now.hidden:
        page.warn("hidden", count=now.hidden)
    tracks = [f for f in now.found if f.what == "track"]
    known = sum(1 for f in tracks if f.source is not None)
    page.cover("source", known, len(tracks), "tracks", recorded_since(ctx) if known < len(tracks) else None)
    page.cover("new_music", sum(1 for f in tracks if f.new_music is not None), len(tracks), "tracks")
    return {
        "totals": _totals(page, now, then),
        "released": _released(tracks),
        "over_time": _over_time(page, now),
        "sources": _sources(tracks),
        "best_sources": _best(tracks),
        "after": _after(ctx, tracks),
        "time_to_first_play": _waits(ctx, span, tracks),
        "newest": _newest(ctx, tracks),
        "newest_artists": _newest_artists(ctx, now),
    }


def _totals(page: Page, now: Firsts, then: Firsts | None) -> dict[str, Any]:
    def count(found: Firsts | None, what: str) -> int | None:
        return None if found is None else sum(1 for f in found.found if f.what == what)

    def share(found: Firsts | None) -> float | None:
        """New recordings among all the different ones that were played."""
        if found is None or found.plays < registry.MIN_PLAYS or not found.recordings:
            return None
        return round(100 * (count(found, "track") or 0) / found.recordings, 1)

    def days(found: Firsts | None) -> int | None:
        return None if found is None else len({f.day for f in found.found if f.what == "track"})

    enough = page.enough and page.enough_before
    return {
        "new_tracks": change(count(now, "track"), count(then, "track"), enough=enough),
        "new_artists": change(count(now, "artist"), count(then, "artist"), enough=enough),
        "new_albums": change(count(now, "album"), count(then, "album"), enough=enough),
        "new_share": change(share(now), share(then), enough=enough, unit="percent"),
        "days_with_new": change(days(now), days(then), enough=enough, unit="days"),
        "plays": now.plays, "recordings": now.recordings,
    }  # fmt: skip


def _released(tracks: list[First]) -> dict[str, Any]:
    """What came out lately and what was only new to this person."""
    new = sum(1 for f in tracks if f.new_music is True)
    older = sum(1 for f in tracks if f.new_music is False)
    return {"new": {"tracks": new, "drill": drill("discovery", ("release", "eq", "new"))},
            "older": {"tracks": older, "drill": drill("discovery", ("release", "eq", "older"))},
            "unknown": len(tracks) - new - older,
            "new_share": round(100 * new / (new + older), 1) if new + older >= registry.MIN_PLAYS else None}  # fmt: skip


def _over_time(page: Page, now: Firsts) -> dict[str, Any]:
    ctx, span = page.ctx, page.span
    grain = _pages.grain_for(span)
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for f in now.found:
        counts[periods.bucket(grain, f.day, ctx.week_starts)][f.what] += 1
    start = max(span.first, ctx.first_day) if ctx.first_day is not None else span.last + timedelta(days=1)
    found = [
        {"id": b, "label": periods.bucket_label(grain, b), "new_tracks": counts[b]["track"],
         "new_artists": counts[b]["artist"], "new_albums": counts[b]["album"],
         "drill": drill("discovery", (grain, "eq", b))}
        for b in periods.buckets(grain, start, span.last, ctx.week_starts)
    ] if start <= span.last else []  # fmt: skip
    return {"grain": grain, "items": found}


def _sources(tracks: list[First]) -> list[dict[str, Any]]:
    groups: dict[str | None, list[First]] = defaultdict(list)
    for f in tracks:
        groups[f.source].append(f)
    said = sum(len(found) for kind, found in groups.items() if kind is not None)
    out = []
    for kind, found in sorted(groups.items(), key=lambda g: (g[0] is None, -len(g[1]), g[0] or "")):
        native = [f for f in found if f.native]
        out.append({
            "id": kind, "label": SOURCES.get(kind, kind) if kind is not None else "Not known", "new_tracks": len(found),
            "share": round(100 * len(found) / said, 1) if kind is not None and said >= registry.MIN_PLAYS else None,
            "played_again": sum(1 for f in native if f.again), "liked": sum(1 for f in native if f.liked),
            "played_again_rate": rate(sum(1 for f in native if f.again), len(native)),
            "enough_data": len(native) >= MIN_SHOWN,
            "drill": drill("discovery", ("source", "eq", kind) if kind is not None else ("source", "empty", None)),
        })  # fmt: skip
    return out


def _best(tracks: list[First]) -> dict[str, Any]:
    """The sources whose music the person came back to most, among those with enough discoveries to say it."""
    ranked = [s for s in _sources(tracks) if s["id"] is not None and s["enough_data"]]
    ranked.sort(key=lambda s: (-s["played_again_rate"], -s["new_tracks"], s["id"]))
    return {"enough_data": bool(ranked), "needs": MIN_SHOWN,
            "items": [{k: s[k] for k in ("id", "label", "new_tracks", "played_again", "played_again_rate")} for s in ranked[:5]]}  # fmt: skip


def _after(ctx: Context, tracks: list[First]) -> dict[str, Any]:
    """What became of what was discovered in Sonara, within 30 days."""
    native = [f for f in tracks if f.native]
    added: set[uuid.UUID] = set()
    c = PreferenceChange
    first_at: dict[uuid.UUID, datetime] = {f.track_id: f.at for f in native if f.track_id is not None}
    if first_at:
        for track_id, at in ctx.db.execute(select(c.entity_id, c.occurred_at).where(
            c.user_id == ctx.user_id, c.kind == "playlist_added", c.entity_type == "track", c.date_known,
            c.occurred_at >= min(first_at.values()), in_values(c.entity_id, list(first_at)))):  # fmt: skip
            if first_at[track_id] <= at <= first_at[track_id] + AGAIN:
                added.add(track_id)
    whole = len(native)

    def part(n: int) -> dict[str, Any]:
        return {"tracks": n, "rate": rate(n, whole)}

    return {"discovered": whole, "within_days": AGAIN.days, "enough_data": whole >= MIN_SHOWN,
            "played_again": part(sum(1 for f in native if f.again)), "liked": part(sum(1 for f in native if f.liked)),
            "added_to_playlists": part(len(added))}  # fmt: skip


def _waits(ctx: Context, span: Span, tracks: list[First]) -> dict[str, Any]:
    """How long new music waited for its first play: since it came into the library, and since it was first
    recommended."""
    here = {f.track_id: f for f in tracks if f.track_id is not None}
    table: Any = Track.__table__
    since_added = []
    if here:
        for track_id, added_at in ctx.db.execute(
            select(table.c.id, table.c.added_at).where(in_values(table.c.id, list(here)))
        ):
            if added_at <= here[track_id].at:  # (imported plays can be older than the file)
                since_added.append((here[track_id].at - added_at).total_seconds() / 86400)
    offered: dict[str, datetime] = {}
    ctx.limit_statements()
    of_new = (
        outcomes.read(ctx.db, ctx.history, span.first, span.last, tracks=set(here))
        if here
        else outcomes.Found()
    )
    for o in of_new.offers:
        if o.track_id is not None and o.first_listens:
            key = f"t:{o.track_id}"
            offered[key] = min(offered.get(key, o.first_at), o.first_at)
    since_offered = [
        max(0.0, (f.at - offered[f.id]).total_seconds() / 86400) for f in tracks if f.id in offered
    ]

    def out(found: list[float]) -> dict[str, Any]:
        enough = len(found) >= registry.MIN_PLAYS
        return {
            "median_days": round(median(found), 1) if enough else None,
            "tracks": len(found),
            "enough_data": enough,
        }

    return {"since_added": out(since_added), "since_recommended": out(since_offered)}


def _newest(ctx: Context, tracks: list[First]) -> list[dict[str, Any]]:
    """The latest discoveries that are still in the library."""
    latest = sorted((f for f in tracks if f.track_id is not None), key=lambda f: (-f.at.timestamp(), f.id))[
        : NEWEST * 2
    ]
    names = refs.describe(ctx, "track", [str(f.track_id) for f in latest])  # (only those the person may see)
    out = []
    for f in latest:
        name = names.get(str(f.track_id))
        if name is not None:
            out.append({"track_id": str(f.track_id), "title": name.label, "artist": name.detail, "image": name.image,
                        "day": f.day.isoformat(), "source": f.source, "new_music": f.new_music,
                        "source_label": SOURCES.get(f.source, f.source) if f.source else None})  # fmt: skip
    return out[:NEWEST]


def _newest_artists(ctx: Context, now: Firsts) -> list[dict[str, Any]]:
    """The artists played for the first time, the latest first, as far as they are in the library."""
    latest = sorted((f for f in now.found if f.what == "artist"), key=lambda f: (-f.at.timestamp(), f.id))[
        : NEWEST * 2
    ]
    names = refs.describe(ctx, "artist", [f.id for f in latest])  # (only those the person may see)
    return [{"id": f.id, "name": name.label, "image": name.image, "day": f.day.isoformat()}
            for f in latest if (name := names.get(f.id)) is not None][:NEWEST]  # fmt: skip


# --- recommendations -------------------------------------------------------------------------------------------------------


def recommendations_page(ctx: Context, period: Period, compare: Compare | Period | None) -> dict[str, Any]:
    chosen = _switches(ctx)  # in the key, so that the answer after changing one isn't the one from before
    key = (recommendations.Recommendations().version(ctx), *chosen.values())
    return _pages.answer(
        ctx, "recommendations", period, lambda page: _recommendations(page, chosen), compare=compare, key=key
    )


def _switches(ctx: Context) -> dict[str, bool]:
    """Whether offers are remembered, for this person and on the server, and whether they steer what comes next."""
    from sonara.services.insights import config, preferences

    mine = preferences.get(ctx.db, ctx.user)
    return {"on": bool(ctx.user.history_enabled and mine.record_outcomes), "server": config.settings(ctx.db).record_offers,
            "learning": mine.learn_from_outcomes}  # fmt: skip


COUNTS = ("offered", "shown", "selected", "not_chosen", "played", "completed", "skipped", "first_listens", "repeated",
          "liked", "hidden", "added", "acquired")  # fmt: skip
RATES = ("chosen_rate", "completed_rate", "liked_rate")


def _recommendations(page: Page, chosen: dict[str, bool]) -> dict[str, Any]:
    from sonara.services.insights import config

    ctx, span = page.ctx, page.span
    found, sums = recommendations.read(ctx, span.first, span.last)
    facts: list[Any] = [*found.offers, *sums]
    before = None
    if page.earlier is not None:
        earlier, old = recommendations.read(ctx, page.earlier.first, page.earlier.last)
        before = _sum([*earlier.offers, *old])
    total = _sum(facts)
    page.enough = total.counts["shown"] >= MIN_SHOWN
    page.enough_before = before is not None and before.counts["shown"] >= MIN_SHOWN
    page.warnings = [w for w in page.warnings if w["code"] != "before_history"]  # it doesn't depend on plays
    since = recommendations.first_day(ctx)
    page.cover("offered", total.counts["offered"], total.counts["offered"], "recommendations",
               since if since is not None and since > span.first else None)  # fmt: skip
    page.cover("shown", total.listed, total.counts["offered"], "recommendations")
    if found.hidden:
        page.warn("hidden", count=found.hidden)
    enough = page.enough and page.enough_before
    return {
        "recording": {**chosen, "since": since.isoformat() if since else None, "kept_days": config.settings(ctx.db).retention.offers},
        "totals": {
            **{k: change(total.value(k), before.value(k) if before else None, enough=enough) for k in COUNTS},
            **{k: change(total.value(k), before.value(k) if before else None, enough=enough, unit="percent") for k in RATES},
        },
        "needs": MIN_SHOWN,
        "within_days": outcomes.WINDOW.days,
        "algorithms": _groups(facts, lambda f: (f.algorithm,), algorithms.label, "algorithm"),
        "places": _groups(facts, lambda f: (f.surface,), lambda k: algorithms.SURFACES.get(k, k), "surface"),
        "providers": _groups(facts, lambda f: tuple(f.providers) or (recommendations.SONARA,),
                             lambda k: recommendations.provider_label(ctx, k), "provider"),
        "unsuccessful": {"tracks": total.value("not_chosen"), "drill": drill("recommendations", ("outcome", "eq", "not_chosen"))},
        "older_are_sums": bool(sums),
    }  # fmt: skip


def _sum(facts: list[Any]) -> Sum:
    total = Sum()
    for fact in facts:
        total.add(fact)
    return total


def _groups(facts: list[Any], keys: Any, label: Any, field: str) -> list[dict[str, Any]]:
    """One row per algorithm, place or service: most recommended first. Rates only where enough was shown."""
    groups: dict[str, list[Any]] = defaultdict(list)
    for fact in facts:
        for key in keys(fact):
            groups[key].append(fact)
    out = []
    for key, found in groups.items():
        total = _sum(found)
        versions = sorted({f.version if isinstance(f, Outcome) else f.algorithm_version for f in found})
        listed = key not in algorithms.NO_LIST if field == "surface" else total.listed > 0
        out.append({
            "id": key, "label": label(key), **{k: total.value(k) for k in (*COUNTS, *RATES)},
            "versions": versions if field == "algorithm" else [],
            "sample": total.counts["shown"] if listed else total.counts["offered"],
            "enough_data": total.counts["shown"] >= MIN_SHOWN, "has_list": listed,
            "drill": drill("recommendations", (field, "eq", key)),
        })  # fmt: skip
    out.sort(key=lambda r: (-r["offered"], r["id"]))
    return out
