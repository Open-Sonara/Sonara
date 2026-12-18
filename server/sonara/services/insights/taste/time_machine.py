"""From a result to Time Machine (§58.33): the soundtracks a period can become, ready to make, with what the period rests on.

Time Machine makes them (``POST /timemachine/mixes/generate`` takes a ``config`` as it is here) and decides what is in them, with
the person's Time Machine settings. Nothing is made by asking what there is.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.insights.query import engine, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.periods import Span
from sonara.services.insights.query.schema import Period
from sonara.services.insights.scope import as_person
from sonara.services.insights.taste.sentences import say
from sonara.services.timemachine import history
from sonara.services.timemachine import periods as timemachine_periods

__all__ = ["experiences", "on", "spec_of"]

EXPERIENCES = {  # what it is → Time Machine's strategy
    "best_tracks": ("tm_best_tracks", "most_played"),
    "top_artists": ("tm_top_artists", "top_artists"),
    "stopped": ("tm_stopped", "forgotten_favorites"),
    "albums": ("tm_albums", "forgotten_albums"),
    "genres": ("tm_genres", "past_genres"),
}


def on(db: Session, user: User) -> str | None:
    """None while the person can use Time Machine, else why not: ``server_off`` or ``off``."""
    from sonara.services.timemachine import config, preferences

    if not config.enabled(db):
        return "server_off"
    return None if preferences.enabled_for(db, user) else "off"


def spec_of(span: Span) -> str:
    """The period as Time Machine's pages and soundtracks write it (``year:2018``, ``range:2023-01-01..2025-12-31``)."""
    grain = span.kind if span.kind in ("day", "month", "year") else None
    if grain is not None and not span.running:
        return f"{grain}:{periods.bucket(grain, span.first)}"  # type: ignore[arg-type]
    return f"range:{span.first.isoformat()}..{span.last.isoformat()}"


def _when(span: Span) -> str:
    """The period within a sentence that stays true: a soundtrack keeps its name, and "this month" is another one soon."""
    if span.kind == "day":
        return f"on {periods.bucket_label('day', span.first.isoformat())}"
    if span.kind in ("month", "quarter", "year"):
        return f"in {periods.bucket_label(span.kind, periods.bucket(span.kind, span.first))}"  # type: ignore[arg-type]
    if span.kind == "season":
        return f"in {span.label}"
    if span.kind == "decade":  # "The 2010s"
        return f"in the {span.first.year}s"
    first, last = (periods.bucket_label("day", day.isoformat()) for day in (span.first, span.last))
    return f"from {first} to {last}"


def experiences(ctx: Context, period: Period) -> dict[str, Any]:
    db, user = ctx.db, ctx.user
    reason = on(db, user)
    with as_person(db, user):
        span = engine.span_for(ctx, None, period)
        # "before 2024" begins with the history (a calendar year or month stays one)
        if (
            span.kind in ("range", "lifetime")
            and ctx.first_day is not None
            and span.first < ctx.first_day <= span.last
        ):
            span = Span(ctx.first_day, span.last, span.end, "range", span.label, span.running)
        spec = spec_of(span)
        out: dict[str, Any] = {"period": span.out(), "spec": spec, "available": reason is None, "reason": reason,
                               "basis": None, "experiences": []}  # fmt: skip
        if reason is not None:
            return out
        from sonara.services.timemachine import coverage

        sc = history.scope(
            db, user, now=ctx.now
        )  # (soundtracks follow Time Machine's own sources and exclusions)
        found = coverage.for_period(db, sc, timemachine_periods.parse(spec, today=sc.today))
        months = history.months(db, sc, span.first, span.last)
    native = sum(s["plays"] for s in found["sources"] if s["key"] == "native")
    plays = found["counts"]["plays"]
    out["basis"] = {
        "state": found["state"], "recorded_plays": native, "imported_plays": plays - native,
        "day_only_plays": found["counts"]["day_precision"], "covered_days": found["covered_days"], "days": found["days"],
        "warnings": found["warnings"],
    }  # fmt: skip
    if not plays:
        return out
    for key, (sentence, strategy) in EXPERIENCES.items():
        out["experiences"].append(_one(key, say(sentence, period=_when(span)), strategy, spec, span.label))
    best = history.busiest(months)
    if best is not None and span.days > 31:
        label = periods.bucket_label("month", periods.bucket("month", best))
        month = f"month:{periods.bucket('month', best)}"
        out["experiences"].append(
            _one("active_month", say("tm_active_month", period=f"in {label}"), "most_played", month, label)
        )
    return out


def _one(key: str, label: str, strategy: str, spec: str, period: str) -> dict[str, Any]:
    return {"key": key, "label": label, "period": period, "spec": spec,
            "config": {"strategy": strategy, "periods": [spec], "name": label[:200]}}  # fmt: skip
