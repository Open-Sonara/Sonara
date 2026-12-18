"""The metrics of the dataset ``listening``: what each is made of, and how it is worked out for one group of plays.

``NEEDS`` names the counters (``timemachine/counting.py``) a metric adds up, ``MORE`` what has to be counted for the group itself
because it can't be added up: different recordings, days with a play, ratings. Rates are between 0 and 100.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from sonara.services.insights import registry
from sonara.services.insights.query.datasets import Metric, Value

__all__ = [
    "BOUNDED",
    "EVIDENCE",
    "FEW",
    "LIBRARY",
    "METRICS",
    "MORE",
    "NEEDS",
    "RECENT_DAYS",
    "label",
    "percent",
    "value",
]

FEW = 5  # plays below which a rate doesn't compete with others
RECENT_DAYS = 30

registry.define(
    registry.Definition(
        "average_per_day", "Average per day", "ms",
        "Listening time divided by the days of the period, from your first known play on, silent days included.",
        group="time"),
    registry.Definition("recent_plays", "Plays lately", "count", "Plays in the last 30 days of the period."),
    registry.Definition(
        "average_rating", "Your rating", "rating",
        "The average of the ratings you gave to the recordings you played, each recording once.",
        "Ratings: recordings you didn't rate aren't in it.", group="taste"),
    registry.Definition(
        "different_artists", "Different artists", "count",
        "Artists of the library with at least one play: everybody a play counts for, guests included."),
    registry.Definition(
        "different_albums", "Different albums", "count",
        "Albums of the library with at least one play. Each edition counts on its own."),
    registry.Definition(
        "different_genres", "Different genres", "count", "Top-level genres with at least one play."),
)  # fmt: skip

METRICS = (
    Metric("plays", "Plays"),
    Metric("listened_ms", "Listening time", "ms"),
    Metric("starts", "Starts"),
    Metric("completed", "Completed plays"),
    Metric("partial", "Partly heard"),
    Metric("skips", "Skips"),
    Metric("wall_ms", "Time at the clock", "ms"),
    Metric("equivalent_plays", "Equivalent plays", "ratio"),
    Metric("unique_tracks", "Different tracks", additive=False, zero=True),
    Metric("unique_artists", "Different artists", additive=False, zero=True, definition="different_artists"),
    Metric("unique_albums", "Different albums", additive=False, zero=True, definition="different_albums"),
    Metric("unique_genres", "Different genres", additive=False, zero=True, definition="different_genres"),
    Metric("active_days", "Active days", "days", additive=False, zero=True),
    Metric("average_per_day", "Average per day", "ms", additive=False, zero=True),
    Metric("average_per_active_day", "Average per active day", "ms", additive=False),
    Metric("plays_per_active_day", "Plays per active day", "ratio", additive=False),
    Metric("completion_rate", "Completion rate", "percent", additive=False),
    Metric("skip_rate", "Skip rate", "percent", additive=False),
    Metric("replay_rate", "Replay rate", "percent", additive=False),
    Metric("recent_plays", "Plays lately"),
    Metric("consistency", "Consistency", "percent", additive=False, zero=True),
    Metric("rating", "Your rating", "rating", additive=False, definition="average_rating"),
    Metric("sessions", "Sessions", definition="session"),
)

NEEDS: dict[str, tuple[str, ...]] = {
    "starts": ("events",),
    "completed": ("completed",),
    "partial": ("completed", "known_plays"),
    "skips": ("skipped",),
    "listened_ms": ("unknown_duration",),
    "wall_ms": ("wall_ms", "wall_events"),
    "equivalent_plays": ("equivalent_milli", "covered_events"),
    "completion_rate": ("completed", "known_plays"),
    "skip_rate": ("skipped", "known_outcome"),
}
MORE: dict[str, str] = {
    "unique_tracks": "recordings",
    "replay_rate": "recordings",
    "unique_artists": "artist",
    "unique_albums": "album",
    "unique_genres": "genre",
    "active_days": "days",
    "average_per_active_day": "days",
    "plays_per_active_day": "days",
    "consistency": "weeks",
    "rating": "rating",
    "recent_plays": "recent",
    "sessions": "sessions",
}
LIBRARY = ("artist", "album", "genre")  # what different ones are counted of, by what the library says
EVIDENCE = {  # what a rate rests on
    "completion_rate": "known_plays",
    "skip_rate": "known_outcome",
    "replay_rate": "plays",
    "average_per_active_day": "plays",
    "plays_per_active_day": "plays",
}
BOUNDED = {
    "active_days": "days",
    "consistency": "weeks",
}  # days and weeks with a play are never more than the plays


def label(key: str) -> str:
    return next(m.label for m in METRICS if m.key == key)


def percent(part: float, whole: float) -> float | None:
    return round(min(100 * part / whole, 100.0), 2) if whole else None


def value(key: str, c: Mapping[str, int], more: Mapping[str, Any], there: tuple[int, int]) -> Value:
    """A metric of one group: its counters ``c``, what was counted for it (``more``, by :data:`MORE`), and the days and weeks
    it could have had plays on. None: there is nothing it could rest on."""
    plays = c["plays"]
    if key in ("plays", "completed", "listened_ms"):
        return c[key]
    if key == "starts":
        return c["events"]
    if key == "skips":
        return c["skipped"]
    if key == "partial":
        return max(0, c["known_plays"] - c["completed"])
    if key == "completion_rate":
        return percent(c["completed"], c["known_plays"])
    if key == "skip_rate":
        return percent(c["skipped"], c["known_outcome"])
    if key == "wall_ms":
        return c["wall_ms"] if c["wall_events"] or not c["events"] else None
    if key == "equivalent_plays":
        return round(c["equivalent_milli"] / 1000, 2) if c["covered_events"] or not c["events"] else None
    if key == "average_per_day":
        return round(c["listened_ms"] / there[0]) if there[0] else None
    if key == "consistency":
        return percent(more["weeks"] or 0, there[1])
    if key == "rating":
        return cast("float | None", more["rating"])
    if key == "replay_rate":
        return percent(max(0, plays - (more["recordings"] or 0)), plays)
    if key == "average_per_active_day":
        return round(c["listened_ms"] / more["days"]) if more["days"] else None
    if key == "plays_per_active_day":
        return round(plays / more["days"], 2) if more["days"] else None
    return int(more[MORE[key]] or 0)
