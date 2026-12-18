"""The dataset ``discovery``: first known plays of recordings, artists and albums, by what they were started from, when they
happened and what followed (spec §58.14). What "first" and "new music" mean: ``firsts``.

What followed (played again, liked) is counted for first plays in Sonara only: an imported play doesn't say what became of
it here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from sonara.models import ListeningEvent, ListeningHour, TimeMachineMonth
from sonara.services.analytics.catalog import FullCatalog
from sonara.services.insights.discovery import _memory, algorithms, firsts
from sonara.services.insights.discovery.firsts import First
from sonara.services.insights.discovery.recommendations import rate
from sonara.services.insights.query import filters, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Item,
    Items,
    Metric,
    Plan,
    Row,
    Table,
    Value,
    register,
)
from sonara.services.insights.query.history_days import WEEKDAYS
from sonara.services.insights.registry import Definition, define
from sonara.services.timemachine import history

__all__ = ["SOURCES", "Discovery", "recorded_since"]

SOURCES: dict[str, str] = {
    "mix": "Mixes",
    "radio": "Radio",
    "autoplay": "Autoplay",
    "discover": "Discover",
    "related": "Related artists",
    "artist_page": "Artist pages",
    "search": "Search",
    "blend": "Blends",
    "watch": "Watch",
    "time_machine": "Time Machine",
    "flow": "Sonara Flow",
    "module": "Modules",
    "shared_playlist": "Shared playlists",
    "playlist": "Your playlists",
    "import": "Imported playlists",
    "library": "Your library",
    "history": "Your history",
    "insights": "Insights",
    "other": "Somewhere else",
}
GRAINS = ("day", "week", "month", "quarter", "year")

define(
    Definition("new_to_you", "New to you", "count",
               "Recordings whose first known play was in the period, whenever they were released.", group="taste"),
    Definition("played_again", "Played again", "count",
               "Recordings you discovered in Sonara and played on another day within 30 days.",
               "First plays in Sonara; imported ones don't count.", group="taste"),
    Definition("played_again_rate", "Share played again", "percent",
               "Recordings played again on another day within 30 days, as a share of those you discovered in Sonara.",
               "At least 20 discoveries in Sonara, or it says “Not enough data”.", group="taste"),
    Definition("source", "Where a song was started", "count",
               "The place in Sonara a play was started from.",
               "Plays in Sonara's apps since version 1.15. Imported and older plays don't say.", group="taste"),
)  # fmt: skip


@dataclass
class Sum:
    counts: dict[str, int] = field(default_factory=lambda: {"track": 0, "artist": 0, "album": 0})
    new_music: int = 0
    dated: int = 0
    native: int = 0
    again: int = 0
    liked: int = 0

    def add(self, fact: First) -> None:
        self.counts[fact.what] += 1
        if fact.what != "track":
            return
        self.new_music += int(fact.new_music is True)
        self.dated += int(fact.new_music is not None)
        if fact.native:
            self.native += 1
            self.again += int(fact.again)
            self.liked += int(fact.liked)

    def value(self, key: str) -> Value:
        if key in ("new_tracks", "new_artists", "new_albums"):
            return self.counts[key[4:-1]]
        if key == "new_music":
            return self.new_music if self.dated or not self.counts["track"] else None
        if key == "played_again_rate":
            return rate(self.again, self.native)
        if key == "liked_rate":
            return rate(self.liked, self.native)
        return {"played_again": self.again, "liked": self.liked, "in_sonara": self.native}[key]


class Discovery(Dataset):
    key = "discovery"
    label = "Discovery"
    description = "Music you played for the first time, where you found it, and whether you came back to it."
    listening = True
    has_items = True
    metrics = (
        Metric("new_tracks", "New tracks", definition="new_to_you"),
        Metric("new_artists", "New artists", definition="discovery"),
        Metric("new_albums", "New albums", definition="discovery"),
        Metric("new_music", "Newly released", definition="new_music"),
        Metric(
            "in_sonara",
            "Discovered in Sonara",
            description="Recordings whose first known play was in Sonara, not imported.",
        ),
        Metric("played_again", "Played again"),
        Metric("liked", "Liked", description="Recordings you discovered in Sonara and liked within 30 days."),
        Metric("played_again_rate", "Share played again", "percent", additive=False),
        Metric(
            "liked_rate",
            "Share liked",
            "percent",
            additive=False,
            description="Recordings liked within 30 days, as a share of those you discovered in Sonara.",
        ),
    )
    dimensions = (
        Dimension("source", "Where it was started", values=tuple(SOURCES.items())),
        Dimension("algorithm", "Recommended by",
                  values=tuple((k, a.label) for k, a in algorithms.ALGORITHMS.items())),
        Dimension("genre", "Genre", "entity", entity="genre", overlaps=True, subject="music"),
        Dimension("artist", "Artist", "entity", entity="artist", overlaps=True, subject="music",
                  description="A duet counts for both. New artists is 1 for an artist you hadn't played before."),
        Dimension("weekday", "Weekday", "cyclic", values=WEEKDAYS),
        Dimension("release", "Release", values=(("new", "Newly released"), ("older", "Older music"))),
        Dimension("origin", "Where it was played", values=(("sonara", "Played in Sonara"), ("imported", "Imported"))),
        *(Dimension(g, g.capitalize(), "time", grain=g) for g in GRAINS),  # type: ignore[arg-type]
    )  # fmt: skip

    def estimate(self, ctx: Context, plan: Plan) -> int:
        m = TimeMachineMonth
        return int(ctx.db.scalar(select(func.count()).select_from(m).where(
            m.user_id == ctx.user_id, m.month <= plan.span.last)) or 0)  # fmt: skip

    def _read(
        self, ctx: Context, plan: Plan, entities: tuple[str, ...]
    ) -> tuple[firsts.Firsts, dict[Any, Any]]:
        used = {*plan.dimensions, *filters.used_fields(plan.filters)}
        catalog = FullCatalog(ctx.db)
        dated = "release" in used or "new_music" in plan.metrics
        found = firsts.read(ctx.db, ctx.history, plan.span.first, plan.span.last, entities=entities,
                            catalog=catalog if dated else None)  # fmt: skip
        wanted = [f.track_id for f in found.found if f.track_id] if used & {"genre", "artist"} else []
        facts = catalog.facts(wanted) if wanted else {}
        return found, facts

    def run(self, ctx: Context, plan: Plan) -> Table:
        wanted = {"new_artists": "artist", "new_albums": "album"}
        found, facts = self._read(ctx, plan, ("track", *(e for m, e in wanted.items() if m in plan.metrics)))
        groups = _memory.grouped(found.found, plan, _values(ctx, facts), Sum, Sum.add)
        tracks = [f for f in found.found if f.what == "track"]
        coverage = []
        used = {*plan.dimensions, *filters.used_fields(plan.filters)}
        if tracks and used & {"source", "algorithm"}:
            known = sum(1 for f in tracks if f.source is not None)
            if known < len(tracks):
                coverage.append(Coverage("source", known, len(tracks), "tracks", recorded_since(ctx)))
        if tracks and ("new_music" in plan.metrics or "release" in used):
            dated = sum(1 for f in tracks if f.new_music is not None)
            if dated < len(tracks):
                coverage.append(Coverage("new_music", dated, len(tracks), "tracks"))
        return Table([Row(ids, {k: s.value(k) for k in plan.metrics}) for ids, s in groups.items()], coverage=coverage,
                     hidden=found.hidden)  # fmt: skip

    def items(self, ctx: Context, plan: Plan) -> Items:
        found, facts = self._read(ctx, plan, ("track",))
        rows = _memory.matching(found.found, plan.filters, _values(ctx, facts))
        rows.sort(key=lambda f: (-f.at.timestamp(), f.id))
        page = rows[plan.offset :] if plan.limit is None else rows[plan.offset : plan.offset + plan.limit]
        firsts.name(ctx.db, ctx.history, page, plan.span.first, plan.span.last)
        return Items([Item(f.id, str(f.track_id) if f.track_id else None, f.title, f.artist, f.album) for f in page],
                     len(rows), found.hidden)  # fmt: skip


def _values(ctx: Context, facts: dict[Any, Any]) -> Any:
    def values(fact: First, key: str) -> tuple[Any, ...]:
        if key == "source":
            return (fact.source,) if fact.source else ()
        if key == "algorithm":
            found = algorithms.algorithm_of(fact.source, fact.source_ref)
            return (found,) if found else ()
        if key == "genre":
            known = facts.get(fact.track_id)
            return known.genres if known is not None else ()
        if key == "artist":
            if fact.what == "artist":  # (the one that is new, not whom its first song also has)
                return (fact.id,)
            known = facts.get(fact.track_id)
            return known.artists if known is not None else ()
        if key == "weekday":
            return (str(fact.day.isoweekday()),)
        if key == "release":
            return () if fact.new_music is None else ("new" if fact.new_music else "older",)
        if key == "origin":
            return ("sonara" if fact.native else "imported",)
        return (periods.bucket(key, fact.day, ctx.week_starts),)  # type: ignore[arg-type]

    return values


def recorded_since(ctx: Context) -> date | None:
    """The first day with a play that says what it was started from (None: there is none yet)."""
    h, sc = ListeningHour, ctx.history
    found = ctx.db.scalar(select(func.min(h.day)).where(h.user_id == ctx.user_id, h.source_kind != ""))
    if found is not None or ctx.known is None:
        return found
    # nothing in the finished months: in those not counted yet
    since = history.event_bounds(max(sc.complete_through or ctx.known[0], ctx.known[0]), ctx.today)[0]
    play = ListeningEvent
    first = ctx.db.scalar(select(func.min(play.started_at)).where(
        play.user_id == ctx.user_id, play.started_at >= since, play.source_kind.is_not(None)))  # fmt: skip
    return first.astimezone(ZoneInfo(ctx.tz)).date() if first is not None else None


register(Discovery())
