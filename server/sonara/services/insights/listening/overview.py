"""The overview (spec 58.5): the numbers of a period, each with what it was in the earlier one, what it rests on and the question
that shows what is behind it.

Most are asked of the datasets. Counted here: the most active day, the longest session, discoveries and streaks. Streaks, the
library's part that was played and sessions aren't about every filter; where they can't follow it, they say so and have no
number.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from sonara.services.insights import registry
from sonara.services.insights.listening import asking, sittings
from sonara.services.insights.listening.asking import Asked, Page, change, figure, grain_for, key_of
from sonara.services.insights.listening.clients import client_labels
from sonara.services.insights.listening.facets import FACETS
from sonara.services.insights.listening.measures import percent
from sonara.services.insights.listening.reading import DAY
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Label, Plan
from sonara.services.insights.query.periods import Span, bucket_label
from sonara.services.insights.query.schema import Period
from sonara.services.insights.registry import Definition, define
from sonara.services.timemachine import history, spread

__all__ = ["Discoveries", "discoveries", "overview", "top"]

define(
    Definition("favorite_artist", "Favorite artist", "count",
               "The artist with the most plays in the period. A play counts for everybody who is credited.", group="taste"),
    Definition("favorite_track", "Favorite track", "count", "The track with the most plays in the period.", group="taste"),
    Definition("discovery_rate", "Discovery rate", "percent",
               "Of the different tracks played in the period, the share you had never played before, as far as Sonara knows.",
               "A history that began before the period.", group="taste"),
    Definition("longest_streak", "Longest streak", "days",
               "The most days in a row with at least one play, in all your history.", group="time"),
)  # fmt: skip

NOT_FILTERED = "This is about all your listening, so it doesn't follow the filter."
NO_SESSIONS = "Sessions can be narrowed by day, time, device and where they were played, not by music."
ALL_NEW = "Your history begins in this period, so everything in it would be new."


@dataclass(frozen=True)
class Discoveries:
    """Recordings played in some days, and how many of them for the first time. ``new`` None: nothing is known from before."""

    played: int
    new: int | None

    @property
    def rate(self) -> float | None:
        return percent(self.new, self.played) if self.new is not None else None


def discoveries(page: Page, span: Span) -> Discoveries:
    read = page.read
    n = page.plays(span=span)
    rows = read.recordings(n, ("plays", "listened_ms"))
    played = [key for key, row in rows.items() if row["plays"] > 0]
    if read.first_day is None or span.first <= read.first_day:
        return Discoveries(len(played), None)
    known = history.played_before(read.db, read.sc, played, span.first)
    return Discoveries(len(played), len(played) - len(known))


def top(page: Page, dimension: str, *, span: Span | None = None) -> tuple[dict[str, Any] | None, int | None]:
    """The artist or track with the most plays of the page's days, or of ``span``, and its plays: the first row of the question
    ``[plays] by [dimension]``, from what was read already."""
    read = page.read
    n = page.plays(library=True, span=span)
    rows = {key: row for key, row in read.recordings(n, ("plays", "listened_ms")).items() if row["plays"] > 0}
    plays: dict[str, int] = defaultdict(int)
    heard: dict[str, int] = defaultdict(int)
    facet = FACETS[dimension]
    tracks = {key: track for key in rows if (track := read.track(key)) is not None}
    said = read.values(facet, tracks.values()) if facet.kind == "music" else None
    for key, row in rows.items():
        track = tracks.get(key)
        for ident in (
            (key if track is None else str(track),) if said is None else said[track] if track else ()
        ):
            plays[ident] += row["plays"]
            heard[ident] += row["listened_ms"]
    if not plays:
        return None, None
    most = max((count, heard[ident]) for ident, count in plays.items())
    first = [ident for ident, count in plays.items() if (count, heard[ident]) == most][:200]
    names = page.names(dimension, [i for i in first if i[:2] not in ("x:", "s:")]) | read.titles(
        [i for i in first if i[:2] in ("x:", "s:")]
    )
    best = min((i for i in first if i in names), key=lambda i: (names[i].label.casefold(), i), default=None)
    return (key_of(best, names[best]), most[0]) if best is not None else (None, None)


def overview(ctx: Context, asked: Asked) -> dict[str, Any]:
    return asking.answer(ctx, "overview", asked, _build)


def _build(page: Page) -> Mapping[str, Any]:
    for span in (page.span, page.earlier):
        if span is not None:  # what is asked of whole days after this is added up from them
            page.read.days(page.plays(span=span), read=True)
    figures = [
        *_counted(page),
        *_sessions(page),
        *_days(page),
        *_favorites(page),
        _discovery(page),
        _used(page),
    ]
    order = {key: n for n, key in enumerate(ORDER)}
    return {"figures": sorted(figures, key=lambda f: order[f["key"]]), "steps": grain_for(page.span)}


# The order of the page: listening first, then what was new and what was repeated, then habits
ORDER = (
    "listened_ms", "plays", "starts", "completed", "partial", "skips", "unique_tracks", "unique_artists", "unique_albums",
    "unique_genres", "favorite_artist", "favorite_track", "discovery_rate", "replay_rate", "completion_rate", "skip_rate",
    "average_per_day", "active_days", "most_active_day", "sessions", "average_session", "longest_session", "streak",
    "longest_streak", "utilization",
)  # fmt: skip


def _counted(page: Page) -> list[dict[str, Any]]:
    """What the dataset ``listening`` tells of the whole period."""
    step = grain_for(page.span)
    behind: dict[str, dict[str, Any]] = {
        "listened_ms": page.behind(["listened_ms", "plays"], [step]),
        "plays": page.behind(["plays", "listened_ms"], [step]),
        "starts": page.behind(["starts", "plays"], ["outcome"]),
        "completed": page.behind(["completed", "plays", "completion_rate"], ["track"], limit=20),
        "partial": page.behind(["partial", "plays"], ["track"], limit=20),
        "skips": page.behind(["skips", "starts", "skip_rate"], ["track"], limit=20),
        "unique_tracks": page.behind(["plays", "listened_ms"], ["track"], limit=20),
        "unique_artists": page.behind(["plays", "listened_ms"], ["artist"], limit=20),
        "unique_albums": page.behind(["plays", "listened_ms"], ["album"], limit=20),
        "unique_genres": page.behind(["plays", "listened_ms"], ["genre"], limit=20),
        "replay_rate": page.behind(["plays", "active_days", "listened_ms"], ["track"], limit=20),
        "completion_rate": page.behind(["completion_rate", "plays"], [step]),
        "skip_rate": page.behind(["skip_rate", "skips", "starts"], ["track"], sort=(("skips", "desc"),), limit=20),
        "average_per_day": page.behind(["average_per_day", "plays"], ["weekday"]),
        "active_days": page.behind(["plays", "listened_ms"], ["day"] if page.span.days <= 366 else [step]),
    }  # fmt: skip
    return page.figures(behind)


def _sessions(page: Page) -> list[dict[str, Any]]:
    labels = (("sessions", "Sessions", "count", "session"), ("average_session", "Average session", "ms", "session_length"),
              ("longest_session", "Longest session", "ms", "session_length"))  # fmt: skip
    if not page.about_sessions:
        return [figure(key, label, unit, {"value": None}, definition=term, note=NO_SESSIONS)
                for key, label, unit, term in labels]  # fmt: skip
    found = page.ask(page.question(["sessions", "average_length_ms", "longest_ms"], dataset="sessions"))
    totals = found["totals"]
    known = next((c for c in found["coverage"] if c["known"] < c["total"]), None)
    by_length = page.behind(["sessions", "listened_ms"], ["length"], dataset="sessions")
    longest, day = _longest(page), page.behind(["longest_ms", "sessions"], ["day"], dataset="sessions",
                                               sort=(("longest_ms", "desc"),), limit=10)  # fmt: skip
    values = (totals["sessions"], totals["average_length_ms"], totals["longest_ms"])
    return [
        figure(key, label, unit, value, definition=term, coverage=known,
               about=longest if key == "longest_session" else None, entity="session" if key == "longest_session" else None,
               question=day if key == "longest_session" else by_length)
        for (key, label, unit, term), value in zip(labels, values, strict=True)
    ]  # fmt: skip


def _longest(page: Page) -> dict[str, Any] | None:
    if page.filters is None:
        longest = page.read.session_totals(page.span.first, page.span.last).longest
    else:
        rows, _ = sittings.rows(page.read, Plan((), (), page.span, page.filters))
        longest = max(
            rows, key=lambda r: (r.length_ms, r.listened_ms, -r.started_at.timestamp()), default=None
        )
    if longest is None:
        return None
    client = client_labels(page.read.devices, [longest.client_key]).get(longest.client_key)
    day = Label(bucket_label("day", longest.day.isoformat()), None, client.label if client else None)
    return key_of(str(longest.id), day)


def _days(page: Page) -> list[dict[str, Any]]:
    out = [_most_active(page)]
    read = page.read
    labels = (("streak", "Streak"), ("longest_streak", "Longest streak"))
    if page.filters is not None:
        return out + [figure(key, label, "days", {"value": None}, note=NOT_FILTERED) for key, label in labels]
    if read.first_day is None:
        return out + [figure(key, label, "days", {"value": None}) for key, label in labels]
    runs = read.streaks()
    for (key, label), length, first, last in (
        (labels[0], runs.current, runs.current_start, runs.current_end),
        (labels[1], runs.longest, runs.longest_start, runs.longest_end),
    ):
        question = None
        if first is not None and last is not None and (last - first).days < 366:
            question = page.behind(["plays", "listened_ms"], ["day"], period=Period(from_=first, to=last))
        out.append(
            figure(
                key,
                label,
                "days",
                {"value": length},
                about=_stretch(first, last),
                entity="day",
                question=question,
            )
        )
    return out


def _stretch(first: date | None, last: date | None) -> dict[str, Any] | None:
    if first is None or last is None:
        return None
    end = bucket_label("day", last.isoformat())
    return key_of(
        first.isoformat(), Label(bucket_label("day", first.isoformat()), None, end if last > first else None)
    )


def _most_active(page: Page) -> dict[str, Any]:
    """The day with the most listening time; its plays where no length is known."""
    read = page.read

    def found(span: Span) -> tuple[dict[str, Any] | None, int | None]:
        n = page.plays(span=span)
        rows = read.days(n, read=True)
        if rows is None:
            rows = read.counts(n, [DAY], ("listened_ms", "plays"))
        days = {spread.day_of(day): history.Counts(listened_ms=c["listened_ms"], plays=c["plays"])
                for (day,), c in rows.items()}  # fmt: skip
        best = history.busiest(days)
        if best is None:
            return None, None
        plays = days[best].plays
        detail = f"{plays:,} {'play' if plays == 1 else 'plays'}"
        return key_of(best.isoformat(), Label(bucket_label("day", best.isoformat()), None, detail)), days[
            best
        ].listened_ms

    about, heard = found(page.span)
    before, earlier = found(page.earlier) if page.earlier is not None else (None, None)
    values = (
        change(heard, earlier, unit="ms", enough=page.enough)
        if page.earlier is not None
        else {"value": heard}
    )
    return figure(
        "most_active_day", "Most active day", "ms", values, about=about, before=before, entity="day",
        question=page.behind(["listened_ms", "plays"], ["day"], sort=(("listened_ms", "desc"),), limit=10),
    )  # fmt: skip


def _favorites(page: Page) -> list[dict[str, Any]]:
    out = []
    known = page.knows_recordings(page.span)
    earlier = page.earlier if page.earlier is not None and page.knows_recordings(page.earlier) else None
    for dimension, label in (("artist", "Favorite artist"), ("track", "Favorite track")):
        about, plays = top(page, dimension) if known else (None, None)
        before = top(page, dimension, span=earlier)[0] if earlier is not None else None
        out.append(figure(
            f"favorite_{dimension}", label, "count", {"value": plays}, about=about, before=before, entity=dimension,
            question=page.behind(["plays", "listened_ms"], [dimension], limit=20),
            note=None if known else registry.WARNINGS["summarized"],
        ))  # fmt: skip
    return out


def _discovery(page: Page) -> dict[str, Any]:
    if not page.knows_recordings(page.span):
        return figure(
            "discovery_rate",
            "Discovery rate",
            "percent",
            {"value": None},
            note=registry.WARNINGS["summarized"],
        )
    now = discoveries(page, page.span)
    values: dict[str, Any] = {"value": now.rate}
    if page.earlier is not None:
        then = discoveries(page, page.earlier).rate if page.knows_recordings(page.earlier) else None
        values = change(now.rate, then, unit="percent", enough=page.enough)
    note = ALL_NEW if now.new is None and now.played else None
    if now.new is not None and now.played:
        note = f"{now.new:,} of {now.played:,} different tracks."
    return figure("discovery_rate", "Discovery rate", "percent", values, note=note)


def _used(page: Page) -> dict[str, Any]:
    if page.filters is not None:
        return figure("utilization", "Library utilization", "percent", {"value": None}, definition="utilization",
                      note=NOT_FILTERED)  # fmt: skip
    found = page.ask(page.question(["played_share", "played", "tracks"], dataset="usage", timeless=True))[
        "totals"
    ]
    played, tracks = found["played"]["value"], found["tracks"]["value"]
    return figure(
        "utilization", "Library utilization", "percent", {"value": found["played_share"]["value"]}, definition="utilization",
        note=f"{played or 0:,} of {tracks:,} tracks, over all the time that is known." if tracks else None,
        question=page.behind(["tracks"], ["played_times"], dataset="usage", timeless=True),
    )  # fmt: skip
