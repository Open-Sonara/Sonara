"""How varied the listening is (§58.18): how many artists, genres, albums and songs, how it is spread over them, how often songs
repeat and how much of it is new. Playing a few things a lot isn't worse, and the page says so.

Everything can be weighted by plays or by listening time. The score is off until a person turns it on
(``preferences.diversity_score``).
"""

from __future__ import annotations

import uuid
from typing import Any

from sonara.services.analytics.breakdown import Breakdown, Weight
from sonara.services.insights import preferences
from sonara.services.insights.discovery import _pages, firsts
from sonara.services.insights.discovery._pages import Page, change, drill
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare, Period
from sonara.services.insights.registry import MIN_PLAYS, Definition, define
from sonara.services.insights.taste.profile import effective
from sonara.services.insights.taste.reading import Listening, Reader, compared, steps_out
from sonara.services.insights.taste.sentences import NOTES, say

__all__ = ["chance_of_difference", "diversity_page", "score"]

DIMENSIONS = {"artists": "artist", "genres": "genre", "subgenres": "subgenre", "albums": "album"}
SHRINK = 100  # so many plays weigh as much as the middle of the scale

define(
    Definition("top_share", "Share of the ten most played", "percent",
               "What the ten most played artists (or genres, or songs) make up of everything played.", group="taste"),
    Definition("spread", "How the time is spread over songs", "percent",
               "Your songs in the order of how long you listened to them, and what the first tenth, quarter and half of them "
               "make up of your listening time.", group="taste"),
    Definition("diversity_score", "Diversity score", "score",
               "The chance, in percent, that two of your plays picked at random are of different artists, averaged with the "
               f"chance that they are of different genres. Below a few hundred plays it is moved towards 50: n plays count "
               f"n to {SHRINK} against the middle. A narrow taste isn't worse than a wide one.",
               f"Optional. At least {MIN_PLAYS} plays of music whose artist and genre are known.", group="taste"),
)  # fmt: skip


def chance_of_difference(counts: dict[str, int]) -> float | None:
    """The chance, 0 to 1, that two different plays picked at random have different values (Simpson's index, corrected
    for the size of the sample)."""
    whole = sum(counts.values())
    if whole < 2:
        return None
    return 1 - sum(n * (n - 1) for n in counts.values()) / (whole * (whole - 1))


def score(artists: dict[str, int], genres: dict[str, int], plays: int) -> float | None:
    """0 to 100, drawn towards 50 while there are few plays."""
    a, g = chance_of_difference(artists), chance_of_difference(genres)
    if a is None or g is None or plays < MIN_PLAYS:
        return None
    raw = 100 * (a + g) / 2
    return round(50 + (raw - 50) * plays / (plays + SHRINK), 1)


def diversity_page(
    ctx: Context, period: Period, compare: Compare | Period | None, weight: Weight = "plays"
) -> dict[str, Any]:
    on = preferences.get(ctx.db, ctx.user).diversity_score
    return _pages.answer(
        ctx, "diversity", period, lambda page: _build(page, weight, on), compare=compare, key=(weight, on)
    )


def _build(page: Page, weight: Weight, with_score: bool) -> dict[str, Any]:
    ctx, span = page.ctx, page.span
    reader = Reader(ctx)
    now, then = compared(page, reader)
    grain, steps = reader.steps(span)
    over = reader.over(grain, steps)
    parts = now.parts(DIMENSIONS)
    before = then.parts(DIMENSIONS) if then is not None else None
    for dimension in DIMENSIONS:
        page.cover(dimension, parts[dimension].known_plays, now.plays)
    both = page.enough and page.enough_before

    def unique(found: Listening | None, dimension: str) -> int | None:
        return (
            None
            if found is None
            else sum(1 for v in found.parts((dimension,))[dimension].values.values() if v.plays)
        )

    def counted(value: int | None, earlier: int | None) -> dict[str, Any]:
        return change(value, earlier, enough=both)

    return {
        "weight": weight,
        "unique": {
            "tracks": counted(now.recordings, then.recordings if then else None),
            **{d: counted(unique(now, d), unique(then, d)) for d in DIMENSIONS},
        },
        "dimensions": [_dimension(reader, d, parts[d], before[d] if before else None, weight, both) for d in ("artists", "genres")],
        "listening_time": _curve(now),
        "repetition": _repetition(now, then, both),
        "new_music": _new(page, now),
        "score": _score(now, then, over) if with_score else None,
        "over_time": {
            "grain": grain,
            "steps": steps_out(over),
            **{f"effective_{d}": [_effective(listening.parts((d,))[d], weight) for _, listening in over]
               for d in ("artists", "genres")},
        },
        "note": NOTES["diversity"],
    }  # fmt: skip


def _effective(part: Breakdown, weight: Weight) -> float | None:
    return effective(part.amounts(weight)) if part.known_plays >= MIN_PLAYS else None


def _top_share(part: Breakdown, weight: Weight, top: int = 10) -> float | None:
    if part.known_plays < MIN_PLAYS:
        return None
    return round(100 * sum(share for _, _, share in part.top(top, weight)), 1)


def _dimension(reader: Reader, dimension: str, now: Breakdown, then: Breakdown | None, weight: Weight, enough: bool
               ) -> dict[str, Any]:  # fmt: skip
    found = _effective(now, weight)
    names = reader.catalog.labels(dimension, [k for k, _, _ in now.top(10, weight)])
    return {
        "id": dimension, "enough_data": found is not None,
        "effective": change(found, _effective(then, weight) if then is not None else None, enough=enough, unit="score"),
        "sentence": say(f"effective_{dimension}", n=found) if found is not None else None,
        "top_share": change(_top_share(now, weight), _top_share(then, weight) if then is not None else None, enough=enough,
                            unit="percent"),
        "top": [{"id": k, "name": names.get(k), "share": round(100 * share, 1), "plays": v.plays, "listened_ms": v.listened_ms,
                 "drill": drill("listening", (DIMENSIONS[dimension], "eq", k))} for k, v, share in now.top(10, weight)]
        if found is not None else [],
    }  # fmt: skip


def _curve(found: Listening) -> dict[str, Any]:
    """What the most heard songs make up of the listening time."""
    times = sorted((r.listened_ms for r in found.rows.values() if r.listened_ms), reverse=True)
    whole = sum(times)
    enough = found.enough and len(times) >= MIN_PLAYS and whole > 0

    def part(at: float) -> dict[str, Any]:
        count = max(1, round(len(times) * at))
        return {"songs": round(100 * at), "count": count if enough else None,
                "share": round(100 * sum(times[:count]) / whole, 1) if enough else None}  # fmt: skip

    return {"enough_data": enough, "songs": len(times), "parts": [part(at) for at in (0.1, 0.25, 0.5)]}


def _repetition(now: Listening, then: Listening | None, enough: bool) -> dict[str, Any]:
    def rate(found: Listening | None) -> float | None:
        return (
            None
            if found is None or not found.enough
            else round(100 * (found.plays - found.recordings) / found.plays, 1)
        )

    def each(found: Listening | None) -> float | None:
        return None if found is None or not found.enough else round(found.plays / found.recordings, 1)

    once = sum(1 for r in now.rows.values() if r.plays == 1)
    return {"replay_rate": change(rate(now), rate(then), enough=enough, unit="percent"),
            "plays_per_track": change(each(now), each(then), enough=enough, unit="score"),
            "played_once": {"tracks": once, "share": round(100 * once / now.recordings, 1) if now.enough else None}}  # fmt: skip


def _new(page: Page, now: Listening) -> dict[str, Any]:
    """How often something new was found, and how much of the listening went to songs and artists that were new."""
    ctx = page.ctx
    ctx.limit_statements()
    tracks = firsts.days(ctx.db, ctx.history, now.played, now.first, now.last)
    credited = now.values("artists")
    artists = {a for key in tracks if key in now.amounts for a in credited[key]}
    artists -= {
        str(a) for a in firsts.artists_before(ctx.db, ctx.history, [uuid.UUID(a) for a in artists], now.first)
    }
    comparable = now.enough and ctx.first_day is not None and ctx.first_day < now.first
    plays_new = sum(now.amounts[key][0] for key in tracks if key in now.amounts)
    of_artists = sum(
        plays for key, (plays, _) in now.amounts.items() if not artists.isdisjoint(credited[key])
    )
    library = now.plays - now.unmatched_plays
    return {
        "enough_data": comparable, "new_tracks": len(tracks), "new_artists": len(artists),
        "days_with_new": len(set(tracks.values())),
        "share_of_songs": round(100 * len(tracks) / now.recordings, 1) if comparable else None,
        "share_of_plays": round(100 * plays_new / library, 1) if comparable and library else None,
        "new_artists_share": round(100 * of_artists / library, 1) if comparable and library else None,
        "drill": {"dataset": "discovery", "filters": None},
    }  # fmt: skip


def _score(now: Listening, then: Listening | None, over: list[tuple[Any, Listening]]) -> dict[str, Any]:
    def of(found: Listening | None) -> float | None:
        if found is None:
            return None
        parts = found.parts(("artists", "genres"))
        return score(
            parts["artists"].amounts(), parts["genres"].amounts(), min(parts[d].known_plays for d in parts)
        )

    parts = now.parts(("artists", "genres"))
    value = of(now)
    chances = [chance_of_difference(parts[d].amounts()) for d in ("artists", "genres")]
    sentence = None
    if value is not None and chances[0] is not None and chances[1] is not None:
        sentence = say(
            "diversity_score", artists=round(100 * chances[0], 1), genres=round(100 * chances[1], 1)
        )
    return {"value": change(value, of(then), enough=False, unit="score"), "enough_data": value is not None, "sentence": sentence,
            "note": NOTES["score"].format(needed=MIN_PLAYS), "over_time": [of(listening) for _, listening in over]}  # fmt: skip
