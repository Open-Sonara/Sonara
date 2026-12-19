"""How somebody's taste changes (§58.9): what they play more and less than in the period before, and how it went over time.

**Lasting or recent.** A few weeks with one album aren't a new taste. A change is called lasting only when it also shows in at
least two of the last three months of the period, each with enough plays, and the period has at least :data:`LASTING_DAYS` days;
everything else is recent. Every change carries the months it was judged by.

A change counts from a size on: :data:`SHARE_POINTS` points of a share, twice (or half) the share of an artist, and the steps of
:data:`SOUND`. Smaller ones aren't shown, because they come and go.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from sqlalchemy import select

from sonara.core.sql import in_values
from sonara.models import TrackGenre
from sonara.services import statistics
from sonara.services.analytics.breakdown import Breakdown
from sonara.services.insights import compare as comparisons
from sonara.services.insights.discovery import _pages, firsts
from sonara.services.insights.discovery._pages import Page, change, drill
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.periods import Span
from sonara.services.insights.query.schema import Compare, CompareRequest, Period
from sonara.services.insights.registry import MIN_PLAYS, Definition, define
from sonara.services.insights.taste.reading import Listening, Reader, Step, compared, steps_out
from sonara.services.insights.taste.sentences import NOTES, say
from sonara.services.timemachine import history

__all__ = [
    "DEFAULT_PERIOD",
    "DIMENSIONS",
    "SOUND",
    "evolution_page",
    "features_over",
    "shares",
    "time_machine_eras",
]

DEFAULT_PERIOD = "last_90"
LASTING_DAYS = 60
MIN_ENTITY_PLAYS = 5  # an artist or subgenre played less often isn't an interest
SHARE_POINTS = 3.0
NEW_POINTS = 5.0  # of the share of songs that are new
ARTIST_POINTS = 1.0  # an artist's share must also move by this much
TOP = 8
BACK_PLAYS = 10  # an interest that comes back was one: at least this many plays before
BACK_MONTHS = 6  # whole months without it

# dimension of the catalog → (what it is called, the dimension of the dataset ``listening``)
DIMENSIONS: dict[str, tuple[str, str]] = {
    "genres": ("Genres", "genre"),
    "subgenres": ("Subgenres", "subgenre"),
    "decades": ("Release decades", "decade"),
    "languages": ("Languages", "language"),
    "version_types": ("Versions of songs", "version_type"),
}
# feature → (its name, unit, what counts as a change, words for more and less)
SOUND: dict[str, tuple[str, str, float, str, str]] = {
    "bpm": ("Tempo", "bpm", 5, "faster", "slower"),
    "energy": ("Energy", "ratio", 0.05, "more energetic", "less energetic"),
    "danceability": ("Danceability", "ratio", 0.05, "more danceable", "less danceable"),
    "loudness": ("Loudness", "lufs", 1, "louder", "quieter"),
}
GRAPHED = {"genres": 6, "decades": 8, "languages": 6, "version_types": 6}

define(
    Definition("lasting_change", "Lasting and recent changes", "count",
               "A change is lasting when at least two of the last three months of the period show it too. Everything "
               "else is called recent, because it may be temporary.",
               f"A period of at least {LASTING_DAYS} days; only months with at least {MIN_PLAYS} plays count.", group="taste"),
    Definition("rediscovered_interest", "Rediscovered", "count",
               f"An artist with at least {BACK_PLAYS} plays before, then none for {BACK_MONTHS} months or more, and at least "
               f"{MIN_ENTITY_PLAYS} plays in the period.", group="taste"),
)  # fmt: skip

Direction = Literal["up", "down"]
Judge = Callable[[float, float], Direction | None]


# --- judging changes --------------------------------------------------------------------------------------------------------


def by_points(points: float) -> Judge:
    def judge(now: float, then: float) -> Direction | None:
        moved = round(now - then, 6)
        return "up" if moved >= points else "down" if moved <= -points else None

    return judge


def by_factor(now: float, then: float) -> Direction | None:
    """Twice as much or half as much, and not only by a hair."""
    if now >= 2 * then and now - then >= ARTIST_POINTS:
        return "up"
    return "down" if now <= then / 2 and then - now >= ARTIST_POINTS else None


def shares(part: Breakdown) -> dict[str, float]:
    """Each value's part of the plays whose value is known, in percent. Songs with several count for each."""
    return (
        {k: 100 * v.plays / part.known_plays for k, v in part.values.items() if v.plays}
        if part.known_plays
        else {}
    )


@dataclass
class Months:
    """The last months of the period, for saying whether a change lasts."""

    span: Span
    steps: list[tuple[Step, Listening]]

    @classmethod
    def of(cls, reader: Reader, span: Span) -> Months:
        return cls(span, reader.over("month", reader.last_months(span.first, span.last)))

    def judge(self, value: Callable[[Listening], tuple[float, int] | None], before: float, judge: Judge, direction: Direction
              ) -> dict[str, Any]:  # fmt: skip
        """``value``: what it was in some days and on how many plays that rests (None: not known)."""
        months, holding = [], 0
        for step, found in self.steps:
            said = value(found)
            counts = said is not None and said[1] >= MIN_PLAYS
            holds = counts and said is not None and judge(said[0], before) == direction
            holding += int(holds)
            months.append({"id": step.id, "label": step.label, "value": round(said[0], 2) if counts and said else None,
                           "plays": said[1] if said else 0, "holds": holds})  # fmt: skip
        lasting = self.span.days >= LASTING_DAYS and holding >= 2
        return {"holds": "lasting" if lasting else "recent", "months": months,
                "holds_because": say("lasting", months="two" if holding == 2 else "all")
                if lasting else say("recent", plays=MIN_PLAYS)}  # fmt: skip


# --- the page ---------------------------------------------------------------------------------------------------------------


def evolution_page(ctx: Context, period: Period, compare: Compare | Period | None) -> dict[str, Any]:
    if compare is None and period.preset != "lifetime":
        compare = "previous"  # (there is nothing before all time: only the graphs then)
    return _pages.answer(ctx, "evolution", period, _build, compare=compare)


def _build(page: Page) -> dict[str, Any]:
    ctx, span = page.ctx, page.span
    reader = Reader(ctx)
    now, then = compared(page, reader)
    grain, steps = reader.steps(span, page.earlier.first if page.earlier is not None else None)
    over = reader.over(grain, steps)
    parts = now.parts(DIMENSIONS)
    for dimension in DIMENSIONS:
        page.cover(dimension, parts[dimension].known_plays, now.plays)
    ctx.limit_statements()
    new = _first_days(ctx, (listening for _, listening in over), steps[0].first, span.last) if steps else None
    return {
        "plays": change(now.plays, then.plays if then is not None else None, enough=page.enough and page.enough_before),
        **changes(page, reader, now, then, new),
        "over_time": _over_time(reader, grain, over, new),
        "eras": time_machine_eras(ctx, steps[0].first, span.last) if steps else [],
        "lasting_needs": {"months": 2, "of": 3, "plays": MIN_PLAYS, "days": LASTING_DAYS},
        "note": NOTES["taste"],
    }  # fmt: skip


def _first_days(ctx: Context, played: Iterable[Listening], first: date, last: date) -> dict[str, date]:
    """The recordings whose first play lies between these days, of those played in them."""
    return firsts.days(ctx.db, ctx.history, {key for found in played for key in found.played}, first, last)


def changes(
    page: Page, reader: Reader, now: Listening, then: Listening | None, new: dict[str, date] | None
) -> dict[str, Any]:
    """Everything that is different from the earlier period; empty while one of them has too few plays."""
    if then is None or not (now.enough and then.enough):
        return {"artists": {"emerging": [], "declining": []}, "shifts": {d: [] for d in DIMENSIONS}, "new_subgenres": [],
                "sound": [], "discovery": None, "rediscovered": []}  # fmt: skip
    months = Months.of(reader, page.span)
    parts, before = now.parts(("artists", *DIMENSIONS)), then.parts(("artists", *DIMENSIONS))
    return {
        "artists": _artists(reader, months, parts["artists"], before["artists"]),
        "shifts": {d: _shifts(reader, months, d, parts[d], before[d]) for d in DIMENSIONS},
        "new_subgenres": _new_subgenres(page.ctx, reader, now, parts["subgenres"], before["subgenres"], new),
        "sound": _sound(months, now, then),
        "discovery": _discovery(page, months, now, then, new),
        "rediscovered": _rediscovered(page.ctx, reader, now, parts["artists"], before["artists"]),
    }


@comparisons.section("taste", "Taste", order=50)
def _section(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    """What was played more and less, and what it sounded like."""
    page, reader = Page(ctx, now, then), Reader(ctx)
    a, b = compared(page, reader)
    if b is None or not (a.enough and b.enough):
        return None
    new = _first_days(ctx, (a, b), min(now.first, then.first), max(now.last, then.last))
    found = changes(page, reader, a, b, new)
    return {k: found[k] for k in ("artists", "shifts", "sound", "discovery")}


def _moved(key: str, name: str | None, now: float, then: float, plays: int, direction: Direction, sentence: str,
           judged: dict[str, Any], dimension: str) -> dict[str, Any]:  # fmt: skip
    return {"id": key, "name": name, "now": round(now, 1), "then": round(then, 1), "change": round(now - then, 1), "plays": plays,
            "direction": direction, "sentence": sentence, **judged, "drill": drill("listening", (dimension, "eq", key))}  # fmt: skip


def _share_in(dimension: str, key: str) -> Callable[[Listening], tuple[float, int] | None]:
    def value(found: Listening) -> tuple[float, int] | None:
        part = found.parts((dimension,))[dimension]
        return (shares(part).get(key, 0.0), part.known_plays) if part.known_plays else None

    return value


def _artists(
    reader: Reader, months: Months, now: Breakdown, then: Breakdown
) -> dict[str, list[dict[str, Any]]]:
    current, before = shares(now), shares(then)
    up, down = [], []
    for key in {**current, **before}:
        a, b = current.get(key, 0.0), before.get(key, 0.0)
        played = now.values[key].plays if key in now.values else 0
        moved = by_factor(a, b)
        if moved == "up" and played >= MIN_ENTITY_PLAYS:
            up.append((a - b, key))
        elif moved == "down" and then.values[key].plays >= MIN_ENTITY_PLAYS:
            down.append((b - a, key))
    chosen = {
        "up": sorted(up, key=lambda c: (-c[0], c[1]))[:TOP],
        "down": sorted(down, key=lambda c: (-c[0], c[1]))[:TOP],
    }
    names = reader.catalog.labels("artists", [k for found in chosen.values() for _, k in found])
    out: dict[str, list[dict[str, Any]]] = {"emerging": [], "declining": []}
    for word, found in chosen.items():
        for _, key in found:
            a, b = current.get(key, 0.0), before.get(key, 0.0)
            direction: Direction = "up" if word == "up" else "down"
            kind = "artist_declining" if word == "down" else "artist_emerging" if b else "artist_new"
            sentence = say(kind, name=names.get(key) or "Unknown artist", now=round(a, 1), then=round(b, 1))
            judged = months.judge(_share_in("artists", key), b, by_factor, direction)
            out["emerging" if word == "up" else "declining"].append(
                _moved(key, names.get(key), a, b, now.values[key].plays if key in now.values else 0, direction, sentence,
                       judged, "artist"))  # fmt: skip
    return out


def _shifts(
    reader: Reader, months: Months, dimension: str, now: Breakdown, then: Breakdown
) -> list[dict[str, Any]]:
    """Genres, decades, languages… whose share changed, the biggest change first. Only where enough is known."""
    if now.known_plays < MIN_PLAYS or then.known_plays < MIN_PLAYS:
        return []
    current, before = shares(now), shares(then)
    judge = by_points(SHARE_POINTS)
    moved = [(key, d) for key in {**current, **before}
             if key != "none" and (d := judge(current.get(key, 0.0), before.get(key, 0.0))) is not None]  # fmt: skip
    moved.sort(key=lambda m: (-abs(current.get(m[0], 0.0) - before.get(m[0], 0.0)), m[0]))
    names = reader.catalog.labels(dimension, [k for k, _ in moved[:TOP]])
    out = []
    for key, direction in moved[:TOP]:
        a, b = current.get(key, 0.0), before.get(key, 0.0)
        name = names.get(key) or key
        sentence = say(f"share_{direction}", name=name, now=round(a, 1), then=round(b, 1))
        out.append(_moved(key, name, a, b, now.values[key].plays if key in now.values else 0, direction, sentence,
                          months.judge(_share_in(dimension, key), b, judge, direction), DIMENSIONS[dimension][1]))  # fmt: skip
    return out


def _new_subgenres(ctx: Context, reader: Reader, now: Listening, part: Breakdown, before: Breakdown,
                   new: dict[str, date] | None) -> list[dict[str, Any]]:  # fmt: skip
    """Subgenres with their first known play in the period."""
    maybe = [
        uuid.UUID(k) for k, v in part.values.items() if v.plays >= MIN_ENTITY_PLAYS and k not in before.values
    ]
    if not maybe or new is None:
        return []
    effective = statistics.effective_genres(
        select(TrackGenre.track_id).where(in_values(TrackGenre.genre_id, maybe))
    )
    tracks: dict[uuid.UUID, set[str]] = defaultdict(set)
    for track_id, genre_id in ctx.db.execute(
        select(effective.c.track_id, effective.c.genre_id).where(in_values(effective.c.genre_id, maybe))
    ):
        tracks[genre_id].add(f"t:{track_id}")
    known = history.played_before(
        ctx.db, ctx.history, [k for found in tracks.values() for k in found], now.first
    )
    names = reader.catalog.labels("subgenres", [str(g) for g in maybe])
    days: dict[str, date] = {}
    of = now.values("subgenres")
    for recording, first in new.items():
        for key in of[recording] if recording in now.amounts else ():
            days[key] = min(days.get(key, first), first)
    out: list[dict[str, Any]] = []
    for genre in maybe:
        key = str(genre)
        if tracks[genre] & known or key not in days:
            continue
        plays, day = part.values[key].plays, days[key].isoformat()
        out.append({"id": key, "name": names.get(key), "plays": plays, "first_day": day,
                    "sentence": say("subgenre_new", name=names.get(key) or "A subgenre", plays=plays, day=day),
                    "drill": drill("listening", ("subgenre", "eq", key))})  # fmt: skip
    return sorted(out, key=lambda g: (-g["plays"], g["id"]))[:TOP]


def _mean_of(feature: str) -> Callable[[Listening], tuple[float, int] | None]:
    def value(found: Listening) -> tuple[float, int] | None:
        measured = found.numbers(feature)
        values = [(measured[key], plays) for key, (plays, _) in found.amounts.items() if key in measured]
        known = sum(n for _, n in values)
        return (sum(v * n for v, n in values) / known, known) if known else None

    return value


def _sound(months: Months, now: Listening, then: Listening) -> list[dict[str, Any]]:
    """What the songs sound like on average, both periods; ``direction`` None: about the same."""
    out = []
    for feature, (label, unit, step, more, less) in SOUND.items():
        value = _mean_of(feature)
        a, b = value(now), value(then)
        known = (a is not None and a[1] >= MIN_PLAYS, b is not None and b[1] >= MIN_PLAYS)
        row: dict[str, Any] = {
            "id": feature, "name": label, "unit": unit, "now": round(a[0], 2) if a and known[0] else None,
            "then": round(b[0], 2) if b and known[1] else None, "known_plays": a[1] if a else 0, "plays": now.plays,
            "enough_data": all(known), "direction": None, "sentence": None, "holds": None, "months": [], "holds_because": None,
        }  # fmt: skip
        if a and b and all(known):
            judge = by_points(step)
            direction = judge(a[0], b[0])
            if direction is not None:
                shown = [f"{v[0]:.0f} BPM" if feature == "bpm" else f"{v[0]:.1f} LUFS" if feature == "loudness" else f"{v[0]:.2f}"
                         for v in (a, b)]  # fmt: skip
                row |= {"direction": direction,
                        "sentence": say("sound_up", what=more if direction == "up" else less, now=shown[0], then=shown[1]),
                        **months.judge(value, b[0], judge, direction)}  # fmt: skip
        out.append(row)
    return out


def _new_share(new: dict[str, date], listening: Listening) -> float | None:
    """The part of the different songs played in these days whose first play was in them."""
    if not listening.enough or not listening.recordings:
        return None
    count = sum(1 for day in new.values() if listening.first <= day <= listening.last)
    return round(100 * count / listening.recordings, 1)


def _discovery(
    page: Page, months: Months, now: Listening, then: Listening, new: dict[str, date] | None
) -> dict[str, Any] | None:
    """How much of what is played is new, now and before. Where nothing is known from before the earlier period, every
    song would count as new: no comparison then."""
    first_day = page.ctx.first_day
    if new is None or first_day is None:
        return None
    a, b = _new_share(new, now), _new_share(new, then)
    comparable = first_day < then.first
    row: dict[str, Any] = {"now": a, "then": b if comparable else None, "direction": None, "sentence": None, "holds": None,
                           "months": [], "holds_because": None, "drill": {"dataset": "discovery", "filters": None}}  # fmt: skip
    if a is not None and b is not None and comparable:
        judge = by_points(NEW_POINTS)
        direction = judge(a, b)
        if direction is not None:

            def value(found: Listening) -> tuple[float, int] | None:
                share = _new_share(new, found)
                return (share, found.plays) if share is not None else None

            row |= {"direction": direction, "sentence": say(f"discovery_{direction}", now=a, then=b),
                    **months.judge(value, b, judge, direction)}  # fmt: skip
    return row


def _rediscovered(
    ctx: Context, reader: Reader, now: Listening, part: Breakdown, before: Breakdown
) -> list[dict[str, Any]]:
    """Artists played a lot once, then not for half a year or longer, and now again."""
    maybe = {
        uuid.UUID(k) for k, v in part.values.items() if v.plays >= MIN_ENTITY_PLAYS and k not in before.values
    }
    if not maybe or ctx.first_day is None:
        return []
    ctx.limit_statements()
    pairs = statistics.tracks_of_artists(ctx.db, list(maybe))
    seen = history.visible_tracks(ctx.db, ctx.history, [t for t, _ in pairs])
    of: dict[str, list[str]] = defaultdict(list)
    for track_id, artist_id in pairs:
        if track_id in seen:
            of[f"t:{track_id}"].append(str(artist_id))
    plays: dict[str, int] = defaultdict(int)
    last: dict[str, date] = {}
    until = now.first - timedelta(days=1)
    for row in history.recording_months(ctx.db, ctx.history, ctx.first_day, until, keys=list(of)):
        for artist in of[row.key] if row.plays else ():
            plays[artist] += row.plays
            last[artist] = max(last.get(artist, row.month), row.month)
    back: dict[str, date] = {}
    for key, masks in history.unique_days(ctx.db, ctx.history, now.first, now.last, keys=list(of)).items():
        played = history.days_in([masks])
        for artist in of[key] if played else ():
            back[artist] = min(back.get(artist, played[0]), played[0])
    out: list[dict[str, Any]] = []
    names = reader.catalog.labels("artists", list(plays))
    for artist, count in plays.items():
        if artist not in back:
            continue
        gap = (back[artist].year - last[artist].year) * 12 + back[artist].month - last[artist].month - 1
        if count < BACK_PLAYS or gap < BACK_MONTHS:
            continue
        again = part.values[artist].plays
        out.append({"id": artist, "name": names.get(artist), "plays": again, "plays_before": count, "months_without": gap,
                    "last_month": last[artist].strftime("%Y-%m"), "back_on": back[artist].isoformat(),
                    "sentence": say("rediscovered", name=names.get(artist) or "An artist", plays=again, months=gap),
                    "drill": drill("listening", ("artist", "eq", artist))})  # fmt: skip
    return sorted(out, key=lambda a: (-a["plays"], a["id"]))[:TOP]


# --- over time --------------------------------------------------------------------------------------------------------------


def features_over(over: Sequence[tuple[Step, Listening]], features: Iterable[str]) -> list[dict[str, Any]]:
    """The averages of the sound in each step; None where too little of it was analyzed."""
    out = []
    for feature in features:
        values = []
        for _, listening in over:
            m = listening.mean(feature) if listening.enough else None
            known = m.coverage * (listening.plays - listening.unmatched_plays) if m and m.coverage else 0
            values.append(m.value if m and known >= MIN_PLAYS else None)
        out.append(
            {
                "id": feature,
                "name": SOUND[feature][0] if feature in SOUND else "Dynamic range",
                "values": values,
            }
        )
    return out


def _over_time(
    reader: Reader, grain: str, over: list[tuple[Step, Listening]], new: dict[str, date] | None
) -> dict[str, Any]:
    """The shares of the biggest genres, decades… step by step (None where a step has too few plays), what the music
    sounds like, and how much of it was new."""
    parts = [listening.parts(GRAPHED) for _, listening in over]
    dimensions = []
    for dimension, top in GRAPHED.items():
        whole: dict[str, int] = defaultdict(int)
        for part in parts:
            for key, value in part[dimension].values.items():
                whole[key] += value.plays
        chosen = [k for k in sorted(whole, key=lambda k: (-whole[k], k)) if whole[k] and k != "none"][:top]
        names = reader.catalog.labels(dimension, chosen)
        enough = [p[dimension].known_plays >= MIN_PLAYS for p in parts]
        of = [shares(p[dimension]) for p in parts]
        dimensions.append({"id": dimension, "name": DIMENSIONS[dimension][0], "series": [
            {"id": k, "name": names.get(k) or k,
             "values": [round(s.get(k, 0.0), 1) if ok else None for s, ok in zip(of, enough, strict=True)]} for k in chosen
        ]})  # fmt: skip
    started = reader.ctx.first_day
    return {
        "grain": grain,
        "steps": steps_out(over),
        "dimensions": dimensions,
        "sound": features_over(over, SOUND),
        # (in the first step everything is new)
        "new_share": [_new_share(new, listening) if new is not None and started is not None and started < s.first else None
                      for s, listening in over],
    }  # fmt: skip


def time_machine_eras(ctx: Context, first: date, last: date) -> list[dict[str, Any]]:
    """The person's Time Machine eras in these days, to open there (empty while Time Machine is off)."""
    from sonara.services.timemachine import config, eras, preferences

    if not config.enabled(ctx.db) or not preferences.enabled_for(ctx.db, ctx.user):
        return []
    return [{"id": str(e.id), "spec": f"era:{e.id}", "title": e.title, "from": e.start_day.isoformat(), "to": e.end_day.isoformat()}
            for e in eras.list_eras(ctx.db, ctx.user) if e.start_day <= last and e.end_day >= first]  # fmt: skip
