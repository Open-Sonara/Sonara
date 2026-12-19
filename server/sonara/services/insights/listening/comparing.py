"""The listening sections of the comparison of periods (spec 58.20, ``POST /insights/compare``): artists who came and went, tracks,
albums, genres, versions, the sound, sessions and the library.

Both periods are counted with what the library says today. Shares are parts of the plays a section names (``part_of``), and their
change is in points; where a period has fewer than 20 plays there are no percentages. "New" is what was never played before the
first period began, as far as Sonara knows; when the history began in it, that can't be told and is None.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from statistics import fmean
from typing import Any

from sonara.services import statistics
from sonara.services.analytics.catalog import FULL_FEATURES
from sonara.services.insights import compare as comparisons
from sonara.services.insights.listening.asking import Asked, Page, change, figure, key_of
from sonara.services.insights.listening.facets import FACETS
from sonara.services.insights.listening.measures import percent
from sonara.services.insights.listening.overview import discoveries
from sonara.services.insights.listening.plays import name_of, named
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Label
from sonara.services.insights.query.periods import Span
from sonara.services.insights.query.schema import CompareRequest
from sonara.services.insights.registry import MIN_PLAYS, Definition, define
from sonara.services.timemachine import history

__all__ = ["TOP"]

define(
    Definition("share_of_plays", "Part of the plays", "percent",
               "Plays with it divided by all plays the answer names: those whose genre is known, for example. A play with two "
               "genres counts for both, so the parts can add up to more than 100%.", group="taste"),
    Definition("typical_sound", "What it sounded like", "ratio",
               "The average over all plays, so what you played ten times counts ten times.",
               "Estimated from the sound of the files; loudness is measured.", group="taste"),
    Definition("came_and_went", "New, returning and not played", "count",
               "New: never played before the period. Returning: played before, but not in the period it is compared with. Not "
               "played: in that one, and not in this.", "A history that began before the period.", group="taste"),
)  # fmt: skip

TOP = 10
LEAD = 5  # plays of a song a period needs before one of its recordings is said to lead


def _page(ctx: Context, request: CompareRequest) -> Page:
    return Page(ctx, Asked(request.period, request.to))


def _plays(page: Page, span: Span) -> dict[uuid.UUID, int]:
    """Plays of the library's tracks in these days."""
    rows = page.read.recordings(page.plays(library=True, span=span), ("plays", "listened_ms"))
    found = {
        t: row["plays"]
        for key, row in rows.items()
        if row["plays"] and (t := page.read.track(key)) is not None
    }
    seen = page.read.visible(found)
    return {t: n for t, n in found.items() if t in seen}


def _by(page: Page, dimension: str, plays: Mapping[uuid.UUID, int]) -> Counter[str]:
    values = page.read.values(FACETS[dimension], plays)
    out: Counter[str] = Counter()
    for track, n in plays.items():
        for value in values[track]:
            out[value] += n
    return out


# --- music --------------------------------------------------------------------------------------------------------------------------


@comparisons.section("artists", "Artists", order=20)
def _artists(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    """The most played, and who was new, came back, or wasn't played any more."""
    page = _page(ctx, request)
    top = page.ask(page.question(["plays", "listened_ms"], ["artist"], limit=TOP))
    a, b = _by(page, "artist", _plays(page, now)), _by(page, "artist", _plays(page, then))
    if not a and not b:
        return None
    came = [i for i in a if i not in b]
    before = _played_before(page, came, now)
    groups = {
        "new": None if before is None else [i for i in came if i not in before],
        "returning": None if before is None else [i for i in came if i in before],
        "gone": [i for i in b if i not in a],
    }
    shown = {
        name: sorted(ids, key=lambda i: (-a[i], -b[i], i))[:TOP]
        for name, ids in groups.items()
        if ids is not None
    }
    names = page.names("artist", {i for ids in shown.values() for i in ids})
    return {
        "top": top, "stayed": len(a.keys() & b.keys()),
        **{name: None if ids is None else {"total": len(ids), "items": [
            {**(key_of(i, names[i]) or {}), "plays": a[i], "previous_plays": b[i]} for i in shown[name] if i in names]}
           for name, ids in groups.items()},
    }  # fmt: skip


def _played_before(page: Page, artists: list[str], span: Span) -> set[str] | None:
    """Those of these artists with any play before the period (None: the history began in it)."""
    read = page.read
    if read.first_day is None or read.first_day >= span.first:
        return None
    if not artists:
        return set()
    of: dict[str, set[str]] = defaultdict(set)
    for track, who in statistics.tracks_of_artists(read.db, [uuid.UUID(i) for i in artists]):
        of[str(who)].add(f"t:{track}")
    known = history.played_before(
        read.db, read.sc, list({k for tracks in of.values() for k in tracks}), span.first
    )
    return {who for who, tracks in of.items() if tracks & known}


@comparisons.section("tracks", "Tracks", order=25)
def _tracks(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    """The most played, and how many of the different ones were new."""
    page = _page(ctx, request)
    top = page.ask(page.question(["plays", "listened_ms"], ["track"], limit=TOP))
    a, b = discoveries(page, now), discoveries(page, then)
    if not a.played and not b.played:
        return None
    unknown = (
        page.read.first_day is None or then.last < page.read.first_day
    )  # nothing is known from then: not 0
    return {"top": top, "different": change(a.played, None if unknown else b.played, unit="count", enough=page.enough),
            "new": {"value": a.new, "previous": b.new},
            "discovery_rate": change(a.rate, b.rate, unit="percent", enough=page.enough)}  # fmt: skip


@comparisons.section("albums", "Albums", order=30)
def _albums(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    page = _page(ctx, request)
    return _unless_empty({"top": page.ask(page.question(["plays", "listened_ms"], ["album"], limit=TOP))})


def _unless_empty(found: dict[str, Any]) -> dict[str, Any] | None:
    return found if found["top"]["rows"] else None


@comparisons.section("genres", "Genres", order=35)
def _genres(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    """The most played, and which became a larger or smaller part of the listening."""
    page = _page(ctx, request)
    top = page.ask(page.question(["plays", "listened_ms"], ["genre"], limit=TOP))
    return _unless_empty({"top": top, "shifts": _shifts(page, "genre", now, then)})


@comparisons.section("versions", "Recording versions", order=40)
def _versions(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    """Covers, remixes, nightcore and the others as parts of the listening, and songs another recording of which leads now."""
    page = _page(ctx, request)
    top = page.ask(page.question(["plays", "listened_ms"], ["version_type"], limit=TOP))
    return _unless_empty(
        {
            "top": top,
            "shifts": _shifts(page, "version_type", now, then),
            "switched": _switched(page, now, then),
        }
    )


def _shifts(page: Page, dimension: str, now: Span, then: Span) -> dict[str, Any]:
    """The part of the plays each value had, in both periods, the largest change first. ``change`` is in points. Only where
    it's known of enough plays in both: three with a known version would make parts of 33%."""
    parts, wholes = [], []
    for span in (now, then):
        plays = _plays(page, span)
        values = page.read.values(FACETS[dimension], plays)
        wholes.append(sum(n for track, n in plays.items() if values[track]))
        parts.append(_by(page, dimension, plays))
    items = []
    if page.enough and min(wholes) >= MIN_PLAYS:
        for value in parts[0].keys() | parts[1].keys():
            a, b = percent(parts[0][value], wholes[0]), percent(parts[1][value], wholes[1])
            items.append({"id": value, "plays": parts[0][value], "previous_plays": parts[1][value],
                          **change(a, b, unit="percent", enough=True)})  # fmt: skip
    items.sort(key=lambda i: (-abs(i["change"]), -i["value"], i["id"]))
    names = _names(page, dimension, [i["id"] for i in items[:TOP]])
    return {"part_of": {"value": wholes[0], "previous": wholes[1]},
            "items": [{**i, **(key_of(i["id"], names[i["id"]]) or {})} for i in items[:TOP] if i["id"] in names]}  # fmt: skip


def _names(page: Page, dimension: str, ids: Iterable[str]) -> dict[str, Label]:
    facet = FACETS[dimension]
    if facet.dimension.entity is not None:
        return page.names(facet.dimension.entity, ids)
    return {i: Label(name) for i, name in page.read.columns.labels(facet.column, ids).items() if name}


def _switched(page: Page, now: Span, then: Span) -> list[dict[str, Any]]:
    """Songs another recording of which was the one played most before."""
    leading: list[dict[str, tuple[uuid.UUID, int]]] = []
    for span in (now, then):
        of: dict[str, Counter[uuid.UUID]] = defaultdict(Counter)
        plays = _plays(page, span)
        works = page.read.values(FACETS["work"], plays)
        for track, n in plays.items():
            for work in works[track]:
                of[work][track] += n
        found = {}
        for work, tracks in of.items():
            (best, most), *others = tracks.most_common()
            if tracks.total() >= LEAD and not (others and others[0][1] == most):
                found[work] = (best, most)
        leading.append(found)
    a, b = leading
    changed = sorted(
        (w for w in a.keys() & b.keys() if a[w][0] != b[w][0]), key=lambda w: (-a[w][1], -b[w][1], w)
    )[:TOP]
    names = named(page.ctx, {str(of[w][0]) for of in leading for w in changed})
    songs = page.names("work", changed)
    return [
        {"work": key_of(w, songs.get(w)), "now": {**_called(a[w][0], names), "plays": a[w][1]},
         "before": {**_called(b[w][0], names), "plays": b[w][1]}}
        for w in changed
    ]  # fmt: skip


def _called(track: uuid.UUID, names: Mapping[str, Label]) -> dict[str, Any]:
    return name_of(f"t:{track}", track, names, None, None)


_SOUND = {
    "bpm": ("Tempo", "bpm", 1, 1),
    "energy": ("Energy", "score", 100, 1),
    "danceability": ("Danceability", "score", 100, 1),
    "loudness": ("Loudness", "lufs", 1, 1),
    "loudness_range": ("Dynamic range", "ratio", 1, 1),
}


@comparisons.section("sound", "Sound", order=45)
def _sound(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    """The averages of what the plays sounded like (energy and danceability from 0 to 100)."""
    page = _page(ctx, request)
    of = [_plays(page, span) for span in (now, then)]
    means = [_means(page, plays) for plays in of]
    if not any(known for found in means for _, known in found.values()):
        return None
    figures = []
    for feature, (label, unit, scale, places) in _SOUND.items():
        (a, known), (b, _) = (found[feature] for found in means)
        values = change(
            *(None if v is None else round(v * scale, places) for v in (a, b)), unit=unit, enough=False
        )
        total = sum(of[0].values())
        figures.append(figure(
            feature, label, unit, values, definition="typical_sound", basis="measured" if unit == "lufs" else "estimated",
            coverage={"key": feature, "known": known, "total": total, "of": "plays", "since": None} if known < total else None,
        ))  # fmt: skip
    return {"figures": figures}


def _means(page: Page, plays: Mapping[uuid.UUID, int]) -> dict[str, tuple[float | None, int]]:
    """``{feature: (its average over the plays, the plays it is known of)}``."""
    sound = page.read.columns.sound(plays)
    out: dict[str, tuple[float | None, int]] = {}
    for n, feature in enumerate(FULL_FEATURES):
        known = [
            (value, weight)
            for t, weight in plays.items()
            if t in sound and (value := sound[t][n]) is not None
        ]
        weights = [w for _, w in known]
        out[feature] = (fmean((v for v, _ in known), weights) if known else None, sum(weights))
    return out


# --- habits and the library ------------------------------------------------------------------------------------------------------------


@comparisons.section("sessions", "Sessions", order=80)
def _sessions(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    page = Page(ctx, Asked(request.period, request.to, dataset="sessions"))
    metrics = [
        "sessions",
        "average_length_ms",
        "longest_ms",
        "length_ms",
        "plays_per_session",
        "completion_rate",
    ]
    totals = page.ask(page.question(metrics))
    if not totals["totals"]["sessions"]["value"] and not totals["totals"]["sessions"].get("previous"):
        return None
    return {"totals": totals, "by_length": page.ask(page.question(["sessions"], ["length"]))}


@comparisons.section("library", "Library", order=90)
def _library(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    """What the library had at the end of both periods, on the last day of each that was counted, and what was added in them."""
    page = _page(ctx, request)
    found = page.ask(
        page.question(["added", "still_here", "tracks", "albums", "artists", "duration_ms"], dataset="growth"), also=("size",)
    )  # fmt: skip
    return {"growth": found}
