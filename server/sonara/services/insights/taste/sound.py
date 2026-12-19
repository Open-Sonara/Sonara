"""What the music sounds like (§58.17): tempo, key, energy, danceability, loudness and dynamic range, moods and activities of what
was played, how that changed, and the songs with a combination of them ("140 to 180 BPM with high energy").

Everything comes from Sonara's analysis of the files: estimates, with how much of the listening was analyzed. What wasn't is
not known, never zero. Moods say what music sounds like, not how somebody felt.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from typing import Any

from sonara.core.errors import ValidationFailed
from sonara.models import Mood
from sonara.services.analytics.breakdown import Weight
from sonara.services.analytics.buckets import HISTOGRAMS, buckets_between
from sonara.services.insights.discovery import _pages
from sonara.services.insights.discovery._pages import Page, change, drill
from sonara.services.insights.query import refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare, Period
from sonara.services.insights.registry import MIN_PLAYS
from sonara.services.insights.taste.evolution import features_over
from sonara.services.insights.taste.profile import LEVELS, level_of, not_measured, sounds
from sonara.services.insights.taste.reading import Listening, Reader, compared, percentile, steps_out
from sonara.services.insights.taste.sentences import NOTES

__all__ = ["Combination", "sound_page"]

FEATURES: dict[str, tuple[str, str]] = {  # feature → (name, unit)
    "bpm": ("Tempo", "bpm"),
    "energy": ("Energy", "ratio"),
    "danceability": ("Danceability", "ratio"),
    "loudness": ("Loudness", "lufs"),
    "loudness_range": ("Dynamic range", "ratio"),
}
IN_LISTENING = (
    "bpm",
    "energy",
    "danceability",
    "loudness",
)  # those the dataset ``listening`` can be asked for
KEYS = [f"{n}{mode}" for n in range(1, 13) for mode in ("A", "B")]  # Camelot: A minor, B major
ITEMS = 50


@dataclass(frozen=True)
class Combination:
    """Songs with all of these: ranges include both ends. ``energy_level``: low, medium or high (``profile.LEVELS``)."""

    bpm_min: float | None = None
    bpm_max: float | None = None
    energy_min: float | None = None
    energy_max: float | None = None
    energy_level: str | None = None
    danceability_min: float | None = None
    danceability_max: float | None = None
    loudness_min: float | None = None
    loudness_max: float | None = None
    key: str | None = None
    mood: uuid.UUID | None = None

    def __post_init__(self) -> None:
        wrong = {}
        for feature in IN_LISTENING:
            low, high = self.ends(feature)
            if low is not None and high is not None and high < low:
                wrong[f"{feature}_max"] = [f"not below {feature}_min"]
        if self.key is not None and self.key not in KEYS:
            wrong["key"] = ["a key like 8A (minor) or 8B (major), 1 to 12"]
        if wrong:
            raise ValidationFailed(wrong)

    @property
    def empty(self) -> bool:
        return all(v is None for v in asdict(self).values())

    def ends(self, feature: str) -> tuple[float | None, float | None]:
        return getattr(self, f"{feature}_min"), getattr(self, f"{feature}_max")

    def conditions(self) -> list[tuple[str, str, Any]]:
        """As filters of the dataset ``listening``."""
        out: list[tuple[str, str, Any]] = []
        for feature in IN_LISTENING:
            low, high = self.ends(feature)
            if low is not None and high is not None:
                out.append((f"exact_{feature}", "between", [low, high]))
            elif low is not None or high is not None:
                out.append(
                    (
                        f"exact_{feature}",
                        "gte" if low is not None else "lte",
                        low if low is not None else high,
                    )
                )
        if self.energy_level is not None:
            low, high = next((a, b) for name, a, b in LEVELS if name == self.energy_level)
            out.append(("exact_energy", "gte", low))
            if high <= 1:
                out.append(("exact_energy", "lt", high))
        if self.key is not None:
            out.append(("key", "eq", self.key))
        if self.mood is not None:
            out.append(("mood", "eq", str(self.mood)))
        return out

    def matches(self, found: Listening, track_id: uuid.UUID) -> bool | None:
        """Whether a song has all of it. None: something asked for isn't known about it."""
        song = found.rows[track_id].key
        unknown = False
        for feature in IN_LISTENING:
            low, high = self.ends(feature)
            if low is None and high is None and not (feature == "energy" and self.energy_level):
                continue
            value = found.numbers(feature).get(song)
            if value is None:
                unknown = True
            elif (
                (low is not None and value < low)
                or (high is not None and value > high)
                or (feature == "energy" and self.energy_level and level_of(value) != self.energy_level)
            ):
                return False
        if self.key is not None:
            keys = found.values("keys")[song]
            unknown |= not keys
            if keys and self.key not in keys:
                return False
        if self.mood is not None:  # (a song without moods may just not have been looked at)
            moods = found.values("moods")[song]
            unknown |= not moods
            if moods and str(self.mood) not in moods:
                return False
        return None if unknown else True


def sound_page(ctx: Context, period: Period, compare: Compare | Period | None, *, weight: Weight = "plays",
               only: Combination | None = None) -> dict[str, Any]:  # fmt: skip
    """``only``: also the songs with this combination (the rest of the page is about everything played)."""
    wanted = only if only is not None and not only.empty else None
    if wanted is not None and wanted.mood is not None and ctx.db.get(Mood, wanted.mood) is None:
        raise ValidationFailed({"mood": ["there is no such mood"]})
    key = (weight, {k: str(v) for k, v in asdict(wanted).items()} if wanted else None)
    return _pages.answer(
        ctx, "audio", period, lambda page: _build(page, weight, wanted), compare=compare, key=key
    )


def _build(page: Page, weight: Weight, only: Combination | None) -> dict[str, Any]:
    ctx, span = page.ctx, page.span
    page.basis = "estimated"
    reader = Reader(ctx)
    now, then = compared(page, reader)
    grain, steps = reader.steps(span)
    over = reader.over(grain, steps)
    parts = now.parts(("keys", "moods", "activities"))
    for dimension in parts:
        page.cover(dimension, parts[dimension].known_plays, now.plays)
    return {
        "weight": weight,
        "features": [_feature(page, f, now, then, weight) for f in FEATURES],
        "keys": _keys(now, weight),
        "moods": _felt(reader, now, "moods", weight),
        "activities": _felt(reader, now, "activities", weight),
        "over_time": {
            "grain": grain,
            "steps": steps_out(over),
            "features": features_over(over, FEATURES),
        },
        "combination": _combination(ctx, now, only, weight) if only is not None else None,
        "energy_levels": [{"id": name, "from": low, "to": min(high, 1.0)} for name, low, high in LEVELS],
        "not_measured": not_measured("acousticness", "instrumentalness", "embeddings"),
        "note": NOTES["sound"],
    }  # fmt: skip


def _feature(
    page: Page, feature: str, now: Listening, then: Listening | None, weight: Weight
) -> dict[str, Any]:
    name, unit = FEATURES[feature]
    part = now.parts((feature,))[feature]
    page.cover(feature, part.known_plays, now.plays)
    total = part.total(weight)
    enough = part.known_plays >= MIN_PLAYS
    digits = HISTOGRAMS[feature].digits + 1

    def average(found: Listening | None) -> float | None:
        if found is None:
            return None
        values = sounds(found, feature)
        if sum(n for _, n in values) < MIN_PLAYS:
            return None
        value = found.mean(feature, weight).value
        return round(value, digits) if value is not None else None

    values = sounds(now, feature)
    middle = [percentile(values, at) for at in (0.25, 0.5, 0.75)] if enough else [None] * 3
    buckets = []
    for step in buckets_between(feature, part.values):
        found = part.values.get(step.key)
        conditions = [(feature, "eq", step.key)]
        buckets.append({
            "id": step.key, "label": step.label, "low": step.low, "high": step.high, "plays": found.plays if found else 0,
            "listened_ms": found.listened_ms if found else 0,
            "share": round(100 * found.amount(weight) / total, 1) if found and total and enough else 0.0 if enough else None,
            "drill": drill("listening", *conditions) if feature in IN_LISTENING else None,
        })  # fmt: skip
    return {
        "id": feature, "name": name, "unit": unit, "enough_data": enough, "known_plays": part.known_plays, "plays": now.plays,
        "average": change(average(now), average(then), enough=False, unit="score"),
        "quarter": round(middle[0], digits) if middle[0] is not None else None,
        "median": round(middle[1], digits) if middle[1] is not None else None,
        "three_quarters": round(middle[2], digits) if middle[2] is not None else None,
        "buckets": buckets,
    }  # fmt: skip


def _keys(now: Listening, weight: Weight) -> dict[str, Any]:
    """Keys as DJs write them (Camelot), and how much of it is in a minor key."""
    part = now.parts(("keys",))["keys"]
    amounts, total = part.amounts(weight), part.total(weight)
    enough = part.known_plays >= MIN_PLAYS
    minor = sum(n for k, n in amounts.items() if k.endswith("A"))
    return {
        "enough_data": enough, "known_plays": part.known_plays, "plays": now.plays,
        "minor_share": round(100 * minor / total, 1) if enough and total else None,
        "items": [{"id": k, "plays": v.plays, "listened_ms": v.listened_ms, "share": round(100 * share, 1) if enough else None,
                   "drill": drill("listening", ("key", "eq", k))} for k, v, share in part.top(None, weight)],
    }  # fmt: skip


def _felt(reader: Reader, now: Listening, dimension: str, weight: Weight) -> dict[str, Any]:
    part = now.parts((dimension,))[dimension]
    names = reader.catalog.labels(dimension, part.values)
    enough = part.known_plays >= MIN_PLAYS
    field = "mood" if dimension == "moods" else "activity"
    return {
        "enough_data": enough, "known_plays": part.known_plays, "plays": now.plays,
        "items": [{"id": k, "name": names.get(k), "plays": v.plays, "listened_ms": v.listened_ms,
                   "share": round(100 * v.amount(weight) / (part.known_plays if weight == "plays" else part.known_ms), 1)
                   if enough and part.known_ms else None,
                   "drill": drill("listening", (field, "eq", k))} for k, v, _ in part.top(12, weight)],
    }  # fmt: skip


def _combination(ctx: Context, now: Listening, only: Combination, weight: Weight) -> dict[str, Any]:
    """The songs played in the period that have all of what was asked for. ``unknown``: those it can't be said of."""
    played = [t for t, r in now.rows.items() if r.plays]
    said = {t: only.matches(now, t) for t in played}
    matching = now.narrowed(t for t in played if said[t])
    unknown = now.narrowed(t for t in played if said[t] is None)
    ranked = sorted(
        matching.rows.values(),
        key=lambda r: (-(r.plays if weight == "plays" else r.listened_ms), -r.plays, r.key),
    )[:ITEMS]
    names = refs.describe(ctx, "track", [str(r.track_id) for r in ranked])
    items = []
    for row in ranked:
        name = names.get(str(row.track_id))
        if name is None or row.track_id is None:
            continue
        measured = {f: now.numbers(f).get(row.key) for f in IN_LISTENING}
        keys = now.values("keys")[row.key]
        items.append({"track_id": str(row.track_id), "title": name.label, "artist": name.detail, "image": name.image,
                      "plays": row.plays, "listened_ms": row.listened_ms, "bpm": measured["bpm"],
                      "energy": measured["energy"], "danceability": measured["danceability"],
                      "loudness": measured["loudness"], "key": keys[0] if keys else None})  # fmt: skip
    return {
        "asked": {k: str(v) if isinstance(v, uuid.UUID) else v for k, v in asdict(only).items() if v is not None},
        "tracks": len(matching.rows), "plays": matching.plays, "listened_ms": matching.listened_ms,
        "share": round(100 * matching.plays / now.plays, 1) if now.enough else None,
        "unknown": {"tracks": len(unknown.rows) + now.recordings - len(played), "plays": unknown.plays + now.unmatched_plays},
        "items": items, "drill": drill("listening", *only.conditions()),
    }  # fmt: skip
