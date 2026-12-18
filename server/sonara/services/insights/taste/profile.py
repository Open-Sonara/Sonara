"""The taste profile (§58.10): what somebody's listening is like, trait by trait. Each has a value, a sentence, what it rests
on and how much of the listening is known; with too little, it says "Not enough data".

It looks at the last year (or the period asked for), and never at days before :func:`reset`: that starts the profile over
and leaves the history alone.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import date
from itertools import pairwise
from statistics import fmean
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.analytics.breakdown import Breakdown
from sonara.services.insights import preferences
from sonara.services.insights.discovery import _pages, firsts
from sonara.services.insights.discovery._pages import Page, drill
from sonara.services.insights.query import periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Coverage
from sonara.services.insights.query.schema import Compare, Period
from sonara.services.insights.registry import MIN_PLAYS, Definition, define
from sonara.services.insights.taste.reading import Listening, Reader, percentile, spread
from sonara.services.insights.taste.sentences import NOT_MEASURED, NOTES, say

__all__ = ["DEFAULT_PERIOD", "LEVELS", "effective", "level_of", "not_measured", "reset", "taste_page"]

DEFAULT_PERIOD = "last_365"
OLD_YEARS = 10
MIN_MONTHS = 3
LEVELS = (("low", 0.0, 0.4), ("medium", 0.4, 0.7), ("high", 0.7, 1.01))  # of energy, 0 to 1
PLAIN_TYPES = frozenset(
    {"none", "original", "unknown"}
)  # recordings that aren't another version of something

define(
    Definition("effective_number", "As varied as … played equally often", "ratio",
               "How many artists (or genres) played equally often would be spread like your plays: the exponential of "
               "the Shannon entropy of their shares. 1 is one artist only; a few favorites and a long tail give a small "
               "number however many there are.", f"At least {MIN_PLAYS} plays of music whose artist or genre is known.",
               group="taste"),
    Definition("genre_consistency", "Same genres from month to month", "percent",
               "The part two months have in common when their plays are spread over the genres, on average over all "
               "neighboring months.", f"{MIN_MONTHS} months with {MIN_PLAYS} plays each.", group="taste"),
    Definition("older_music", "Older music", "percent",
               f"Plays of music that came out more than {OLD_YEARS} years before the end of the period, as a share of "
               "the plays whose release year is known.", group="taste"),
    Definition("typical_tempo", "Usual tempo", "bpm",
               "The middle half of your plays by tempo: a quarter is slower and a quarter is faster.",
               "Estimated from the sound.", group="taste"),
    Definition("energy_level", "Energy", "ratio",
               "How loud, dense and fast a recording sounds, from 0 to 1. Low is under 0.4, high is 0.7 and more.",
               "Estimated from the sound.", group="taste"),
    Definition("version_share", "Covers, remixes and other versions", "percent",
               "Plays of recordings with a version type other than “original”, as a share of the plays of recordings "
               "Sonara looked for versions of. Suggested types count until somebody rejects them.", group="taste"),
)  # fmt: skip


# --- starting over --------------------------------------------------------------------------------------------------------


def reset(db: Session, user: User, since: date | None, today: date) -> date | None:
    """The profile only looks at plays from ``since`` on (default today). None of the history changes."""
    preferences.update(db, user, {"taste_since": (since or today).isoformat()})
    return preferences.get(db, user).taste_since


def undo_reset(db: Session, user: User) -> None:
    preferences.update(db, user, {"taste_since": None})


# --- the page -------------------------------------------------------------------------------------------------------------


def taste_page(ctx: Context, period: Period, compare: Compare | Period | None = None) -> dict[str, Any]:
    since = preferences.get(ctx.db, ctx.user).taste_since
    return _pages.answer(ctx, "taste", period, lambda page: _build(page, since), key=str(since))


def _build(page: Page, since: date | None) -> dict[str, Any]:
    ctx, span = page.ctx, page.span
    first = max(span.first, since) if since is not None else span.first
    reader = Reader(ctx)
    # (nothing, when the profile was started over after this period)
    found = reader.between(first, span.last) if first <= span.last else Listening(first, span.last)
    if not found.enough:
        page.warn("too_little_data")
    if found.hidden:
        page.warn("hidden", count=found.hidden)
    parts = found.parts(("genres", "artists", "version_types", "years"))
    names = {
        d: reader.catalog.labels(d, list(parts[d].values)) for d in ("genres", "artists", "version_types")
    }
    traits = [
        _varied("genre_diversity", "Variety of genres", parts["genres"], names["genres"], "genre"),
        _varied("artist_diversity", "Variety of artists", parts["artists"], names["artists"], "artist"),
        _exploration(ctx, found),
        _consistency(reader, found),
        _older(found, span.last),
        _repeats(found),
        _energy(found),
        _tempo(found),
        _versions(found, parts["version_types"], names["version_types"]),
    ]
    return {
        "since": since.isoformat() if since is not None else None, "from_day": min(first, span.last).isoformat(),
        "plays": found.plays, "recordings": found.recordings, "listened_ms": found.listened_ms,
        "traits": traits, "not_measured": not_measured("popularity", "acousticness"), "note": NOTES["taste"],
    }  # fmt: skip


def not_measured(*keys: str) -> list[dict[str, str]]:
    return [{"key": k, "label": NOT_MEASURED[k][0], "reason": NOT_MEASURED[k][1]} for k in keys]


# --- traits ---------------------------------------------------------------------------------------------------------------


def _trait(
    key: str, label: str, unit: str, definition: str, known: int, total: int, *, of: str = "plays", needed: int = MIN_PLAYS,
    value: Callable[[], tuple[float, str, list[dict[str, Any]]] | None], basis: str = "measured",
    drills: Mapping[str, Any] | None = None, too_little: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """One trait. ``value`` gives ``(number, sentence, evidence)`` and is only asked when enough is known."""
    said = value() if known >= needed else None
    return {
        "key": key, "label": label, "unit": unit, "definition": definition, "basis": basis,
        "value": said[0] if said else None,
        "sentence": said[1] if said else too_little or say("not_enough", n=known, needed=needed),
        "evidence": said[2] if said else [], "enough_data": said is not None,
        "coverage": Coverage(key, known, total, of).out(), "drill": dict(drills) if drills is not None and said else None,
    }  # fmt: skip


def evidence(
    key: str, label: str, value: float | str | None, unit: str, drills: Mapping[str, Any] | None = None, *,
    of: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """One thing a trait rests on. ``key`` ``share``: a part of the plays, of what ``of`` is the id of."""
    return {
        "key": key,
        "id": of,
        "label": label,
        "value": round(value, 1) if isinstance(value, float) else value,
        "unit": unit,
        "drill": drills,
    }


def effective(shares: Mapping[str, float]) -> float | None:
    """How many values spread evenly are as varied as these: the exponential of the entropy of their shares."""
    import math

    whole = sum(shares.values())
    if whole <= 0:
        return None
    return round(math.exp(-sum(n / whole * math.log(n / whole) for n in shares.values() if n > 0)), 1)


def _varied(
    key: str, label: str, part: Breakdown, names: Mapping[str, str | None], dimension: str
) -> dict[str, Any]:
    def value() -> tuple[float, str, list[dict[str, Any]]] | None:
        found = effective(part.amounts())
        if found is None:
            return None
        top = [evidence("share", names.get(k) or "Unknown", 100 * v.plays / part.known_plays, "percent",
                        drill("listening", (dimension, "eq", k)), of=k) for k, v, _ in part.top(3)]  # fmt: skip
        first = str(top[0]["label"])
        said = say(f"{key}_one", name=first) if found < 1.15 else say(key, n=found)
        return found, said, [
            evidence("different", f"Different {dimension}s", len(part.amounts()), "count"), *top
        ]  # fmt: skip

    return _trait(key, label, "ratio", "effective_number", part.known_plays, part.plays, value=value)


def _exploration(ctx: Context, found: Listening) -> dict[str, Any]:
    before = ctx.first_day is not None and ctx.first_day < found.first

    def value() -> tuple[float, str, list[dict[str, Any]]] | None:
        ctx.limit_statements()
        new = firsts.read(ctx.db, ctx.history, found.first, found.last, entities=("track",))
        if not new.recordings:
            return None
        count = sum(1 for f in new.found if f.what == "track")
        share = round(100 * count / new.recordings, 1)
        return share, say("exploration", percent=share), [
            evidence("new_tracks", "New to you", count, "count", {"dataset": "discovery", "filters": None}),
            evidence("recordings", "Different songs", new.recordings, "count"),
        ]  # fmt: skip

    return _trait("exploration", "New music", "percent", "new_to_you", found.plays if before else 0, found.plays,
                  value=value, drills={"dataset": "discovery", "filters": None},
                  too_little=None if before or not found.plays else say("nothing_before"))  # fmt: skip


def _consistency(reader: Reader, found: Listening) -> dict[str, Any]:
    """Months of the period with enough plays, each compared with the one before it."""
    months = []
    if found.enough:
        for bucket in list(periods.buckets("month", found.first, found.last))[-12:]:
            first, last = periods.bucket_span("month", bucket)
            part = reader.between(max(first, found.first), min(last, found.last)).parts(("genres",))["genres"]
            if part.known_plays >= MIN_PLAYS:
                months.append((bucket, spread(part)))
    pairs = [
        (a[0], b[0], sum(min(a[1].get(k, 0.0), n) for k, n in b[1].items())) for a, b in pairwise(months)
    ]

    def value() -> tuple[float, str, list[dict[str, Any]]] | None:
        share = round(fmean(n for _, _, n in pairs), 1)
        low = min(pairs, key=lambda p: p[2])
        label = f"{periods.bucket_label('month', low[0])} to {periods.bucket_label('month', low[1])}"
        return share, say("consistency", percent=share), [
            evidence("months", "Months compared", len(months), "count"),
            evidence("least_alike", f"Least alike: {label}", low[2], "percent"),
        ]  # fmt: skip

    return _trait("consistency", "Same genres over time", "percent", "genre_consistency", len(months), max(len(months), MIN_MONTHS),
                  of="months", needed=MIN_MONTHS, value=value,
                  too_little=say("not_enough_months", needed=MIN_MONTHS, plays=MIN_PLAYS))  # fmt: skip


def _older(found: Listening, last: date) -> dict[str, Any]:
    """What came out more than ten years before the end of the period."""
    years = [(f.year, found.rows[t].plays) for t, f in found.facts.items() if f.year and found.rows[t].plays]
    known = sum(n for _, n in years)

    def value() -> tuple[float, str, list[dict[str, Any]]] | None:
        old = sum(n for y, n in years if y < last.year - OLD_YEARS)
        middle = percentile([(float(y), n) for y, n in years], 0.5)
        share = round(100 * old / known, 1)
        return share, say("older_music", percent=share, years=OLD_YEARS), [
            evidence("middle_year", "Middle release year of your plays", str(int(middle or 0)), "text")
        ]  # fmt: skip

    return _trait("older_music", "Older music", "percent", "older_music", known, found.plays, value=value,
                  drills=drill("listening", ("released", "lt", last.year - OLD_YEARS)))  # fmt: skip


def _repeats(found: Listening) -> dict[str, Any]:
    def value() -> tuple[float, str, list[dict[str, Any]]] | None:
        share = round(100 * (found.plays - found.recordings) / found.plays, 1)
        return share, say("repeats", percent=share), [
            evidence("plays_per_recording", "Plays per song", found.plays / found.recordings, "ratio"),
            evidence("recordings", "Different songs", found.recordings, "count"),
        ]  # fmt: skip

    return _trait(
        "repeats", "Songs played again", "percent", "replay_rate", found.plays, found.plays, value=value
    )


def sounds(found: Listening, feature: str) -> list[tuple[float, int]]:
    """``(value, plays)`` of the recordings whose sound was analyzed."""
    return [(f.sound[feature], found.rows[t].plays) for t, f in found.facts.items()
            if feature in f.sound and found.rows[t].plays]  # fmt: skip


def level_of(energy: float) -> str:
    return next(name for name, low, high in LEVELS if low <= energy < high or name == LEVELS[-1][0])


def _energy(found: Listening) -> dict[str, Any]:
    values = sounds(found, "energy")
    known = sum(n for _, n in values)

    def value() -> tuple[float, str, list[dict[str, Any]]] | None:
        mean = round(sum(v * n for v, n in values) / known, 2)
        shares = {
            name: 100 * sum(n for v, n in values if level_of(v) == name) / known for name, _, _ in LEVELS
        }
        most = max(shares, key=lambda k: shares[k])
        steps = {name: (low, high) for name, low, high in LEVELS}
        return mean, say("energy", percent=round(shares[most], 1), level=most), [
            evidence("share", f"{name.capitalize()} energy", shares[name], "percent",
                     drill("listening", ("exact_energy", "gte", steps[name][0]), ("exact_energy", "lt", steps[name][1]))
                     if name != "high" else drill("listening", ("exact_energy", "gte", steps[name][0])), of=name)
            for name in shares
        ]  # fmt: skip

    return _trait(
        "energy", "Energy", "ratio", "energy_level", known, found.plays, value=value, basis="estimated"
    )


def _tempo(found: Listening) -> dict[str, Any]:
    values = sounds(found, "bpm")
    known = sum(n for _, n in values)

    def value() -> tuple[float, str, list[dict[str, Any]]] | None:
        low, middle, high = (percentile(values, at) for at in (0.25, 0.5, 0.75))
        if low is None or middle is None or high is None:
            return None
        return round(middle), say("tempo", low=round(low), high=round(high)), [
            evidence("low", "A quarter is slower than", round(low), "bpm"),
            evidence("middle", "Middle tempo", round(middle), "bpm"),
            evidence("high", "A quarter is faster than", round(high), "bpm"),
        ]  # fmt: skip

    made = _trait(
        "tempo", "Tempo", "bpm", "typical_tempo", known, found.plays, value=value, basis="estimated"
    )
    if made["enough_data"]:
        low, _, high = (e["value"] for e in made["evidence"])
        made["drill"] = drill("listening", ("exact_bpm", "between", [low, high]))
    return made


def is_version(types: Iterable[str]) -> bool:
    """Whether a recording with these version types is another version of a song (a cover, an edit, a live recording…)."""
    return any(t not in PLAIN_TYPES for t in types)


def _versions(found: Listening, part: Breakdown, names: Mapping[str, str | None]) -> dict[str, Any]:
    def value() -> tuple[float, str, list[dict[str, Any]]] | None:
        other = sum(found.rows[t].plays for t, f in found.facts.items() if is_version(f.version_types))
        share = round(100 * other / part.known_plays, 1)
        top = [
            (names.get(k) or k, 100 * v.plays / part.known_plays, k)
            for k, v, _ in part.top()
            if k not in PLAIN_TYPES
        ]
        if not top:
            return 0.0, say("versions_none"), []
        return share, say("versions", percent=share, name=top[0][0]), [
            evidence("share", name, n, "percent", drill("listening", ("version_type", "eq", k)), of=k) for name, n, k in top[:3]
        ]  # fmt: skip

    return _trait(
        "versions", "Versions of songs", "percent", "version_share", part.known_plays, part.plays, value=value
    )
