"""Building one answer from what a dataset counts (``engine.run`` calls it inside the read-only stretch).

* **Totals** over everything that matches, not only the rows shown. Added up from the rows where that is exact, counted
  otherwise.
* **Comparison** with an earlier period: the same rows there, days and months aligned by their place. The absolute change
  always, a percentage only where the earlier value isn't 0 and both periods have enough plays.
* **Ranks** and their change. Ties: value, then the dataset's tiebreak (listening time), then the name, then the id.
* **Other**: what the rows below the last one add up to, for metrics that can be added up over a dimension where
  nothing counts twice.
* **Missing days** inside the time anything was recorded are 0; days before the first known play aren't there at all.
* **Drill**: per row, the filter that leads to what is behind it, to be put beside the question's own filters.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from itertools import product
from math import prod
from typing import Any

from sonara.core.timeutil import utc_iso
from sonara.services.insights import registry
from sonara.services.insights.query import filters, periods, refs
from sonara.services.insights.query.datasets import Dimension, Gap, Label, Metric, Plan, Row, Table, Value
from sonara.services.insights.query.engine import Prepared, before_history
from sonara.services.insights.query.periods import Span

__all__ = ["MAX_CELLS", "RANK_DEPTH", "Answer"]

MAX_CELLS = 5_000  # rows of an answer with more than one dimension
RANK_DEPTH = 500  # how far down the earlier period is ranked
NOT_KNOWN = "Not known"
OTHER = "Other"

Ids = tuple[str | None, ...]


def _sum(values: Iterable[Value]) -> Value:
    found = [v for v in values if v is not None]
    return sum(found) if found else None


class Answer:
    def __init__(self, prepared: Prepared) -> None:
        self.p, self.ctx, self.ds = prepared, prepared.ctx, prepared.dataset
        self.labels: dict[tuple[str, str], Label] = {}
        self.warnings: list[dict[str, Any]] = []
        self.coverage: list[dict[str, Any]] = []
        self.through: list[str] = []
        self.bases = {*(m.basis for m in prepared.metrics), *(d.basis for d in prepared.dimensions)}
        self.hidden = 0
        self.currency: str | None = None

    # --- counting ---

    def count(self, plan: Plan, *, main: bool = True) -> Table:
        """Ask the dataset. ``main`` false: for the earlier period, whose coverage isn't the answer's."""
        self.ctx.limit_statements()
        table = self.ds.run(self.ctx, plan)
        self.labels.update(table.labels)
        if main:
            for warning in table.warnings:
                self.warn(warning)
            seen = {(c["key"], c["of"]) for c in self.coverage}
            self.coverage += [c.out() for c in table.coverage if (c.key, c.of) not in seen]
            self.bases.add(table.basis)
            if table.data_through is not None:
                self.through.append(table.data_through)
            self.hidden = max(self.hidden, table.hidden)
            self.currency = self.currency or table.currency
        return table

    def warn(self, code: str, **details: Any) -> None:
        if all(w["code"] != code for w in self.warnings):
            self.warnings.append(registry.warning(code, **details))

    def metric(self, key: str) -> Metric:
        found = self.ds.metric(key)
        assert found is not None
        return found

    # --- the whole ---

    def build(self) -> dict[str, Any]:
        p = self.p
        rows: list[Row] = []
        other: list[Row] = []
        total_rows: int | None = 0
        unknown = before_history(self.ctx, self.ds, p.span)
        if unknown:
            self.warn("before_history")
            totals: dict[str, Value] = dict.fromkeys((*p.keys, *p.extra))
        else:
            if self.ds.listening and self.ctx.first_day is not None and p.span.first < self.ctx.first_day:
                self.warn("before_history")
            if p.span.kind == "day" and p.span.running:
                self.warn("day_not_over")
            rows, total_rows, complete = self._rows()
            totals = self._totals(p.span, rows if complete else None)
            rows = self._named_only(rows)
            other = self._other(rows, totals, total_rows) if p.query.other else []
        if self.hidden:
            self.warn("hidden", count=self.hidden)
        evidence = totals.get(self.ds.evidence) if self.ds.evidence else None
        told = evidence is not None or all(w["code"] != "summarized" for w in self.warnings)
        if self.ds.evidence and not unknown and told and (evidence or 0) < registry.MIN_PLAYS:
            self.warn("too_little_data")
        before = self._before(rows, evidence) if p.earlier is not None else None
        return {
            "query": {**p.query.dump(), "filters": p.filters},
            "labels": refs.labels(self.ctx, p.filters, self.ds.filter_fields()),
            "period": p.span.out(),
            "comparison": before.out() if before else None,
            "columns": self._columns(),
            "rows": [self._row(row, index, before) for index, row in enumerate(rows)],
            "other": [self._other_row(row) for row in other],
            "totals": self._values((), totals, before),
            "total_rows": total_rows,
            "coverage": self.coverage,
            "currency": self.currency if any(m.unit == "money" for m in p.metrics) else None,
            "basis": self._basis(),
            "warnings": self.warnings,
            "computed_at": utc_iso(self.ctx.now),
            "data_through": min(self.through) if self.through else p.span.last.isoformat(),
            "calculation_version": registry.CALCULATION_VERSION,
            "cached": False,
        }

    def _basis(self) -> str:
        if "incomplete" in self.bases or any(c["known"] < c["total"] for c in self.coverage):
            return "incomplete"
        return "estimated" if "estimated" in self.bases else "measured"

    def _columns(self) -> list[dict[str, Any]]:
        dims = [{"key": d.key, "label": d.label, "kind": "dimension", "unit": None, "type": d.kind, "entity": d.entity,
                 "grain": d.grain, "basis": d.basis, "definition": None, "additive": not d.overlaps,
                 "external": d.external}
                for d in self.p.dimensions]  # fmt: skip
        metrics = [{"key": m.key, "label": m.label, "kind": "metric", "unit": m.unit, "type": None, "entity": None,
                    "grain": None, "basis": m.basis, "definition": m.explained_by(), "additive": m.additive,
                    "external": m.external}
                   for m in self.p.metrics]  # fmt: skip
        return [*dims, *metrics]

    # --- rows ---

    def _rows(self) -> tuple[list[Row], int | None, bool]:
        """The rows shown, how many there are altogether, and whether these are all of them."""
        p = self.p
        if not p.dimensions:
            return [], None, False
        if p.ranked is None:
            table = self.count(p.plan(limit=MAX_CELLS + 1))
            rows = self._in_order(self._filled(list(table.rows), None))
            if p.query.limit is None:
                return self._capped(rows), len(rows), len(rows) <= MAX_CELLS
            page = rows[p.query.offset : p.query.offset + p.limit]
            return page, len(rows), len(page) == len(rows)
        if len(p.dimensions) == 1:
            return self._ranked(p.plan(), p.limit, p.query.offset)
        head, at = p.dimensions[p.ranked].key, p.ranked
        sort = tuple(s for s in p.sort if s[0] in (*p.keys, head)) or ((p.keys[0], "desc"),)
        tops, total, _ = self._ranked(p.plan(dimensions=(head,), sort=sort), p.limit, p.query.offset)
        ids = [r.ids[0] for r in tops if r.ids[0] is not None]
        if not ids:
            return [], total, False
        cells = self.count(p.plan(only={head: tuple(ids)}, sort=(), limit=MAX_CELLS + 1))
        rows = self._in_order(self._filled(list(cells.rows), ids))
        place = {ident: n for n, ident in enumerate(ids)}
        rows.sort(key=lambda r: place.get(str(r.ids[at]), len(place)))
        return self._capped(rows), total, False

    def _ranked(
        self, plan: Plan, limit: int, offset: int, *, main: bool = True
    ) -> tuple[list[Row], int | None, bool]:
        """One dimension in the order asked for, cut to the page. What isn't known comes after everything that is, and
        has no rank."""
        table = self.count(replace(plan, limit=limit, offset=offset), main=main)
        if not table.complete:
            return list(table.rows), table.total_rows, False
        known = [r for r in table.rows if r.ids[0] is not None]
        self._find_labels(plan.dimensions, known)
        rows = [*self._by_value(known, plan), *(r for r in table.rows if r.ids[0] is None)]
        page = rows[offset : offset + limit]
        return page, len(rows), len(page) == len(rows)

    def _by_value(self, rows: list[Row], plan: Plan) -> list[Row]:
        """Sorted as asked; ties by the tiebreak, the name and the id, so the order is always the same."""
        dimension, tiebreak = plan.dimensions[0], self.ds.tiebreak

        def name(row: Row) -> tuple[str, str]:
            found = self.labels.get((dimension, str(row.ids[0])))
            return found.label.casefold() if found else "", str(row.ids[0])

        def value(row: Row, key: str, sign: int) -> tuple[bool, float]:
            found = row.values.get(key)
            return found is None, sign * (found or 0)

        rows = sorted(rows, key=name)
        if tiebreak is not None:
            rows.sort(key=lambda r: value(r, tiebreak, -1))
        for by, direction in reversed(plan.sort):
            if by == dimension:
                rows.sort(key=name, reverse=direction == "desc")
            else:
                rows.sort(key=lambda r, k=by, s=-1 if direction == "desc" else 1: value(r, k, s))  # type: ignore[misc]
        return rows

    def _in_order(self, rows: list[Row]) -> list[Row]:
        """By the order dimensions have themselves (days, hours, ranges), reversed where asked; the values of others by
        the first metric."""
        p, asked = self.p, dict(self.p.sort)
        for index in reversed(range(len(p.dimensions))):
            dim = p.dimensions[index]
            if not dim.ordered:
                first = p.keys[0]
                rows = sorted(rows, key=lambda r, i=index: (r.ids[i] is None, -(r.values.get(first) or 0)))  # type: ignore[misc]
                continue
            places = {code: n for n, (code, _) in enumerate(dim.values)}

            def place(row: Row, i: int = index, at: Mapping[str, int] = places) -> tuple[int, str]:
                return at.get(str(row.ids[i]), len(at)), str(row.ids[i])

            known = [r for r in rows if r.ids[index] is not None]
            known.sort(key=place, reverse=asked.get(dim.key) == "desc")
            rows = known + [r for r in rows if r.ids[index] is None]
        return rows

    def _capped(self, rows: list[Row]) -> list[Row]:
        if len(rows) > MAX_CELLS:
            self.warn("truncated")
        return rows[:MAX_CELLS]

    def _filled(self, rows: list[Row], heads: Sequence[str] | None) -> list[Row]:
        """Add the days, hours and ranges without a row (0 for counts, not known for rates): between the first day
        anything is known and today. Older plays may not say what was asked any more: then that isn't known either."""
        p = self.p
        gap = self.ds.gap(self.ctx, p.plan())
        first = max(p.span.first, self.ds.first_day(self.ctx) or p.span.first)
        domains: list[list[str]] = []
        for index, dim in enumerate(p.dimensions):
            if index == p.ranked:
                domains.append(list(heads or ()))
            elif dim.grain is not None:
                domains.append(list(periods.buckets(dim.grain, first, p.span.last, self.ctx.week_starts)))
            elif dim.ordered and dim.values:
                domains.append([code for code, _ in dim.values])
            else:
                return rows
        if prod(len(d) for d in domains) > MAX_CELLS:
            return rows
        have = {r.ids for r in rows}
        keys = (*p.keys, *p.extra)
        empty = {key: self.metric(key).empty for key in keys}

        def nothing(ids: Ids) -> Mapping[str, Value]:
            if gap is None:
                return empty
            begins = self.begins(p.span, ids)
            return {
                key: None if gap.nothing(key, begins, rows=True) else value for key, value in empty.items()
            }

        return rows + [Row(ids, nothing(ids)) for ids in product(*domains) if ids not in have]

    def begins(self, span: Span, ids: Ids) -> date:
        """The first day a row of ``span`` is about."""
        firsts = [periods.bucket_span(dim.grain, ident)[0] for dim, ident in zip(self.p.dimensions, ids, strict=False)
                  if dim.grain is not None and ident is not None]  # fmt: skip
        return max([span.first, *firsts])

    # --- totals and the rest ---

    def _totals(self, span: Span, rows: list[Row] | None, *, main: bool = True) -> dict[str, Value]:
        """Over everything that matches. Adding the rows up is the same where nothing counts twice and every row is
        there."""
        p = self.p
        keys = (*p.keys, *p.extra)
        exact = all(self.metric(k).additive for k in keys) and not any(d.overlaps for d in p.dimensions)
        if rows and exact:
            return {k: _sum(r.values.get(k) for r in rows) for k in keys}
        table = self.count(p.plan(span=span, dimensions=(), sort=()), main=main)
        values: Mapping[str, Value] = table.rows[0].values if table.rows else {}
        return {k: values.get(k, self.metric(k).empty) for k in keys}

    def _other(self, rows: list[Row], totals: dict[str, Value], total_rows: int | None) -> list[Row]:
        """What is below the last row shown."""
        p, at = self.p, self.p.ranked
        if at is None:
            return []
        if p.dimensions[at].overlaps:
            self.warn("other_overlaps")
            return []
        if total_rows is not None and total_rows <= p.limit and not p.query.offset:
            return []
        rest = tuple(d.key for i, d in enumerate(p.dimensions) if i != at)
        whole: dict[Ids, Mapping[str, Value]] = {(): totals}
        if rest:
            table = self.count(p.plan(dimensions=rest, sort=(), limit=MAX_CELLS + 1))
            whole = {r.ids: r.values for r in table.rows}
        shown: dict[Ids, list[Row]] = {}
        for row in rows:
            shown.setdefault((*row.ids[:at], *row.ids[at + 1 :]), []).append(row)
        out = []
        for ids, values in whole.items():
            left: dict[str, Value] = {}
            for key in p.keys:
                total, part = values.get(key), _sum(r.values.get(key) for r in shown.get(ids, []))
                known = total is not None and self.metric(key).additive
                left[key] = max(0, (total or 0) - (part or 0)) if known else None
            if any(left.values()):
                out.append(Row((*ids[:at], None, *ids[at:]), left))
        return self._in_order(out)

    # --- the earlier period ---

    def _before(self, rows: list[Row], evidence: Value) -> Earlier:
        assert self.p.earlier is not None
        span = self.p.earlier
        before = Earlier(self, span)
        first = self.ctx.first_day if self.ds.listening else None
        if before_history(self.ctx, self.ds, span) or (first is not None and span.first < first):
            self.warn("comparison_before_history")
        if before_history(self.ctx, self.ds, span):
            before.known = False
            return before
        before.look_for_gaps()
        if self.ds.recorded and before.first is not None and span.first < before.first:
            self.warn("comparison_before_recording")
            before.enough = False
        self._count_before(before, rows)
        totals = self._totals(span, None, main=False)
        before.cells[()] = totals
        if self.ds.evidence:
            least = min(evidence or 0, totals.get(self.ds.evidence) or 0)
            gap = before.gaps[False]
            told = gap is None or not gap.counted
            before.enough = before.enough and least >= registry.MIN_PLAYS
            if not before.enough and told:
                self.warn("comparison_too_little_data")
        return before

    def _count_before(self, before: Earlier, rows: list[Row]) -> None:
        p, span = self.p, before.span
        if not p.dimensions or not rows:
            return
        if p.ranked is None:
            before.take(self.count(p.plan(span=span, sort=(), limit=MAX_CELLS + 1), main=False).rows)
            return
        head = p.dimensions[p.ranked]
        if head.grain is not None:  # the best days of this month have no counterpart in the last
            before.comparable = False
            return
        ids = tuple(dict.fromkeys(str(r.ids[p.ranked]) for r in rows if r.ids[p.ranked] is not None))
        sort = tuple(s for s in p.sort if s[0] in (*p.keys, head.key)) or ((p.keys[0], "desc"),)
        ranking = p.plan(span=span, dimensions=(head.key,), sort=sort)
        if len(p.dimensions) > 1:
            cells = self.count(
                p.plan(span=span, only={head.key: ids}, sort=(), limit=MAX_CELLS + 1), main=False
            )
            before.take(cells.rows)
            return
        tops, _, _ = self._ranked(ranking, RANK_DEPTH, 0, main=False)
        before.ranks = {str(r.ids[0]): n for n, r in enumerate(tops, 1) if r.ids[0] is not None}
        before.take(tops)
        absent = tuple(ident for ident in ids if ident not in before.ranks)
        if absent and len(tops) >= RANK_DEPTH:  # further down then: ask for exactly these
            plan = replace(ranking, only={head.key: absent}, limit=len(absent))
            before.take(self.count(plan, main=False).rows)

    # --- names and the final shape ---

    def _find_labels(self, dims: Sequence[str], rows: Iterable[Row]) -> None:
        """Names for the ids of things the dataset didn't name itself."""
        rows = list(rows)
        for index, key in enumerate(dims):
            dim = self.ds.dimension(key)
            if dim is None or dim.entity is None:
                continue
            ids = {i for r in rows if (i := r.ids[index]) is not None and (key, i) not in self.labels}
            if ids:
                found = refs.describe(self.ctx, dim.entity, sorted(ids))
                self.labels.update({(key, ident): label for ident, label in found.items()})

    def _named_only(self, rows: list[Row]) -> list[Row]:
        """Without rows that have no name: the thing is gone, or this person may not see it. They are counted as
        hidden."""
        dims = self.p.dimensions
        self._find_labels([d.key for d in dims], rows)

        def shown(row: Row) -> bool:
            return all(
                ident is None or dim.entity is None or (dim.key, ident) in self.labels
                for dim, ident in zip(dims, row.ids, strict=True)
            )

        kept = [row for row in rows if shown(row)]
        self.hidden += len(rows) - len(kept)
        return kept

    def _key(self, dim: Dimension, ident: str | None, *, other: bool = False) -> dict[str, Any]:
        if ident is None:
            return {"id": None, "label": OTHER if other else NOT_KNOWN, "image": None, "detail": None}
        label = self.labels.get((dim.key, ident))
        if label is None and dim.grain is not None:
            label = Label(periods.bucket_label(dim.grain, ident))
        if label is None:
            label = Label(dict(dim.values).get(ident, ident))
        return {"id": ident, "label": label.label, "image": label.image, "detail": label.detail}

    def _drill(self, row: Row) -> dict[str, Any] | None:
        parts = []
        for dim, ident in zip(self.p.dimensions, row.ids, strict=True):
            if not dim.filterable:
                return None
            known = {"field": dim.key, "op": "eq", "value": ident}
            parts.append(known if ident is not None else {"field": dim.key, "op": "empty"})
        return filters.both(*parts)

    def _values(
        self, ids: Ids, values: Mapping[str, Value], before: Earlier | None
    ) -> dict[str, dict[str, Any]]:
        if before is None:
            return {k: {"value": values.get(k)} for k in self.p.keys}
        return {k: before.value(ids, k, values.get(k)) for k in self.p.keys}

    def _row(self, row: Row, index: int, before: Earlier | None) -> dict[str, Any]:
        p = self.p
        out: dict[str, Any] = {
            "keys": {d.key: self._key(d, i) for d, i in zip(p.dimensions, row.ids, strict=True)},
            "values": self._values(row.ids, row.values, before),
            "drill": self._drill(row),
            "rank": None,
            "rank_change": None,
        }
        if p.ranked is not None and len(p.dimensions) == 1 and row.ids[0] is not None:
            out["rank"] = p.query.offset + index + 1
            then = before.ranks.get(row.ids[0]) if before is not None else None
            out["rank_change"] = then - out["rank"] if then is not None else None
        return out

    def _other_row(self, row: Row) -> dict[str, Any]:
        p = self.p
        keys = {d.key: self._key(d, i, other=n == p.ranked)
                for n, (d, i) in enumerate(zip(p.dimensions, row.ids, strict=True))}  # fmt: skip
        return {"keys": keys, "values": self._values(row.ids, row.values, None), "drill": None, "rank": None,
                "rank_change": None}  # fmt: skip


class Earlier:
    """What the same rows were in the earlier period."""

    def __init__(self, answer: Answer, span: Span) -> None:
        self.answer, self.span = answer, span
        self.cells: dict[Ids, Mapping[str, Value]] = {}
        self.ranks: dict[str, int] = {}
        self.known = True  # anything was recorded then
        self.enough = True  # for percentages
        self.comparable = True  # its rows are about the same things
        self.gaps: dict[bool, Gap | None] = {}  # what wasn't kept, of its rows (True) and of the whole
        # the first day there is anything for: earlier days aren't known, so they aren't 0
        self.first = answer.ds.first_day(answer.ctx) if answer.ds.listening or answer.ds.recorded else None

    def look_for_gaps(self) -> None:
        """A number that leaves out plays which don't say any more what was asked isn't one to compare with."""
        answer, plan = self.answer, self.answer.p.plan(span=self.span)
        self.gaps = {
            False: answer.ds.gap(answer.ctx, replace(plan, dimensions=())),
            True: answer.ds.gap(answer.ctx, plan) if plan.dimensions else None,
        }
        if any(gap is not None and self.span.first < gap.day for gap in self.gaps.values()):
            answer.warn("comparison_summarized")

    def take(self, rows: Iterable[Row]) -> None:
        self.cells.update({r.ids: r.values for r in rows})

    def out(self) -> dict[str, Any]:
        return {"period": self.span.out(), "enough_data": self.known and self.enough,
                "same_part": self.answer.p.span.running and self.span.last < self.span.end}  # fmt: skip

    def _place(self, ids: Ids) -> Ids | None:
        """Where a row is in the earlier period: days and months at the same place, everything else by its id. None: it
        has no counterpart there."""
        p = self.answer.p
        out: list[str | None] = []
        for dim, ident in zip(p.dimensions, ids, strict=True):
            if dim.grain is not None and ident is not None:
                ident = periods.align(dim.grain, ident, p.span, self.span, p.ctx.week_starts)
                if ident is None:
                    return None
            out.append(ident)
        return tuple(out)

    def _then(self, ids: Ids, key: str) -> Value:
        if not self.known or (ids and not self.comparable):
            return None
        place = self._place(ids) if ids else ()
        if place is None:
            return None
        gap = self.gaps.get(bool(ids))
        if gap is not None and gap.nothing(key, self.answer.begins(self.span, place), rows=bool(ids)):
            return None
        if (found := self.cells.get(place)) is not None:
            return found.get(key)
        if self.first is not None and self.span.last < self.first:
            return None  # before anything was recorded
        for dim, ident in zip(self.answer.p.dimensions, place, strict=False):
            if self.first is None or dim.grain is None or ident is None:
                continue
            if periods.bucket_span(dim.grain, ident)[1] < self.first:
                return None
        return self.answer.metric(key).empty

    def value(self, ids: Ids, key: str, now: Value) -> dict[str, Any]:
        """``{value, previous, change, percent, new}``. No percentage for rates and scores (their change is in points),
        with too little data, or where the earlier value was 0 (``new``)."""
        unit, then = self.answer.metric(key).unit, self._then(ids, key)
        out: dict[str, Any] = {"value": now, "previous": then, "change": None, "percent": None, "new": False}
        if now is None or then is None or unit in ("date", "text"):
            return out
        change = now - then
        out["change"] = round(change, 4) if isinstance(change, float) else change
        if then == 0:
            out["new"] = now > 0
        elif self.enough and unit not in ("percent", "score"):
            out["percent"] = round(100 * change / then, 1)
        return out
