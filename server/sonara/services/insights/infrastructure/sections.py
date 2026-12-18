"""Pages made of sections that don't depend on each other (spec §58.56).

Each section is counted on its own, read-only and with a time limit. One that fails says so and shows what it had the last time
it worked, with the time of that; the others are there as always. So a page always answers, whatever one of its sources does.

``status``: ``ok`` · ``empty`` (nothing is recorded, or nothing happened; ``message`` says which) · ``stale`` (this couldn't be
read; ``data`` is from ``as_of``) · ``unavailable`` (couldn't be read and nothing is kept from before) · ``not_allowed`` (it needs
a permission this person doesn't have)."""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from pydantic_core import to_jsonable_python

from sonara import __version__
from sonara.core import cache
from sonara.core.errors import Forbidden, QueryTooHeavy
from sonara.core.timeutil import utc_iso
from sonara.services.insights import registry
from sonara.services.insights.query import InsightsQuery, Period, datasets, engine, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare
from sonara.services.insights.scope import as_person, restriction_signature

__all__ = ["Nothing", "Page", "Section", "known"]

logger = logging.getLogger("sonara.insights.infrastructure")

KEPT_S = 7 * 86400
FAILED = "This couldn't be read just now. Try again in a few minutes."
STALE = "This couldn't be read just now. These are the numbers from the last time it worked."
TOO_LONG = "This took too long to count. Choose a shorter period."
NOT_ALLOWED = "Your account may not see this."
NOTHING = "Nothing was recorded in this period."

Section = Callable[[], Mapping[str, Any] | Sequence[Any] | None]


class Nothing(Exception):
    """There is nothing to show, and why (a full sentence)."""


class Page:
    """One request for a page: who asks, its period and its sections.

    ``dataset`` says where "all time" starts. A period that makes no sense is the asker's mistake and refused here, before
    anything is counted; what goes wrong later stays in its section."""

    def __init__(
        self, ctx: Context, name: str, *, dataset: str | None = None, period: Period | None = None,
        compare: Compare | None = None,
    ) -> None:  # fmt: skip
        self.ctx, self.name = ctx, name
        self.period, self.compare = period, compare
        self.span = self.earlier = None
        if period is not None:
            with as_person(ctx.db, ctx.user):
                self.span = engine.span_for(ctx, datasets.get(dataset) if dataset else None, period)
                self.earlier = periods.earlier(self.span, compare) if compare else None
        if ctx.before_counting is not None:
            ctx.before_counting()  # a page counts as one question, however many its sections ask
            ctx.before_counting = None
        self._asked = [period.dump() if period is not None else None, compare]
        self.sections: dict[str, dict[str, Any]] = {}

    @property
    def grain(self) -> str:
        """Days, weeks or months: what still reads well as a chart (``grainFor`` on the website)."""
        days = self.span.days if self.span is not None else 0
        return "day" if days <= 45 else "week" if days <= 200 else "month"

    def out(self) -> dict[str, Any]:
        period = (
            {"period": self.span.out(), "comparison": self.earlier.out() if self.earlier else None}
            if self.span
            else {}
        )
        return {**period, **self.sections}

    def ask(self, dataset: str, metrics: Sequence[str], dimensions: Sequence[str] = (), *, compare: bool = False,
            **query: Any) -> dict[str, Any]:  # fmt: skip
        """A question about the page's period: the same answer the chart editor gives (``InsightsResult``)."""
        asked: dict[str, Any] = {
            "dataset": dataset,
            "metrics": list(metrics),
            "dimensions": list(dimensions),
            **query,
        }
        if self.period is not None:
            asked["period"] = self.period
        if compare and self.compare is not None:
            asked["compare"] = self.compare
        return engine.answer(self.ctx, InsightsQuery.model_validate(asked))

    def add(self, name: str, section: Section, *, fresh_s: int = 0) -> None:
        """``fresh_s``: what is kept is shown for so long before it is counted again (for what is slow and changes
        slowly)."""
        self.sections[name] = self._build(name, section, fresh_s)

    def _build(self, name: str, section: Section, fresh_s: int) -> dict[str, Any]:
        ctx, key = self.ctx, self._key(name)
        if fresh_s and (kept := _kept(key)) is not None:
            at = datetime.fromisoformat(kept["as_of"])
            if timedelta() <= ctx.now - at <= timedelta(seconds=fresh_s):
                return _out("ok", **kept)
        try:
            with as_person(ctx.db, ctx.user), engine.read_only(ctx):
                found = to_jsonable_python(section(), by_alias=True)
        except Nothing as nothing:
            return _out("empty", message=str(nothing))
        except Forbidden:
            return _out("not_allowed", message=NOT_ALLOWED)
        except Exception as exc:
            # the message of an error can hold a path, a name or an address: only where it happened is logged
            logger.warning("a section of a page failed", extra={"page": self.name, "section": name,
                           "error": type(exc).__name__, "at": _place(exc)})  # fmt: skip
            if (kept := _kept(key)) is not None:
                return _out("stale", message=STALE, **kept)
            return _out("unavailable", message=TOO_LONG if isinstance(exc, QueryTooHeavy) else FAILED)
        if not found:
            return _out("empty", message=NOTHING)
        kept = {"as_of": utc_iso(ctx.now), "data": found}
        cache.put(key, kept, KEPT_S)
        return _out("ok", **kept)

    def _key(self, name: str) -> str:
        """Whoever may see something else doesn't get it from here, either."""
        ctx = self.ctx
        return cache.key("insights-section", __version__, registry.CALCULATION_VERSION, ctx.user_id,
                         cache.generation(f"{engine.CACHE}:{ctx.user_id}"), restriction_signature(ctx.user),
                         sorted(ctx.user.permission_codes), ctx.tz, self.name, name, self._asked)  # fmt: skip


def _kept(key: str) -> dict[str, Any] | None:
    found = cache.get(key)
    return found if isinstance(found, dict) and {"as_of", "data"} <= set(found) else None


def _out(
    status: str, *, message: str | None = None, as_of: str | None = None, data: Any = None
) -> dict[str, Any]:
    return {"status": status, "message": message, "as_of": as_of, "data": data}


def _place(exc: BaseException) -> str:
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if "sonara" in f.filename]
    if not frames:
        return ""
    return f"{frames[-1].filename.replace(chr(92), '/').rpartition('/')[2]}:{frames[-1].lineno}"


def known(answer: Mapping[str, Any], *metrics: str) -> bool:
    """Whether an answer has anything in it: a total that isn't 0 or unknown (of ``metrics``, or of all)."""
    totals: Mapping[str, Any] = answer["totals"]
    return any(totals[m]["value"] for m in metrics or totals if m in totals)
