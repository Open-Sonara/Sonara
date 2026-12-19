"""The dataset ``recommendations``: what Sonara recommended to the person and what became of it (spec §58.15), by the place,
the algorithm, its version and the service or module it came from. What each word means: ``outcomes``.

Offers older than ``insights.retention.offers`` days are there as sums per day (``retention``): they count in every row, and
the recordings behind them are gone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from operator import attrgetter
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from sonara.models import RecommendationOffer, RecommendationOfferDay
from sonara.models.recommendation_offers import OFFER_OUTCOMES
from sonara.services.insights import registry
from sonara.services.insights.discovery import _memory, algorithms, outcomes
from sonara.services.insights.discovery.outcomes import Found, Outcome
from sonara.services.insights.query import filters, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Field,
    Item,
    Items,
    Label,
    Metric,
    Plan,
    Row,
    Table,
    Value,
    register,
)
from sonara.services.insights.registry import Definition, define
from sonara.services.timemachine import history

__all__ = ["MIN_SHOWN", "OUTCOMES", "SONARA", "Recommendations", "provider_label", "rate", "read"]

MIN_SHOWN = 20  # shown less often, an algorithm's rates say nothing: "Not enough data"
SONARA = "sonara"  # nothing from outside: Sonara's own algorithms over the library

# what one can ask for the recordings of (the field ``outcome``)
OUTCOMES = (("shown", "Was on the screen"), ("selected", "Chosen"), ("not_chosen", "Shown, never chosen"),
            ("played", "Played"), ("completed", "Played to the end"), ("skipped", "Skipped"),
            ("first_listens", "First listen"), ("repeated", "Played again later"), ("liked", "Liked"),
            ("hidden", "Hidden or disliked"), ("added", "Put into a playlist"), ("acquired", "Came into the library"))  # fmt: skip

define(
    Definition("offered", "Recommended", "count",
               "Recordings that were in a list of recommendations Sonara made for you. The same recording counts once a "
               "month for each algorithm.", "Only since Sonara 1.15, while “Remember recommendations” is on.", group="taste"),
    Definition("shown", "Shown", "count",
               "Recommended recordings whose list was on your screen, or that you chose from it.",
               "Not known for radio and autoplay: their songs go straight into the queue.", group="taste"),
    Definition("selected", "Chosen", "count",
               "Recommended recordings you started from that list within 30 days, or put on your wishlist when they "
               "weren't in the library.", "Plays in Sonara's own apps. Imported plays never count.", group="taste"),
    Definition("chosen_rate", "Share chosen", "percent",
               "Chosen recordings as a share of those that were shown.",
               f"At least {MIN_SHOWN} shown, or it says “Not enough data”.", group="taste"),
    Definition("recommendation_skips", "Skipped recommendations", "count",
               "Recommended recordings you started from the list, skipped, and didn't play from it. A skip isn't a "
               "dislike.", group="taste"),
    Definition("not_chosen", "Shown, never chosen", "count",
               "Recordings that were on your screen and that you didn't start from that list within 30 days.",
               group="taste"),
    Definition("acquired", "Came into the library", "count",
               "Music that wasn't in the library when it was recommended and arrived within 30 days.", group="taste"),
)  # fmt: skip


_flags = attrgetter(*outcomes.FLAGS)


@dataclass
class Sum:
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(OFFER_OUTCOMES, 0))
    listed: int = 0  # offered where a list can be on a screen at all
    chosen_shown: int = 0

    def add(self, fact: Outcome | RecommendationOfferDay) -> None:
        if isinstance(fact, Outcome):
            self.counts["offered"] += 1
            self.counts["shown"] += int(bool(fact.shown))
            for name, happened in zip(outcomes.FLAGS, _flags(fact), strict=True):
                if happened:
                    self.counts[name] += 1
            self.listed += int(fact.shown is not None)
            self.chosen_shown += int(bool(fact.shown) and fact.selected)
            return
        for name in OFFER_OUTCOMES:
            self.counts[name] += getattr(fact, name)
        if fact.surface not in algorithms.NO_LIST:
            self.listed += fact.offered
            self.chosen_shown += min(fact.shown, fact.selected)

    def value(self, key: str) -> Value:
        c = self.counts
        if key == "shown":
            return c["shown"] if self.listed or not c["offered"] else None
        if key == "not_chosen":
            return c["shown"] - self.chosen_shown if self.listed or not c["offered"] else None
        if key == "chosen_rate":
            return rate(self.chosen_shown, c["shown"])
        if key == "completed_rate":
            return rate(c["completed"], c["played"])
        if key == "liked_rate":
            return rate(c["liked"], c["played"])
        return c[key]


def rate(part: int, whole: int) -> float | None:
    """A percentage, or None when there is too little to say it."""
    return round(100 * part / whole, 1) if whole >= MIN_SHOWN else None


def read(ctx: Context, first: date, last: date) -> tuple[Found, list[RecommendationOfferDay]]:
    """The offers of these days with what became of them, and the sums of those that are gone."""
    ctx.limit_statements()
    found = outcomes.read(ctx.db, ctx.history, first, last)
    sums = ctx.db.scalars(select(RecommendationOfferDay).where(
        RecommendationOfferDay.user_id == ctx.user_id, RecommendationOfferDay.day.between(first, last)))  # fmt: skip
    return found, list(sums)


def provider_label(ctx: Context, provider: str) -> str:
    """A service's or module's name; its id when it is gone."""
    if provider == SONARA:
        return "Sonara"
    from sonara.providers.catalog import registry as catalog

    found = catalog.get(provider)
    if found is not None:
        return found.name
    return f"Module {provider[4:]}" if provider.startswith("mod_") else provider.replace("_", " ").title()


def values_of(fact: Outcome | RecommendationOfferDay, key: str) -> tuple[Any, ...]:
    if key == "provider":
        return tuple(fact.providers) or (SONARA,)
    if key == "version":
        return (f"{fact.algorithm}:{fact.version if isinstance(fact, Outcome) else fact.algorithm_version}",)
    if key in ("month", "year"):
        return (periods.bucket(key, fact.month if isinstance(fact, Outcome) else fact.day),)  # type: ignore[arg-type]
    if key == "outcome":
        if not isinstance(fact, Outcome):
            return ()
        names = [name for name, _ in OUTCOMES if name != "not_chosen" and getattr(fact, name)]
        return tuple(names + (["not_chosen"] if fact.shown and not fact.selected else []))
    return (getattr(fact, key),)  # surface, algorithm


class Recommendations(Dataset):
    key = "recommendations"
    label = "Recommendations"
    description = "What Sonara recommended to you, and which of it you played, kept or hid."
    has_items = True
    metrics = (
        Metric("offered", "Recommended"),
        Metric("shown", "Shown"),
        Metric("selected", "Chosen"),
        Metric("not_chosen", "Shown, never chosen"),
        Metric("played", "Played", definition="plays"),
        Metric("completed", "Played to the end", definition="completed"),
        Metric("skipped", "Skipped", definition="recommendation_skips"),
        Metric("first_listens", "First listens", definition="discovery"),
        Metric(
            "repeated",
            "Played again later",
            description="Chosen from a recommendation and played again on a later day within 30 days.",
        ),
        Metric("liked", "Liked", description="Liked within 30 days of being recommended."),
        Metric(
            "hidden",
            "Hidden or disliked",
            description="Hidden, or answered with “not interested”, within 30 days. A skip never counts as that.",
        ),
        Metric("added", "Put into playlists", description="Put into one of your playlists within 30 days."),
        Metric("acquired", "Came into the library"),
        Metric("chosen_rate", "Share chosen", "percent", additive=False),
        Metric(
            "completed_rate",
            "Share played to the end",
            "percent",
            additive=False,
            description="Recordings played to the end, as a share of those you played, from 20 on.",
        ),
        Metric(
            "liked_rate",
            "Share liked",
            "percent",
            additive=False,
            description="Liked within 30 days, as a share of the recordings you played, from 20 on.",
        ),
    )
    dimensions = (
        Dimension("surface", "Place", values=tuple(algorithms.SURFACES.items())),
        Dimension("algorithm", "Algorithm",
                  values=tuple((k, a.label) for k, a in algorithms.ALGORITHMS.items())),
        Dimension("version", "Algorithm and version"),
        Dimension("provider", "Where it came from", overlaps=True,
                  description="Sonara itself, a music service or a module. One recording can come from several."),
        Dimension("month", "Month", "time", grain="month"),
        Dimension("year", "Year", "time", grain="year"),
    )  # fmt: skip
    fields = (Field("outcome", "What became of it", values=OUTCOMES, ops=("eq", "ne", "in", "not_in")),)

    def estimate(self, ctx: Context, plan: Plan) -> int:
        lo, hi = outcomes.window_of(plan.span.first, plan.span.last, ctx.tz)
        model = RecommendationOffer
        return 5 * int(ctx.db.scalar(select(func.count()).select_from(model).where(
            model.user_id == ctx.user_id, model.last_at >= lo, model.first_at < hi + outcomes.WINDOW)) or 0)  # fmt: skip

    def version(self, ctx: Context) -> str:
        model, days = RecommendationOffer, RecommendationOfferDay
        count, last, shown = ctx.db.execute(select(
            func.count(), func.max(model.last_at), func.max(model.shown_at)).where(model.user_id == ctx.user_id)).one()  # fmt: skip
        sums = ctx.db.scalar(select(func.count()).select_from(days).where(days.user_id == ctx.user_id))
        return f"{count}:{last}:{shown}:{sums}:{ctx.history.cache_key}"

    def first_day(self, ctx: Context) -> date | None:
        return first_day(ctx)

    def run(self, ctx: Context, plan: Plan) -> Table:
        found, sums = read(ctx, plan.span.first, plan.span.last)
        if sums and "outcome" in filters.used_fields(plan.filters):
            sums = []  # which recordings they were isn't known any more
        facts: list[Outcome | RecommendationOfferDay] = [*found.offers, *sums]
        groups = _memory.grouped(facts, plan, values_of, Sum, Sum.add)
        labels = {
            ("provider", p): Label(provider_label(ctx, p)) for f in facts for p in values_of(f, "provider")
        }
        for fact in facts:
            name = values_of(fact, "version")[0]
            algorithm, _, number = name.partition(":")
            labels[("version", name)] = Label(f"{algorithms.label(algorithm)}, version {number}")
        listed = sum(1 for f in found.offers if f.shown is not None)
        since = first_day(ctx)
        coverage = []
        if listed < len(found.offers):
            coverage.append(Coverage("shown", listed, len(found.offers), "recommendations"))
        if since is not None and since > plan.span.first:
            coverage.append(
                Coverage("offered", len(found.offers), len(found.offers), "recommendations", since)
            )
        return Table([Row(ids, {k: s.value(k) for k in plan.metrics}) for ids, s in groups.items()], labels=labels,
                     coverage=coverage, hidden=found.hidden)  # fmt: skip

    def items(self, ctx: Context, plan: Plan) -> Items:
        found, _ = read(ctx, plan.span.first, plan.span.last)
        rows: dict[str, Outcome] = {}
        times: dict[str, int] = {}
        for fact in _memory.matching(found.offers, plan.filters, values_of):
            if not fact.key.startswith("a:"):
                rows.setdefault(fact.key, fact)
                times[fact.key] = times.get(fact.key, 0) + 1
        order = sorted(rows.values(), key=lambda o: (-o.last_at.timestamp(), o.key))
        page = order[plan.offset :] if plan.limit is None else order[plan.offset : plan.offset + plan.limit]
        here = history.visible_tracks(
            ctx.db, ctx.history, [o.track_id for o in page if o.track_id is not None]
        )
        return Items([Item(o.key, str(o.track_id) if o.track_id in here else None, o.title, o.artist, None,
                           {"offered": times[o.key]}) for o in page], len(order), found.hidden)  # fmt: skip


def first_day(ctx: Context) -> date | None:
    """Since when it is known what was recommended (kept offers and sums)."""
    model, days = RecommendationOffer, RecommendationOfferDay
    first = ctx.db.scalar(select(func.min(model.first_at)).where(model.user_id == ctx.user_id))
    summed = ctx.db.scalar(select(func.min(days.day)).where(days.user_id == ctx.user_id))
    found = [
        d for d in (first.astimezone(ZoneInfo(ctx.tz)).date() if first else None, summed) if d is not None
    ]
    return min(found, default=None)


assert MIN_SHOWN == registry.MIN_PLAYS
register(Recommendations())
