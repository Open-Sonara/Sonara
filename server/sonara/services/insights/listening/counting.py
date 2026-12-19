"""Counting one question about listening: the rows, totals and coverage of a :class:`~sonara.services.insights.query.datasets.Plan`.

Two ways (:attr:`Count.in_memory`):

* **About music only** ("my artists", "genres of this year"): the plays are added up by recording once, and grouped here by
  what the library says about each. One read then answers every such question about the same plays.
* **With anything else** ("artists by month", "genres by hour"): the database groups, by values looked up for each recording
  (``timemachine/spread.py``).

Either way ``spread`` reads counted months where they have what is asked, and the plays themselves otherwise. The answers are
the same: ``tests/integration/test_insights_listening_dataset.py`` holds both against a count in plain Python.

A long ranking is put in order without names, and what is expensive (days with a play, different artists) is counted for the
rows of the page alone, unless it is what they are ranked by.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property
from itertools import product
from statistics import fmean
from typing import Any, cast

from sqlalchemy import select

from sonara.core.sql import in_values
from sonara.models import Track, UserRating
from sonara.services.insights.listening import reading as readings
from sonara.services.insights.listening import sittings
from sonara.services.insights.listening.facets import FACETS, Facet
from sonara.services.insights.listening.measures import (
    BOUNDED,
    EVIDENCE,
    FEW,
    LIBRARY,
    METRICS,
    MORE,
    NEEDS,
    RECENT_DAYS,
    value,
)
from sonara.services.insights.listening.reading import DAILY, Narrowed, Reading
from sonara.services.insights.query import filters, periods, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Coverage, Gap, Label, Plan, Row, Table, Value
from sonara.services.timemachine import keys, spread
from sonara.services.timemachine.spread import Axis

__all__ = ["Count", "Group"]

TIES = 2_000  # rows with the same numbers that are put in order by name; more of them by their id
Ids = tuple[str | None, ...]
Counts = dict[str, int]
Only = Mapping[int, Collection[str]]  # the ids a dimension is limited to, by its place


@dataclass
class Group:
    counts: Counts
    members: list[str] = field(default_factory=list)  # the recordings in it, where they are known


Groups = dict[Ids, Group]


def _add(into: Counts, counts: Counts) -> None:
    for name in into:
        into[name] += counts[name]


class Count:
    """One thing to count for one person."""

    def __init__(self, ctx: Context, plan: Plan) -> None:
        self.ctx, self.plan = ctx, plan
        self.read: Reading = readings.of(ctx)
        self.facets = [FACETS[key] for key in plan.dimensions]
        self.only: Only = {
            plan.dimension(key): frozenset(ids) for key, ids in plan.only.items() if key in plan.dimensions
        }
        about_music = any(f.kind in ("music", "recording") for f in self.facets)
        wanted = [{"field": key, "op": "in", "value": list(ids)} for key, ids in plan.only.items()]
        n = self.read.narrow(
            plan.span.first, plan.span.last, filters.both(plan.filters, *wanted), library=about_music
        )
        self.n = self.read.told(n, [self._needed(f, n) for f in self.facets])
        self.counters = tuple(dict.fromkeys(
            ("plays", "listened_ms", "events", *(c for key in plan.metrics for c in NEEDS.get(key, ())))))  # fmt: skip
        self.more = tuple(dict.fromkeys(MORE[key] for key in plan.metrics if key in MORE))
        self.codes: list[list[str]] = []  # what the numbers of looked up values stand for, by dimension
        self.sessions_missing = 0
        self.ranked_by: dict[str, dict[Ids, Any]] = {}  # what was counted for every row, to put them in order
        self._of_groups: tuple[Groups, dict[str, uuid.UUID]] | None = None  # see _played_tracks
        self._visible: frozenset[uuid.UUID] | None = None  # those of them the person may see

    # --- grouping -----------------------------------------------------------------------------------------------------

    @cached_property
    def gap(self) -> Gap | None:
        """What summarized plays don't say any more of what is asked."""
        edge, axes = self.read.sc.sealed_before, [self._needed(f, self.n) for f in self.facets]
        if edge is None:
            return None
        if self.n.since is not None:
            return Gap(edge, counted=True)
        if self.read.not_kept(self.n, axes):
            return Gap(edge)
        named = frozenset(
            key for key in self.plan.metrics if MORE.get(key) in (*LIBRARY, "recordings", "rating")
        )
        if named and self.read.not_kept(self.n, [*axes, spread.RECORDING]):
            return Gap(edge, metrics=named)
        return None

    @cached_property
    def in_memory(self) -> bool:
        """Whether the recordings' numbers are enough (see the module)."""
        if self.facets:
            return all(f.kind in ("music", "recording") for f in self.facets)
        if self.gap is not None and self.gap.metrics:
            return False  # the plays are known, and only which recordings they were isn't
        return any(m in (*LIBRARY, "rating") for m in self.more) or self.read.has_recordings(
            self.n, self.counters
        )

    def groups(self, n: Narrowed, only: Only) -> Groups:
        if self.in_memory:
            return self._by_recording(n, only)
        found = self.read.counts(n, self.axes(n, only), self.counters)
        return {ids: Group(counts) for ids, counts in self._named(found, only)}

    def _by_recording(self, n: Narrowed, only: Only) -> Groups:
        rows = self.read.recordings(n, self.counters)
        out: Groups = {}
        if not self.facets:
            whole = Group(dict.fromkeys(self.counters, 0))
            for key, counts in rows.items():
                _add(whole.counts, counts)
                whole.members.append(key)
            return {(): whole}
        of = {key: self.read.track(key) for key in rows}
        tracks = [t for t in of.values() if t is not None]
        values = [self.read.values(f, tracks) if f.kind == "music" else None for f in self.facets]
        for key, counts in rows.items():
            track = of[key]
            options: list[tuple[str | None, ...]] = []
            for index, facet in enumerate(self.facets):
                said = values[index]
                ids: tuple[str | None, ...]
                if said is None:
                    ids = (key if track is None else key[2:],)
                else:
                    ids = (said[track] if track is not None else ()) or ((None,) if facet.unknown else ())
                if index in only:
                    ids = tuple(i for i in ids if i in only[index])
                options.append(ids)
            for ident in product(*options):
                group = out.get(ident)
                if group is None:
                    group = out[ident] = Group(dict.fromkeys(self.counters, 0))
                _add(group.counts, counts)
                group.members.append(key)
        return out

    def axes(self, n: Narrowed, only: Only) -> list[Axis]:
        self.codes = [[] for _ in self.facets]
        return [self._axis(f, n, only.get(index), self.codes[index]) for index, f in enumerate(self.facets)]

    def _axis(self, facet: Facet, n: Narrowed, only: Collection[str] | None, codes: list[str]) -> Axis:
        if facet.kind == "recording":
            return spread.RECORDING
        if facet.kind == "time":
            week = facet.column == "week"
            return spread.time_axis(f"week:{self.read.week_starts}" if week else facet.column)
        if facet.kind == "list":
            return spread.list_axis(facet.key)  # type: ignore[arg-type]
        if facet.key == "origin":
            return spread.origin_axis()
        if facet.key == "outcome":
            return spread.outcome_axis()
        if facet.key == "device":
            codes += self.read.devices
            return spread.lookup_axis({f"d:{d}": [i] for i, d in enumerate(codes)}, by="client_key")
        if facet.key == "device_group":
            groups = self.read.groups_of_devices
            codes += groups
            return spread.lookup_axis(
                {k: [i] for i, g in enumerate(codes) for k in groups[g]}, by="client_key"
            )
        if facet.kind == "said":
            return spread.column_axis("source_key" if facet.key == "import_source" else facet.column)
        return self._looked_up(facet, self._tracks(n), codes, only)

    def _needed(self, facet: Facet, n: Narrowed) -> Axis:
        """The axis without its values: what has to be known of a play."""
        return spread.RECORDING if facet.kind == "music" else self._axis(facet, n, None, [])

    def _tracks(self, n: Narrowed) -> Collection[uuid.UUID]:
        """The library tracks ``n`` can be about."""
        if n.chosen is not None and not n.chosen.others.but:
            return n.chosen.tracks
        played = self.read.played(n.first, n.last)
        return played if n.chosen is None else played & n.chosen.tracks

    def _looked_up(self, facet: Facet, tracks: Collection[uuid.UUID], codes: list[str],
                   only: Collection[str] | None = None) -> Axis:  # fmt: skip
        numbers: dict[str, int] = {}
        of: dict[uuid.UUID, list[int]] = {}
        said = self.read.values(facet, tracks)
        for track in tracks:
            of[track] = [
                numbers.setdefault(v, len(numbers)) for v in said[track] if only is None or v in only
            ]
        codes += numbers
        return spread.lookup_axis(of)

    def _named[T](self, found: Mapping[tuple[Any, ...], T], only: Only) -> Iterable[tuple[Ids, T]]:
        """What the axes give, with the ids rows have; without what isn't a row here."""
        visible = {
            i: {str(v) for v in self.read.visible_lists(f.key, {k[i] for k in found if k[i] is not None})}
            for i, f in enumerate(self.facets) if f.kind == "list"
        }  # fmt: skip
        names = [_names_of(f, self.read, self.codes[i]) for i, f in enumerate(self.facets)]
        for key, what in found.items():
            row = tuple(name(v) if v is not None else None for name, v in zip(names, key, strict=True))
            if all(
                (ident is not None or (facet.unknown and i not in only))
                and (i not in only or ident in only[i])
                and (i not in visible or ident in visible[i])
                for i, (facet, ident) in enumerate(zip(self.facets, row, strict=True))
            ):
                yield row, what

    # --- what can't be added up ------------------------------------------------------------------------------------------

    def beside(self, what: str, n: Narrowed, groups: Groups, only: Only) -> dict[Ids, Any]:
        """``what`` (``measures.MORE``) of each group, counted for the group itself."""
        if what == "sessions":
            found, self.sessions_missing = sittings.grouped(self.read, self.plan)
            return {ids: len(rows) for ids, rows in found.items()}
        if what == "recent":
            last = self.plan.span.last
            lately = self.read.within(n, last - timedelta(days=RECENT_DAYS - 1), last)
            return {ids: g.counts["plays"] for ids, g in self.groups(lately, only).items()}
        if self.in_memory and what not in ("days", "weeks"):
            return self._of_members(what, n, groups)
        if n.nothing:
            return {}
        if what == "days" and not self.facets and (known := self.read.active_days(n)):
            return {(): known}
        db, sc, asked = self.read.db, self.read.sc, self.read.asked(n)
        axes = self.axes(n, only)
        read: Mapping[tuple[Any, ...], Any]
        if what == "days":
            read = spread.days_played(db, sc, n.first, n.last, axes, **asked)
        elif what == "weeks":
            read = spread.weeks_played(
                db, sc, n.first, n.last, axes, week_starts=self.read.week_starts, **asked
            )
        elif what == "recordings":
            read = spread.different(db, sc, n.first, n.last, axes, **asked)
        elif what == "rating":
            read = self._ratings_by_axes(n, axes)
        else:
            seen = self._looked_up(FACETS[what], self.read.visible(self._tracks(n)), [])
            read = spread.different(db, sc, n.first, n.last, axes, seen, **asked)
        return dict(self._named(read, only))

    def _of_members(self, what: str, n: Narrowed, groups: Groups) -> dict[Ids, Any]:
        if what == "recordings":
            rows = self.read.recordings(n, self.counters)
            return {ids: sum(rows[key]["plays"] > 0 for key in g.members) for ids, g in groups.items()}
        of = self._played_tracks(n, groups)
        out: dict[Ids, Any] = {}
        if what == "rating":
            for ids, g in groups.items():
                rated = [self.ratings[of[k]] for k in g.members if k in of and of[k] in self.ratings]
                if rated:
                    out[ids] = round(fmean(rated), 2)
            return out
        if self._visible is None:
            self._visible = self.read.visible(of.values())
        seen = self._visible
        values = self.read.values(FACETS[what], seen)  # those of other tracks may be in it, too
        for ids, g in groups.items():
            out[ids] = len({v for k in g.members if of.get(k) in seen for v in values.get(of[k], ())})
        return out

    def _played_tracks(self, n: Narrowed, groups: Groups) -> dict[str, uuid.UUID]:
        """The library tracks with a play in ``groups``, by their recordings' keys. Kept for the next number of these groups."""
        if self._of_groups is None or self._of_groups[0] is not groups:
            rows = self.read.recordings(n, self.counters)
            of = {
                key: track for g in groups.values() for key in g.members
                if rows[key]["plays"] > 0 and (track := self.read.track(key)) is not None
            }  # fmt: skip
            self._of_groups, self._visible = (groups, of), None
        return self._of_groups[1]

    @cached_property
    def ratings(self) -> dict[uuid.UUID, int]:
        """The person's ratings, of what they may see."""
        rows = self.read.db.execute(
            select(UserRating.track_id, UserRating.rating).where(UserRating.user_id == self.ctx.user_id)
        )
        found = {t: int(r) for t, r in rows}
        seen = self.read.visible(found)
        return {t: r for t, r in found.items() if t in seen}

    def _ratings_by_axes(self, n: Narrowed, axes: list[Axis]) -> dict[tuple[Any, ...], float]:
        asked = self.read.asked(n)
        rated = [t for t in asked.pop("tracks", self.ratings) if t in self.ratings]
        found: dict[tuple[Any, ...], list[int]] = defaultdict(list)
        if rated:
            played = spread.pairs(self.read.db, self.read.sc, n.first, n.last, axes, tracks=rated, **asked)
            for pair in played:
                found[pair[:-1]].append(self.ratings[cast(uuid.UUID, self.read.track(pair[-1]))])
        return {key: round(fmean(ratings), 2) for key, ratings in found.items()}

    # --- the answer ------------------------------------------------------------------------------------------------------

    def values(
        self, groups: Groups, extras: Mapping[str, Mapping[Ids, Any]], metrics: Iterable[str]
    ) -> dict[Ids, dict[str, Value]]:
        metrics = list(metrics)
        days = [i for i, f in enumerate(self.facets) if f.key in (*DAILY, *periods.GRAINS)]
        when = {}
        if "average_per_day" in metrics or "consistency" in metrics:
            when = self.read.calendar(self.n, [self.facets[i].key for i in days])
        out: dict[Ids, dict[str, Value]] = {}
        for ids, group in groups.items():
            more = {what: found.get(ids) for what, found in extras.items()}
            there = when.get(tuple(cast(str, ids[i]) for i in days), (0, 0))
            gone = self._gone(ids)
            out[ids] = {
                key: value(key, group.counts, more, there) if key not in gone else None for key in metrics
            }
        return out

    def _gone(self, ids: Ids) -> Collection[str]:
        """The metrics that aren't known of a row, because of what summarized plays don't say."""
        gap = self.gap
        if gap is None:
            return ()
        if gap.counted:
            return self.plan.metrics if self.n.nothing else ()
        firsts = [
            periods.bucket_span(f.dimension.grain, i)[0]
            for f, i in zip(self.facets, ids, strict=True)
            if f.dimension.grain is not None and i is not None
        ]
        return gap.metrics if max([self.n.first, *firsts]) < gap.day else ()

    def table(self) -> Table:
        plan = self.plan
        groups = {} if self.n.nothing else self.groups(self.n, self.only)
        if not self.facets:
            groups = groups or {(): Group(dict.fromkeys(self.counters, 0))}
        ordered = all(f.dimension.ordered for f in self.facets)
        if not ordered and not {"starts", "skips", "skip_rate"} & set(plan.metrics):
            groups = {ids: g for ids, g in groups.items() if g.counts["plays"] > 0}
        total = len(groups)
        coverage = self.coverage(groups)
        ranked = len(self.facets) == 1 and not ordered
        n, only = self.n, self.only
        if ranked and plan.limit is not None:
            groups = {ids: groups[ids] for ids in self._page(groups)}
            n, only = self._part(groups)
        extras = {
            what: self.ranked_by[what] if what in self.ranked_by else self.beside(what, n, groups, only)
            for what in self.more
        }
        found = self.values(groups, extras, plan.metrics)
        if "sessions" in self.more:
            self._sessions_alone(found, extras["sessions"])
            coverage += sittings.coverage(self.read, plan, self.sessions_missing)
        if "rating" in self.more:
            coverage += self._rated()
        return Table([Row(ids, values) for ids, values in found.items()],
                     complete=not ranked and all(f.unknown for f in self.facets), total_rows=total,
                     labels=self.labels(found), coverage=coverage, hidden=self.n.hidden,
                     basis="measured" if self.gap is None else "incomplete",
                     warnings=[] if self.gap is None else ["summarized"])  # fmt: skip

    def _sessions_alone(self, found: dict[Ids, dict[str, Value]], sessions: Mapping[Ids, int]) -> None:
        """Sessions where no play has its row: a session belongs to the hour it began in, its plays to theirs."""
        for ids, count in sessions.items():
            if ids not in found and all(
                i is not None or f.unknown for i, f in zip(ids, self.facets, strict=True)
            ):
                empty = {m.key: m.empty for m in METRICS if m.key in self.plan.metrics}
                found[ids] = {**empty, "sessions": count}

    def _part(self, groups: Groups) -> tuple[Narrowed, Only]:
        """What only these rows are about, so the rest isn't read again for them."""
        ids = {i for (i,) in groups}
        if not self.in_memory or None in ids:
            return self.n, self.only
        tracks, others = set(), []
        for group in groups.values():
            for key in group.members:
                track = self.read.track(key)
                if track is not None:
                    tracks.add(track)
                else:
                    others.append(key)
        ours = {0: cast("set[str]", ids)}
        if self.n.chosen is None and 3 * (len(tracks) + len(others)) > 2 * len(
            self.read.recordings(self.n, self.counters)
        ):  # nearly everything: telling it apart by a list of thousands takes longer
            return self.n, ours
        return self.read.limited(self.n, tracks, others), ours

    # --- order ------------------------------------------------------------------------------------------------------------

    def _page(self, groups: Groups) -> list[Ids]:
        """The rows of the page, in order: as the engine does it (what isn't known last; ties by listening time, name and id),
        without names for all of them. A rate of very few plays says little, so those come after all the others."""
        plan, facet = self.plan, self.facets[0]
        sort = plan.sort or ((plan.metrics[0], "desc"),)
        until = plan.offset + cast(int, plan.limit)
        rows = [ids for ids in groups if ids[0] is not None]
        unknown = (None,) in groups and len(rows) < until
        if sort[0][0] in BOUNDED and sort[0][1] == "desc":
            rows = self._contenders(rows, groups, sort[0][0], until)
        kept = {ids: groups[ids] for ids in (*rows, *([(None,)] if unknown else []))}
        n, only = self._part(kept)
        by = [key for key, _ in sort if key != facet.key]
        wanted = dict.fromkeys(MORE[key] for key in by if key in MORE)
        self.ranked_by = {what: self.beside(what, n, kept, only) for what in wanted}
        values = self.values(kept, self.ranked_by, by)
        names = self.names(facet, [cast(str, ids[0]) for ids in rows]) if facet.key in dict(sort) else {}

        def place(ids: Ids) -> tuple[Any, ...]:
            out: list[Any] = []
            for key, direction in sort:
                if key == facet.key:
                    out.append(_Text(names.get(cast(str, ids[0]), "").casefold(), direction == "desc"))
                    continue
                found, rests_on = values[ids][key], EVIDENCE.get(key)
                few = rests_on is not None and groups[ids].counts[rests_on] < FEW
                out += [found is None, few, (-1 if direction == "desc" else 1) * (found or 0)]
            return (*out, -groups[ids].counts["listened_ms"])

        placed = sorted(((place(ids), ids) for ids in rows), key=lambda p: (p[0], p[1]))
        ordered = [ids for _, ids in placed]
        self._settle_ties([p for p, _ in placed], ordered, facet, plan.offset, until)
        if unknown:
            ordered.append((None,))
        return ordered[plan.offset : until]

    def _settle_ties(
        self, places: list[tuple[Any, ...]], ordered: list[Ids], facet: Facet, start: int, until: int
    ) -> None:
        """Rows with the same numbers go by their names. Only those that reach into the page are looked up."""
        runs, at = [], 0
        while at < min(until, len(ordered)):
            end = at + 1
            while end < len(ordered) and places[end] == places[at]:
                end += 1
            if 1 < end - at <= TIES and end > start:
                runs.append((at, end))
            at = end
        names = self.names(facet, [cast(str, i[0]) for a, b in runs for i in ordered[a:b]]) if runs else {}
        for a, b in runs:
            ordered[a:b] = sorted(ordered[a:b], key=lambda i: (names.get(cast(str, i[0]), "").casefold(), i))

    def _contenders(self, rows: list[Ids], groups: Groups, by: str, until: int) -> list[Ids]:
        """Those that can be among the first ``until`` by days or weeks with a play. Nothing has more of them than plays, so
        what has fewer plays than the last place needs isn't looked at."""
        most = sorted(rows, key=lambda ids: -groups[ids].counts["plays"])[: max(2 * until, 200)]
        if len(rows) < 4 * len(most):  # looking twice would take longer
            return rows
        kept = {ids: groups[ids] for ids in most}
        n, only = self._part(kept)
        reached = sorted(self.beside(BOUNDED[by], n, kept, only).values(), reverse=True)
        needed = reached[until - 1] if len(reached) >= until else 0
        return [ids for ids in rows if groups[ids].counts["plays"] >= needed]

    # --- names ------------------------------------------------------------------------------------------------------------

    def names(self, facet: Facet, ids: list[str]) -> dict[str, str]:
        """What these are called, only to put them in order."""
        if not ids:
            return {}
        if facet.kind == "recording":
            tracks = [uuid.UUID(i) for i in ids if i[:2] not in ("x:", "s:")]
            found = {}
            if tracks:
                stmt = select(Track.id, Track.title).where(in_values(Track.id, tracks))
                found = {str(i): title for i, title in self.read.db.execute(stmt)}
            others = self.read.titles([i for i in ids if i[:2] in ("x:", "s:")])
            return found | {i: label.label for i, label in others.items()}
        if facet.kind == "music":
            return {i: name for i, name in self.read.columns.labels(facet.column, ids).items() if name}
        known = dict(facet.dimension.values)
        if facet.dimension.entity is not None:
            known |= {
                i: found.label for i, found in refs.describe(self.ctx, facet.dimension.entity, ids).items()
            }
        known |= {i: found.label
                  for (_, i), found in sittings.labels(self.read, [facet.key], [(i,) for i in ids]).items()}  # fmt: skip
        return {i: known.get(i, i) for i in ids}

    def labels(self, rows: Iterable[Ids]) -> dict[tuple[str, str], Label]:
        """Names the engine doesn't find itself."""
        rows = list(rows)
        out = sittings.labels(self.read, self.plan.dimensions, rows)
        for index, facet in enumerate(self.facets):
            ids = list({i for row in rows if (i := row[index]) is not None})
            if facet.kind == "recording":
                unmatched = self.read.titles([i for i in ids if i[:2] in ("x:", "s:")])
                out.update({(facet.key, i): label for i, label in unmatched.items()})
            elif facet.kind == "music" and facet.dimension.entity is None and not facet.dimension.values:
                named = self.read.columns.labels(facet.column, ids)
                out.update({(facet.key, i): Label(name) for i, name in named.items() if name})
        return out

    # --- how much is known ---------------------------------------------------------------------------------------------------

    def _whole(self, groups: Groups) -> Counts:
        """Everything the question is about, each play once."""
        out = dict.fromkeys(self.counters, 0)
        if not self.facets:
            return groups[()].counts
        if self.in_memory:
            for counts in self.read.recordings(self.n, self.counters).values():
                _add(out, counts)
        elif self.only or any(f.dimension.overlaps or not f.unknown for f in self.facets):
            return self.read.counts(self.n, [], self.counters).get((), out)
        else:
            for group in groups.values():
                _add(out, group.counts)
        return out

    def coverage(self, groups: Groups) -> list[Coverage]:
        if self.n.nothing:
            return []
        whole = self._whole(groups)
        out = [c for key in self.plan.metrics if (c := self._metric_coverage(key, whole)) is not None]
        return out if self.only else [*out, *self._dimension_coverage(groups, whole["plays"])]

    def _metric_coverage(self, key: str, whole: Counts) -> Coverage | None:
        starts = whole["events"]
        if key == "listened_ms":
            return Coverage(key, starts - whole["unknown_duration"], starts, "starts")
        if key == "completion_rate":
            return Coverage(key, whole["known_plays"], whole["plays"])
        if key == "skip_rate":
            return Coverage(key, whole["known_outcome"], starts, "starts")
        if key in ("wall_ms", "equivalent_plays"):
            column = "wall_events" if key == "wall_ms" else "covered_events"
            since = self.read.since(column) if whole[column] < starts else None
            return Coverage(key, whole[column], starts, "starts", since)
        if self.in_memory and MORE.get(key) in LIBRARY:
            return Coverage(key, self._known_plays(FACETS[MORE[key]]), whole["plays"])
        return None

    def _dimension_coverage(self, groups: Groups, plays: int) -> list[Coverage]:
        out = []
        overlapping = sum(f.dimension.overlaps for f in self.facets)
        for index, facet in enumerate(self.facets):
            if not facet.gaps:
                continue
            if self.in_memory:
                known = self._known_plays(facet)
            elif not facet.unknown or overlapping - facet.dimension.overlaps:
                continue  # plays without a value aren't there, or are in several rows
            else:
                known = plays - sum(g.counts["plays"] for ids, g in groups.items() if ids[index] is None)
            late = known < plays and facet.column in ("source_kind", "quality", "network")
            out.append(
                Coverage(facet.key, known, plays, "plays", self.read.since(facet.column) if late else None)
            )
            if self.in_memory and facet.key in ("version_type", "language"):
                unsure = self.read.columns.suggested(facet.column, self._plays_by_track)
                if unsure:  # what nobody confirmed or rejected yet
                    confirmed = known - sum(self._plays_by_track[t] for t in unsure)
                    out.append(Coverage(facet.key, confirmed, known, "confirmed"))
        return out

    @cached_property
    def _plays_by_track(self) -> dict[uuid.UUID, int]:
        rows = self.read.recordings(self.n, self.counters)
        return {t: row["plays"] for key, row in rows.items()
                if row["plays"] > 0 and (t := self.read.track(key)) is not None}  # fmt: skip

    def _known_plays(self, facet: Facet) -> int:
        values = self.read.values(facet, self._plays_by_track)
        return sum(plays for track, plays in self._plays_by_track.items() if values[track])

    def _rated(self) -> list[Coverage]:
        if not self.in_memory or self.n.nothing:
            return []
        played = sum(row["plays"] > 0 for row in self.read.recordings(self.n, self.counters).values())
        return [Coverage("rating", sum(t in self.ratings for t in self._plays_by_track), played, "tracks")]


class _Text:
    """A name in an order key, the other way round where asked."""

    __slots__ = ("reverse", "text")

    def __init__(self, text: str, reverse: bool) -> None:
        self.text, self.reverse = text, reverse

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Text) and self.text == other.text

    def __lt__(self, other: _Text) -> bool:
        return self.text > other.text if self.reverse else self.text < other.text

    def __hash__(self) -> int:
        return hash(self.text)


def _names_of(facet: Facet, read: Reading, codes: list[str]) -> Callable[[Any], str | None]:
    """How a value of an axis is written as a row's id."""
    if facet.kind == "recording":
        return lambda key: key[2:] if key[:2] == "t:" else key
    if facet.kind == "music" or facet.key in ("device", "device_group"):
        return lambda number: codes[number]
    if facet.key == "import_source":
        return lambda source: source if source != keys.NATIVE else None
    grain = facet.dimension.grain
    if grain is None or grain == "year":
        return str
    known: dict[int, str] = {}

    def bucket(number: int) -> str:
        if number not in known:
            known[number] = periods.bucket(grain, spread.day_of(number), read.week_starts)
        return known[number]

    return bucket
